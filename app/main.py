import asyncio
import math
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, HttpUrl, model_validator
import soupsieve
from starlette.middleware.trustedhost import TrustedHostMiddleware
from .config import Settings
from .catalog import catalog_routes
from .price_review import routes as price_review_routes
from .menu_crawler import MenuCrawler
from . import assistant, enrich
from .geo import Region
from .places import Places, PlacesError, permanently_closed
from .scanner import Scanner
from .store import Store
from .weekly import Weekly, routes as weekly_routes

ROOT = Path(__file__).parent


def duration(started, finished):
    if not finished:
        return '—'
    try:
        seconds = int((datetime.fromisoformat(finished)-datetime.fromisoformat(started)).total_seconds())
    except (TypeError, ValueError):
        return '—'
    return f'{seconds//60} 分 {seconds%60} 秒' if seconds >= 60 else f'{seconds} 秒'


class AreaInput(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    polygon: list[tuple[float, float]] = Field(min_length=3, max_length=100)

    @model_validator(mode='after')
    def valid(self):
        self.name = self.name.strip()
        if not self.name:
            raise ValueError('請輸入區域名稱。')
        if self.polygon[0] == self.polygon[-1]:
            self.polygon.pop()
        if len(set(self.polygon)) < 3:
            raise ValueError('至少需要三個不同的頂點。')
        for lat, lng in self.polygon:
            if not math.isfinite(lat) or not math.isfinite(lng) or not (-80 <= lat <= 80 and -180 <= lng <= 180):
                raise ValueError('經緯度超出支援範圍。')
        Region(self.polygon)
        return self


class NearbyInput(BaseModel):
    max_results: int = Field(20, ge=1, le=20)
    lat: float = Field(ge=-80, le=80, allow_inf_nan=False)
    lng: float = Field(ge=-180, le=180, allow_inf_nan=False)
    radius: int = Field(500, ge=300, le=2000)


class JobInput(BaseModel):
    limit: int = Field(20, ge=1, le=200)


class OfficeInput(BaseModel):
    address: str = Field(min_length=1,max_length=180,pattern=r'\S')
    lat: float = Field(ge=-80,le=80,allow_inf_nan=False)
    lng: float = Field(ge=-180,le=180,allow_inf_nan=False)


class PlaceLabelInput(BaseModel):
    label: str = Field(max_length=120)


class MenuSourceInput(BaseModel):
    url: HttpUrl
    label: str = Field(default='店家官網',min_length=1,max_length=150)
    selector: str = Field(default='',max_length=1600)
    title_key: str = Field(default='',max_length=150)


def create_app(settings=None):
    settings = settings or Settings()
    store = Store(settings.database_path)
    places = Places(settings,store)
    menus = MenuCrawler(store)
    scanner = Scanner(store,places,settings,menus)
    weekly = Weekly(store,places,menus,scanner,settings)
    offline = settings.demo and bool(store.areas('google'))
    demo = settings.demo and not offline
    mode = 'demo' if demo else 'google'
    store.mode = mode
    mode_label = '本機模式' if offline else ('示範模式' if demo else 'Google Places')
    lat,lng = settings.default_lat,settings.default_lng
    sample_polygon = [[lat-.003,lng-.004],[lat-.003,lng+.004],[lat+.003,lng+.004],[lat+.003,lng-.004]] if demo else None
    sample_name = '公司周邊・示範區域'

    @asynccontextmanager
    async def lifespan(app):
        with store.db() as db:
            enrich.disconnect(db)
            db.execute("UPDATE crawl_runs SET status='服務重啟中斷' WHERE finished IS NULL AND status='執行中'")
        if demo:
            places.remember(places.demo_places)
            if not store.areas(mode):
                region = Region(sample_polygon)
                aid = store.create(sample_name,sample_polygon,region.grid(),mode)
                store.checkpoint(aid,region.grid(),[],0,0,[p['id'] for p in places.demo_places if region.contains(p['lat'],p['lng'])])
        async def expire_content():
            while True:
                await asyncio.sleep(30)
                places.prune()
                enrich.check_worker(store)
        cleanup = asyncio.create_task(expire_content())
        schedule = asyncio.create_task(weekly.loop()) if settings.weekly_update and not settings.demo else None
        try:
            yield
        finally:
            cleanup.cancel()
            jobs = [cleanup] + [t for t in (schedule,weekly.task) if t]
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            await scanner.close()
            await places.client.aclose()

    app = FastAPI(title='巷口 Food Finder',lifespan=lifespan)
    app.state.store,app.state.places,app.state.scanner = store,places,scanner
    app.add_middleware(TrustedHostMiddleware,allowed_hosts=['127.0.0.1','localhost','[::1]','testserver'])
    app.mount('/static',StaticFiles(directory=ROOT/'static'),name='static')
    def header_context(request: Request):
        with store.db() as db:
            count = db.execute('SELECT count(*) FROM areas WHERE mode=?', (mode,)).fetchone()[0]
        return dict(area_count=count, mode_label=mode_label,
                    usage_month=store.month(), request_count=sum(store.usage().values()))

    templates = Jinja2Templates(directory=ROOT/'templates', context_processors=[header_context])
    app.include_router(catalog_routes(store, templates, settings.google_maps_browser_key, mode, sample_name, sample_polygon))
    app.include_router(price_review_routes(store))
    app.include_router(weekly_routes(weekly))
    app.include_router(enrich.routes(store,places))
    app.include_router(assistant.routes(store,templates))

    @app.get('/history',response_class=HTMLResponse)
    def crawl_history(request:Request,page:int=Query(1,ge=1),month:str=Query('',pattern=r'^(?:\d{4}-(?:0[1-9]|1[0-2]))?$'),
                      kind:str=Query('',max_length=80),tab:Literal['runs','settings']='runs'):
        current=store.month()
        month=month or current
        with store.db() as db:
            db.execute('BEGIN')
            review = db.execute("""SELECT enabled,search,batch,CASE WHEN heartbeat>strftime('%s','now')-65
                THEN state ELSE 'offline' END AS state FROM review_settings JOIN ai_worker USING(id)""").fetchone()
            review_counts = dict(db.execute('SELECT status,count(*) FROM price_reviews GROUP BY status'))
            months = sorted({current,month} | {r[0] for r in db.execute("""SELECT substr(started,1,7) FROM crawl_runs
                UNION SELECT month FROM requests UNION SELECT month FROM ai_usage""")},reverse=True)
            calls = dict(db.execute('SELECT kind,count(*) FROM requests WHERE month=? GROUP BY kind',(month,)))
            ai = dict(db.execute('SELECT kind,count(*) FROM ai_usage WHERE month=? GROUP BY kind',(month,)))
            period=(month+'%',)
            totals=db.execute("""SELECT count(*) AS runs,coalesce(sum(found),0) AS found,coalesce(sum(calls),0) AS linked,
                coalesce(sum(CASE WHEN calls>0 THEN found ELSE 0 END),0) AS google_found
                FROM crawl_runs WHERE started LIKE ? AND kind NOT LIKE '示範%'""",period).fetchone()
            saved=db.execute("""SELECT count(DISTINCT shop_id) FROM crawl_saved JOIN crawl_runs ON id=run_id
                WHERE started LIKE ? AND kind NOT LIKE '示範%'""",period).fetchone()[0]
            kinds = [r[0] for r in db.execute('SELECT DISTINCT kind FROM crawl_runs WHERE started LIKE ? ORDER BY kind',period)]
            chosen=(*period,kind,kind)
            total = db.execute("SELECT count(*) FROM crawl_runs WHERE started LIKE ? AND (?='' OR kind=?)",chosen).fetchone()[0]
            pages = max(1,(total+19)//20)
            page = min(page,pages)
            runs = [dict(row) for row in db.execute("SELECT * FROM crawl_runs WHERE started LIKE ? AND (?='' OR kind=?) ORDER BY id DESC LIMIT 20 OFFSET ?",
                                                      (*chosen,(page-1)*20))]
            for run in runs:
                rid=(run['id'],)
                run['duration']=duration(run['started'],run['finished'])
                run['shops'] = [r[0] for r in db.execute('SELECT name FROM crawl_saved WHERE run_id=? ORDER BY name',rid)]
                run['ai_calls']=db.execute('SELECT count(*) FROM ai_usage WHERE run_id=?',rid).fetchone()[0]
                run['tasks']=dict(db.execute('SELECT status,count(*) FROM ai_tasks WHERE run_id=? GROUP BY status',rid))
                note=db.execute('SELECT note FROM ai_summary WHERE run_id=?',rid).fetchone()
                run['note']=note[0] if note else ''
                run['notes']=[r[0] for r in db.execute("SELECT DISTINCT note FROM ai_tasks WHERE run_id=? AND note!='' AND status NOT IN ('empty','saved')",rid)]
        return templates.TemplateResponse(request=request,name='history.html',context=dict(
            runs=runs,tab=tab,kind=kind,kinds=kinds,page=page,pages=pages,review=review,review_counts=review_counts,months=months,
            month=month,current=current,weekly=weekly.summary(),weekly_on=settings.weekly_update and not settings.demo,calls=calls,ai=ai,totals=totals,saved=saved))

    @app.put('/api/catalog/{shop_id}/menu-source')
    def configure_menu_source(shop_id:int,source:MenuSourceInput):
        if source.url.scheme != 'https' or (source.selector and not source.title_key.strip()):
            raise HTTPException(422,'請提供 HTTPS 來源，有圖片選取條件時也需提供識別店家的標題。')
        if source.selector:
            try:
                soupsieve.compile(source.selector)
            except soupsieve.SelectorSyntaxError:
                raise HTTPException(422,'圖片選取條件無效。')
        with store.db() as db:
            if not db.execute('SELECT 1 FROM local_shops WHERE id=?',(shop_id,)).fetchone():
                raise HTTPException(404,'找不到本機店家。')
            db.execute('INSERT OR REPLACE INTO menu_sources(shop_id,url,label,selector,title_key) VALUES(?,?,?,?,?)',
                       (shop_id,str(source.url),source.label,source.selector,source.title_key))
        return {'id':shop_id}

    @app.post('/api/catalog/{shop_id}/crawl-menu')
    async def crawl_menu(shop_id:int):
        if menus.lock.locked():
            raise HTTPException(409,'已有菜單抓取工作執行中。')
        with store.db() as db:
            shop = db.execute('SELECT name FROM local_shops WHERE id=?',(shop_id,)).fetchone()
        if not shop:
            raise HTTPException(404,'找不到本機店家。')
        with store.crawl_run('店家菜單',shop['name']) as log:
            result = await menus.run(shop_id=shop_id)
            log.update(found=1,missing=result['missing'],failed=result['failed'])
        return result

    @app.middleware('http')
    async def local_writes(request,call_next):
        if request.method not in ('GET','HEAD','OPTIONS'):
            origin = request.headers.get('origin')
            if request.headers.get('sec-fetch-site') == 'cross-site' or (origin and urlsplit(origin).netloc != request.headers.get('host')):
                return JSONResponse({'detail':'僅接受本機頁面發出的操作。'},status_code=403)
        response = await call_next(request)
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
        return response

    @app.exception_handler(PlacesError)
    async def api_error(request,exc):
        return JSONResponse({'detail':str(exc)},status_code=502)

    def area_or_404(aid):
        area = store.get(aid,mode)
        if not area:
            raise HTTPException(404,'找不到此區域。')
        return area

    def public_area(area):
        return {k:v for k,v in area.items() if k not in ('queue','seen')} | {'pending':len(area['queue']), 'job':scanner.status.get(area['id'],dict(running=False))}

    def require_places():
        if offline:
            raise HTTPException(409,'設定 Google Places API 金鑰後即可查詢。')

    @app.get('/explore',response_class=HTMLResponse)
    async def index(request:Request):
        office = store.office()
        return templates.TemplateResponse(request=request,name='index.html',context={'config':{'demo':demo,'offline':offline,'mapKey':settings.google_maps_browser_key,'lat':office['lat'] if office else settings.default_lat,'lng':office['lng'] if office else settings.default_lng,'office':office,'maxRequests':settings.max_requests_per_scan}})

    @app.put('/api/office')
    def set_office(body:OfficeInput):
        with store.db() as db:
            db.execute('INSERT OR REPLACE INTO office(id,address,lat,lng) VALUES(1,?,?,?)',
                       (body.address.strip(),body.lat,body.lng))
        return body

    @app.get('/api/state')
    async def state():
        return {'demo':demo,'areas':[public_area(a) for a in store.areas(mode)],'usage':store.usage(),'month':store.month()}

    @app.post('/api/areas',status_code=201)
    async def create_area(body:AreaInput):
        region = Region(body.polygon)
        inside, _ = places.located_ids(region)
        aid = store.create(body.name,body.polygon,region.grid(),mode,inside)
        return public_area(area_or_404(aid))

    @app.put('/api/areas/{aid}')
    async def update_area(aid:int, body:AreaInput):
        area = area_or_404(aid)
        if scanner.active(aid):
            raise HTTPException(409, '請先暫停此區域的工作。')
        vertices = [list(point) for point in body.polygon]
        region = Region(vertices)
        queue = region.grid() if vertices != area['polygon'] else None
        inside, outside = places.located_ids(region) if queue is not None else ([], [])
        store.update_area(aid, body.name, vertices, queue, inside, outside)
        if queue is not None:
            scanner.status.pop(aid, None)
        return public_area(area_or_404(aid))

    @app.delete('/api/areas/{aid}')
    async def delete_area(aid:int):
        area_or_404(aid)
        if scanner.active(aid):
            raise HTTPException(409,'請先暫停此區域的工作。')
        store.delete(aid)
        scanner.status.pop(aid,None)
        return {'ok':True}

    @app.post('/api/areas/{aid}/reset')
    async def reset(aid:int):
        area = area_or_404(aid)
        if scanner.active(aid):
            raise HTTPException(409,'請先暫停此區域的工作。')
        store.reset(aid,Region(area['polygon']).grid())
        scanner.status.pop(aid,None)
        return {'ok':True}

    @app.post('/api/areas/{aid}/scan',status_code=202)
    async def scan(aid:int,body:JobInput):
        area = area_or_404(aid)
        require_places()
        try:
            scanner.start(area,limit=body.limit)
        except ValueError as exc:
            raise HTTPException(409,str(exc))
        return {'ok':True}

    @app.post('/api/areas/{aid}/refresh',status_code=202)
    async def refresh(aid:int,body:JobInput):
        area = area_or_404(aid)
        require_places()
        try:
            scanner.start(area,kind='refresh',limit=body.limit)
        except ValueError as exc:
            raise HTTPException(409,str(exc))
        return {'ok':True}

    @app.post('/api/areas/{aid}/stop')
    async def stop(aid:int):
        area_or_404(aid)
        scanner.stop_flags.add(aid)
        return {'ok':True}

    @app.post('/api/nearby')
    async def nearby(body:NearbyInput):
        require_places()
        if scanner.lock.locked():
            raise HTTPException(409,'掃描工作執行中，請稍後查詢。')
        async with scanner.lock:
            with store.crawl_run('示範附近查詢' if settings.demo else 'Google 附近查詢',
                                 f'{body.lat:.5f}, {body.lng:.5f} · {body.radius} 公尺') as log:
                found = await places.nearby(body.lat,body.lng,body.radius, max_results=body.max_results)
                found = [place for place in found if not permanently_closed(place)]
                log['found'] = len(found)
                summary = None if settings.demo else await menus.run(places=found,include_saved=False)
                if summary:
                    log.update(missing=summary['missing'],failed=summary['failed'])
        return {'places':found,'total':len(found),'menus':summary}

    @app.get('/api/areas/{aid}/places')
    async def area_places(aid:int):
        area = area_or_404(aid)
        region = Region(area['polygon'])
        ids = store.ids(aid)
        cached = places.cached(ids)
        found = [p for p in cached if not permanently_closed(p) and p['lat'] is not None and p['lng'] is not None and region.contains(p['lat'], p['lng'])]
        unknown = len(store.unknown_ids(aid)) + sum(p['lat'] is None or p['lng'] is None for p in cached)
        cached_ids = {p['id'] for p in cached}
        missing_ids = [pid for pid in ids if pid not in cached_ids]
        return {'places': found, 'total': len(found) + len(missing_ids), 'missing': len(missing_ids),
                'unknown': unknown, 'missing_ids': missing_ids, 'labels': store.labels(aid, mode)}

    @app.put('/api/areas/{aid}/places/{place_id}/label')
    async def label_place(aid:int, place_id:str, body:PlaceLabelInput):
        area_or_404(aid)
        label = body.label.strip()
        if not store.set_label(aid, mode, place_id, label):
            raise HTTPException(404, '此區域沒有這筆店家。')
        return {'label': label}

    @app.get('/api/crawl-runs')
    def crawl_runs():
        with store.db() as db:
            runs=[dict(r) for r in db.execute('SELECT kind,scope,started,finished,status,found,failed FROM crawl_runs ORDER BY id DESC LIMIT 5')]
            return {'shops':db.execute('SELECT count(*) FROM local_shops').fetchone()[0],'runs':runs}

    @app.get('/health')
    async def health():
        return {'ok':True,'demo':demo}

    @app.get('/terms',response_class=HTMLResponse)
    async def terms(request: Request):
        return templates.TemplateResponse(request=request, name='terms.html')

    return app


app = create_app()
