import asyncio
from .geo import Region
from .places import permanently_closed


def cell_key(cell):
    return f"{cell['lat']:.7f},{cell['lng']:.7f},{cell['radius']:.2f}"


class Scanner:
    def __init__(self, store, places, settings, menus=None):
        self.store, self.places, self.settings = store, places, settings
        self.tasks = {}
        self.menus = menus
        self.status = {}
        self.stop_flags = set()
        # One paid job at a time, including refresh and nearby requests.
        self.lock = asyncio.Lock()

    def active(self, area_id):
        return area_id in self.tasks and not self.tasks[area_id].done()

    def start(self, area, kind='scan', limit=None):
        area_id = area['id']
        if self.active(area_id) or self.lock.locked() or any(not t.done() for t in self.tasks.values()):
            raise ValueError('已有工作執行中，請等待完成或暫停。')
        self.stop_flags.discard(area_id)
        self.status[area_id] = dict(running=True, kind=kind, calls=0, error=None)
        self.tasks[area_id] = asyncio.create_task(self.run(area,kind,limit))

    async def run(self, area, kind, limit):
        label = '區域掃描' if kind=='scan' else '更新已存店家'
        with self.store.crawl_run(('示範 · ' if self.settings.demo else '')+label,area['name']) as log:
            await self.run_area(area,kind,limit,log)

    async def run_area(self, area, kind, limit, log):
        aid = area['id']
        state = self.status[aid]
        budget = min(limit or self.settings.max_requests_per_scan, self.settings.max_requests_per_scan)
        try:
            async with self.lock:
                if kind == 'refresh':
                    ids = self.store.ids(aid)
                    unknown = set(self.store.unknown_ids(aid))
                    cached = {p['id']: p for p in self.places.cached(ids + list(unknown))}
                    region = Region(area['polygon'])
                    for pid in dict.fromkeys(ids + sorted(unknown)):
                        if state['calls'] >= budget or aid in self.stop_flags:
                            break
                        place = cached.get(pid)
                        if place is None:
                            state['calls'] += 1
                            place = await self.places.detail(pid)
                        if place['lat'] is not None and place['lng'] is not None:
                            inside = region.contains(place['lat'], place['lng'])
                            self.store.resolve_place(aid, pid, inside)
                            log['found'] += int(inside)
                else:
                    await self.scan_cells(area,state,budget,log)
                if self.menus and not self.settings.demo and aid not in self.stop_flags:
                    state['menu_running'] = True
                    candidates = self.places.cached(self.store.ids(aid))
                    state['menus'] = await self.menus.run(area_id=aid,places=candidates,
                                                          stopped=lambda:aid in self.stop_flags)
                    log.update(missing=state['menus']['missing'],failed=state['menus']['failed'])
        except Exception as exc:
            from .places import PlacesError
            state['error'] = str(exc) if isinstance(exc, PlacesError) else '工作中斷，進度已保留。請查看伺服器紀錄。'
            if not isinstance(exc, PlacesError):
                import logging
                logging.getLogger(__name__).exception('scan failed')
        finally:
            if state['error'] or aid in self.stop_flags:
                log['status'] = '中斷' if state['error'] else '已暫停'
            state['menu_running'] = False
            state['running'] = False

    async def scan_cells(self,area,state,budget,log):
        aid = area['id']
        found_ids = set()
        region = Region(area['polygon'])
        queue, seen = list(area['queue']), set(area['seen'])
        done, saturated = area['completed'], area['saturated']
        while queue and state['calls'] < budget and aid not in self.stop_flags:
            cell = queue[0]  # Failed request remains at the front.
            state['calls'] += 1
            found = await self.places.nearby(**cell)
            next_queue = queue[1:]
            seen.add(cell_key(cell))
            if len(found) == 20:
                children = region.subdivide(cell)
                if not children:
                    saturated += 1
                pending = {cell_key(c) for c in next_queue}
                for child in children:
                    key = cell_key(child)
                    if key not in seen and key not in pending:
                        next_queue.append(child)
                        pending.add(key)
            ids = [p['id'] for p in found if not permanently_closed(p) and p['lat'] is not None and p['lng'] is not None and region.contains(p['lat'],p['lng'])]
            done += 1
            found_ids.update(ids)
            log['found'] = len(found_ids)
            self.store.checkpoint(aid,next_queue,list(seen),done,saturated,ids)
            queue = next_queue

    async def close(self):
        for aid in self.tasks:
            self.stop_flags.add(aid)
        tasks = [t for t in self.tasks.values() if not t.done()]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
