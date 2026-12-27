"""每週更新：核對營業狀態、加入地圖上新出現的店家、重讀已設定的菜單來源。"""
import asyncio
import json
import logging
import re
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, HTTPException

from .catalog import save_catalog
from .geo import Region, distance
from .menu_crawler import compact
from .places import PlacesError

KIND = '每週更新'
OSM = '© OpenStreetMap contributors'
STATUS_FIELDS = 'id,displayName,formattedAddress,location,businessStatus'  # Pro 等級，每月有免費額度
RETRY_HOURS = 6

# 一輪最多向 Google 查幾家店。整個每週更新裡只有這一步會用到 Places 請求——找新店家走
# OpenStreetMap，補菜單和價格走 AI 搜尋，兩邊都不經過 Google。
# 每月的免費額度有限（weekly_monthly_limit，預設 1500 次），本來一輪就把名單上每一家都查一次
# （實測 170 次），名單只會越來越長，一兩輪就吃掉一大塊額度。所以改成每輪固定一份。
# check_status 的排序本來就是「最久沒查的排前面」，所以幾週下來每一家都會輪到，不會有店被漏掉。
FIRST_RUN, EVERY_WEEK = 100, 50
AMENITIES = 'restaurant|cafe|fast_food|food_court|ice_cream'
log = logging.getLogger(__name__)


def now():
    return datetime.now(ZoneInfo('Asia/Taipei'))


def plain(name):
    return re.sub(r'[\W_]+','',compact(name)).replace('蕃','番')


def doorplate(address):
    """取出「路名＋門牌」，略過行政區、里別與樓層的寫法差異。"""
    found = re.search(r'([^市縣區里鄉鎮\d]+(?:路|街|大道)(?:[一二三四五六七八九十]段)?(?:\d+巷)?(?:\d+弄)?\d+(?:[-之]\d+)?號)',compact(address or ''))
    return found[1] if found else ''


def same_shop(name, spot, place, address=''):
    """店名相近，且位置在 100 公尺內（門牌相同時 300 公尺），才視為同一家分店。"""
    lat,lng = place.get('lat'),place.get('lng')
    if spot is None or lat is None or lng is None:
        return False
    plate = doorplate(address)
    if distance(spot,(lat,lng)) > (300 if plate and plate == doorplate(place.get('address')) else 100):
        return False
    a,b = plain(name),plain(place.get('name',''))
    return bool(a and b) and (a in b or b in a or SequenceMatcher(None,a,b).ratio() >= .6)


def osm_url(element):
    return f"https://www.openstreetmap.org/{element['type']}/{element['id']}"


def osm_address(tags):
    if tags.get('addr:full'):
        return tags['addr:full'][:250]
    if tags.get('addr:street') and tags.get('addr:housenumber'):
        return ''.join(tags.get(k,'') for k in ('addr:city','addr:district','addr:street')) + tags['addr:housenumber'] + '號'
    return ''


class Weekly:
    def __init__(self, store, places, menus, scanner, settings):
        self.store,self.places,self.menus,self.scanner,self.settings = store,places,menus,scanner,settings
        self.task = None
        with store.db() as db:
            db.executescript('''
              CREATE TABLE IF NOT EXISTS shop_status (
                shop_id INTEGER PRIMARY KEY REFERENCES local_shops(id) ON DELETE CASCADE,
                place_id TEXT NOT NULL DEFAULT '', state TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
                checked TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS osm_seen (url TEXT PRIMARY KEY, first_seen TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS osm_seen_area (area_id INTEGER PRIMARY KEY, polygon TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS weekly_state (
                id INTEGER PRIMARY KEY CHECK(id=1), first_done INTEGER NOT NULL DEFAULT 0);
            ''')
            db.execute('INSERT OR IGNORE INTO weekly_state(id) VALUES(1)')

    @property
    def running(self):
        return self.task is not None and not self.task.done()

    def start(self):
        if self.running or self.scanner.lock.locked() or self.menus.lock.locked():
            raise ValueError('已有工作執行中，請等待完成。')
        self.task = asyncio.create_task(self.run())

    def due(self):
        with self.store.db() as db:
            last = db.execute('SELECT started,status FROM crawl_runs WHERE kind=? ORDER BY id DESC LIMIT 1',(KIND,)).fetchone()
        if not last:
            return True
        # 少算一小時，開始時間才不會每週往後漂移。
        wait = timedelta(days=7,hours=-1) if last['status'] == '完成' else timedelta(hours=RETRY_HOURS)
        return now() - datetime.fromisoformat(last['started']) >= wait

    async def loop(self):
        while True:
            await asyncio.sleep(300)
            try:
                if self.due():
                    self.start()
            except ValueError:
                pass
            except Exception:
                log.exception('weekly schedule failed')

    async def run(self):
        try:
            async with self.scanner.lock:
                with self.store.crawl_run(KIND,'營業狀態、新店家與菜單') as counts:
                    problems = []
                    for step in (self.check_status,self.find_new,self.refresh_menus):
                        try:
                            await step(counts)
                        except (PlacesError,httpx.HTTPError,ValueError) as exc:
                            log.warning('%s: %r',step.__name__,exc)
                            problems.append(step.__name__)
                    if problems:
                        counts['status'] = '部分失敗'
                    else:
                        # 第一輪順利跑完才換成每週的額度。中斷的那幾輪沒盤完名單，不算數。
                        with self.store.db() as db:
                            db.execute('UPDATE weekly_state SET first_done=1 WHERE id=1')
        except Exception:
            log.exception('weekly update failed')

    def budget(self):
        """這一輪的 Google 請求上限。第一輪多給一點，把名單盤一遍，之後每週一份固定的量。

        用一個旗標記「第一輪跑完了」，不是數跑過幾次：中斷或配額用完的那幾輪沒把名單盤完，
        下一輪還是該用第一輪的額度。
        """
        with self.store.db() as db:
            done = db.execute('SELECT first_done FROM weekly_state WHERE id=1').fetchone()
        return EVERY_WEEK if done and done[0] else FIRST_RUN

    def mark(self, shop_id, state, note='', place_id=''):
        with self.store.db() as db:
            db.execute('INSERT OR REPLACE INTO shop_status VALUES(?,?,?,?,?)',
                       (shop_id,place_id,state,note,now().date().isoformat()))

    async def lookup(self, shop, spot):
        """回傳 (店家, 同地點是否有別家店)。已配對的店用 place_id，其餘以店名和位置搜尋。"""
        if shop['place_id']:
            data = await self.places.request('GET','places/'+shop['place_id']+'?languageCode=zh-TW',STATUS_FIELDS,kind='status')
            return self.places.normalize(data),False
        body = {'textQuery':shop['name'],'languageCode':'zh-TW','pageSize':5,
                'locationBias':{'circle':{'center':{'latitude':spot[0],'longitude':spot[1]},'radius':150}}}
        data = await self.places.request('POST','places:searchText',','.join('places.'+f for f in STATUS_FIELDS.split(',')),body,kind='status')
        found = [self.places.normalize(p) for p in data.get('places',[])]
        match = next((p for p in found if same_shop(shop['name'],spot,p,shop['address'])),None)
        return match,any(p['lat'] is not None and distance(spot,(p['lat'],p['lng'])) <= 15 for p in found)

    async def check_status(self, counts):
        with self.store.db() as db:
            shops = [dict(r) for r in db.execute("""SELECT l.id,l.name,l.address,g.latitude,g.longitude,
                coalesce(s.place_id,'') AS place_id FROM local_shops l
                LEFT JOIN shop_locations g ON g.shop_id=l.id LEFT JOIN shop_status s ON s.shop_id=l.id
                WHERE l.business_status!='closed' ORDER BY s.checked,l.id""")]
        errors, asked, budget = 0, 0, self.budget()
        for shop in shops:
            # 額度用完就停。剩下的不是漏掉，是排在後面——下一輪的排序（最久沒查的在前）
            # 自然會把它們挪到最前面。
            if asked >= budget:
                break
            if self.store.usage().get('status',0) >= self.settings.weekly_monthly_limit:
                raise ValueError('本月營業狀態查詢已達上限')
            if shop['latitude'] is None:
                # 沒定位的不送請求，所以不佔額度。
                self.mark(shop['id'],'unknown','沒有店家定位，無法核對')
                continue
            asked += 1
            try:
                place,occupied = await self.lookup(shop,(shop['latitude'],shop['longitude']))
                errors = 0
            except PlacesError:
                errors += 1
                if errors == 3:   # 金鑰或配額問題，不再繼續送請求
                    raise
                continue
            counts['found'] += 1
            status = place and place['business_status']
            pid = place['id'] if place else ''
            if status == 'CLOSED_PERMANENTLY':
                self.mark(shop['id'],'closed','Google 地圖標示永久歇業',pid)
                self.save({'business_status':'closed'},shop['id'])
            elif status == 'CLOSED_TEMPORARILY':
                self.mark(shop['id'],'suspect','Google 地圖標示暫停營業',pid)
            elif status == 'OPERATIONAL':
                self.mark(shop['id'],'open','',pid)
            else:
                note = ('沒有營業狀態' if place else '同地點有店名不同的店家，可能已換店或改名' if occupied
                        else 'Google 地圖附近找不到同名店家，可能已改名或搬遷')
                self.mark(shop['id'],'unknown' if place else 'suspect',note,pid)
            await asyncio.sleep(.15)

    def save(self, changes, shop_id=None):
        # from_source 會保留使用者手動改過的欄位，例如已按「仍在營業」的店。
        return save_catalog(self.store,changes,shop_id,from_source=True)['id']

    async def overpass(self, query):
        async with httpx.AsyncClient(timeout=70,headers={'User-Agent':'FoodFinder/1.0'}) as client:
            for attempt in range(4):
                if attempt:
                    await asyncio.sleep(20*2**attempt)
                try:
                    response = await client.post('https://overpass-api.de/api/interpreter',data={'data':query})
                    response.raise_for_status()
                    data = response.json()
                    if not data.get('remark'):
                        return data['elements']
                except (httpx.HTTPError,ValueError,KeyError) as exc:
                    log.warning('overpass attempt %s: %r',attempt+1,exc)
        raise ValueError('OpenStreetMap 目前無法查詢')

    async def find_new(self, counts):
        with self.store.db() as db:
            area = db.execute("""SELECT a.id,a.polygon FROM areas a LEFT JOIN catalog_area c ON c.area_id=a.id
                WHERE a.mode='google' ORDER BY c.area_id IS NULL,a.id DESC LIMIT 1""").fetchone()
            seen = {r[0] for r in db.execute('SELECT url FROM osm_seen')}
            saved = [(r['name'],(r['latitude'],r['longitude'])) for r in db.execute(
                'SELECT name,latitude,longitude FROM local_shops JOIN shop_locations ON shop_id=id')]
        if not area:
            return
        polygon = json.loads(area['polygon'])
        region = Region(polygon)
        points = ' '.join(f'{lat} {lng}' for lat,lng in polygon)
        elements = await self.overpass(f'[out:json][timeout:50];nwr["name"]["amenity"~"^({AMENITIES})$"](poly:"{points}");out center tags;')
        with self.store.db() as db:
            baseline = db.execute('SELECT 1 FROM osm_seen_area WHERE area_id=? AND polygon=?',
                                  (area['id'],area['polygon'])).fetchone()
        fresh = [e for e in elements if osm_url(e) not in seen]
        # 第一次或圈選範圍改變時只建立基準，避免一次加入大量既有店家。
        for element in fresh if baseline else []:
            spot = element.get('center') or element
            lat,lng = spot['lat'],spot['lon']
            name = element['tags']['name'][:150]
            if not region.contains(lat,lng) or any(same_shop(name,where,dict(name=n,lat=lat,lng=lng)) for n,where in saved):
                continue
            url = osm_url(element)
            self.save({'name':name,'area_id':area['id'],'address':osm_address(element['tags']),'source':OSM,'source_url':url,
                       'location':{'latitude':lat,'longitude':lng,'source_url':url}})
            counts['found'] += 1
        with self.store.db() as db:
            today = now().date().isoformat()
            db.executemany('INSERT OR IGNORE INTO osm_seen VALUES(?,?)',[(osm_url(e),today) for e in fresh])
            db.execute('INSERT OR REPLACE INTO osm_seen_area VALUES(?,?)',(area['id'],area['polygon']))

    async def refresh_menus(self, counts):
        result = await self.menus.run(ai=False)
        counts.update(missing=result['missing'],failed=result['failed'])

    def summary(self):
        with self.store.db() as db:
            rows = [dict(r) for r in db.execute("""SELECT l.id,l.name,l.address,coalesce(s.note,'') AS note,
                CASE WHEN l.business_status='closed' THEN 'closed' ELSE s.state END AS state
                FROM local_shops l LEFT JOIN shop_status s ON s.shop_id=l.id
                WHERE l.business_status='closed' OR s.state='suspect' ORDER BY l.name""")]
            total = db.execute("SELECT count(*) FROM shop_status WHERE state='open'").fetchone()[0]
            last = db.execute('SELECT started,status FROM crawl_runs WHERE kind=? ORDER BY id DESC LIMIT 1',(KIND,)).fetchone()
            # 名單上還有幾家今天還沒核對到。每輪只查一部分，頁面要說得出來，不然看到「已核對
            # 50 家」會以為其他店被漏掉了。
            waiting = db.execute('SELECT count(*) FROM local_shops l LEFT JOIN shop_status s ON s.shop_id=l.id '
                                 "WHERE l.business_status!='closed' AND (s.checked IS NULL OR s.checked<?)",
                                 (now().date().isoformat(),)).fetchone()[0]
        budget = self.budget()
        return {'open':total,'closed':[r for r in rows if r['state']=='closed'],'suspect':[r for r in rows if r['state']=='suspect'],
                'last':dict(last) if last else None,'running':self.running,
                'budget':budget,'waiting':waiting,'rounds':-(-waiting//budget) if waiting else 0}


def routes(weekly):
    router = APIRouter()

    @router.get('/api/weekly-update')
    def state():
        return weekly.summary()

    @router.post('/api/weekly-update',status_code=202)
    async def start():
        if weekly.settings.demo:
            raise HTTPException(409,'設定 Google Places API 金鑰後即可更新。')
        try:
            weekly.start()
        except ValueError as exc:
            raise HTTPException(409,str(exc))
        return {'ok':True}

    return router
