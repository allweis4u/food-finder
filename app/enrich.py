"""Optional, bounded follow-up to an explicit menu crawl. No Places requests here."""
import asyncio
import hashlib
import json
import secrets
import time
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .catalog import lowest_price, save_catalog
from .evidence import Source, Selection, collect, saved_menu, changes_for
from .geo import distance, Region
from .menu_crawler import same_branch
from .price_review import available, skip_pending


def disconnect(db,state='offline'):
    db.execute('UPDATE ai_worker SET state=?',(state,))
    skip_pending(db)


def check_worker(store):
    with store.db() as db:
        if db.execute("SELECT 1 FROM ai_worker JOIN review_settings USING(id) WHERE state='ready' AND heartbeat<?",
                      (int(time.time())-65,)).fetchone():
            disconnect(db)


def candidate(db,sid,place,area):
    if sid:
        row=db.execute("""SELECT l.*,s.data,s.overrides,s.jpeg IS NOT NULL AS photo,
            r.status,r.reason,r.store_items,r.delivery_items,g.latitude,g.longitude
            FROM local_shops l JOIN shop_sources s ON s.shop_id=l.id
            LEFT JOIN price_reviews r ON r.shop_id=l.id
            LEFT JOIN shop_locations g ON g.shop_id=l.id AND g.address=l.address WHERE l.id=?""",(sid,)).fetchone()
        if not row or row['business_status']=='closed' or row['lunch_service']=='no':
            return
        blocked=set(json.loads(row['overrides']))
        if blocked & {'name','address'}:
            return
        needs=[]
        if not row['photo'] and 'photo' not in blocked:
            needs.append('venue')
        if not row['menu_images'] and 'menu_images' not in blocked:
            needs.append('menu')
        for prefix,channel in [('','price'),('delivery_','delivery')]:
            if row['meal_review'] or blocked & {prefix+'price',prefix+'menu','visit_info',prefix+'source_url'}:
                continue
            review=(row['reason'] or '已複核') if row['status']=='done' else ''
            basis = row['delivery_items' if prefix else 'store_items'] or ''
            if lowest_price(row[prefix+'menu'],row[prefix+'price'],None,None,review,basis) is None:
                needs.append(channel)
        if 'price' not in needs and 'delivery' in needs:
            needs.remove('delivery')
        lat,lng=row['latitude'],row['longitude']
        urls=list(dict.fromkeys(filter(None,[row['visit_source_url'],row['source_url']])))
        name,address=row['name'],row['address']
        signature=hashlib.sha256((row['data']+row['overrides']+str(needs)).encode()).hexdigest()
    elif place:
        name,address=place['name'],place.get('address','')
        lat,lng=place.get('lat'),place.get('lng')
        needs=['price','delivery','venue','menu']
        signature=''
        urls=[]
    else:
        return
    if not address or not needs:
        return
    if area:
        current=db.execute('SELECT polygon FROM areas WHERE id=?',(area,)).fetchone()
        if not current or lat is None or lng is None or not Region(json.loads(current[0])).contains(lat,lng):
            return
    return dict(name=name,address=address,needs=needs,urls=urls,lat=lat,lng=lng,area_id=area,signature=signature)


def schedule(store,items,area,places,manual):
    rid=store.active_run.get()
    now=int(time.time())
    office=store.office()
    by_id={p.get('id'):p for p in places}
    with store.db() as db:
        db.execute('BEGIN IMMEDIATE')
        def summary(text):
            db.execute('INSERT OR REPLACE INTO ai_summary VALUES(?,?)',(rid,text))
        settings=db.execute('SELECT * FROM ai_worker JOIN review_settings USING(id)').fetchone()
        if not settings['enabled'] or not settings['search']:
            summary('已關閉')
            return 0
        if not available(db):
            summary('AI 無法使用，已跳過')
            return 0
        ranked=[]
        for sid,pid in dict.fromkeys(items):
            target=candidate(db,sid,by_id.get(pid),area)
            if not target:
                continue
            if db.execute("""SELECT 1 FROM ai_tasks WHERE shop_id IS ? AND place_id IS ? AND
                (status IN ('pending','running') OR (?=0 AND status='empty' AND created>? AND signature=?))""",
                (sid,pid,manual,now-30*86400,target['signature'])).fetchone():
                continue
            meters=float('inf')
            if office and target['lat'] is not None and target['lng'] is not None:
                meters=distance((office['lat'],office['lng']),(target['lat'],target['lng']))
            ranked.append(('price' not in target['needs'],'delivery' not in target['needs'],meters,sid,pid))
        batch=sorted(ranked,key=lambda x:x[:3])[:settings['batch']]
        db.executemany('INSERT INTO ai_tasks(run_id,shop_id,place_id,area_id,created) VALUES(?,?,?,?,?)',
                       [(rid,sid,pid,area,now) for *_,sid,pid in batch])
        summary(f'符合 {len(ranked)} 家，排入 {len(batch)} 家' if ranked else '無需補查或近期已查過')
        return len(batch)


class Heartbeat(BaseModel):
    state: Literal['ready','missing','login','error']


class Findings(BaseModel):
    token: str
    sources: list[Source] = Field(max_length=5)


class Answer(BaseModel):
    token: str
    selection: Selection | None = None
    failed: bool = False


def routes(store,places):
    router=APIRouter(prefix='/api/price-review')
    # Only keep the current job's verified evidence in memory, never in the queue.
    evidence={}

    def target_for(db,row):
        cached=places.cached([row['place_id']]) if row['place_id'] else []
        return candidate(db,row['shop_id'],cached[0] if cached else None,row['area_id'])

    def active(db,token):
        row=db.execute("SELECT * FROM ai_tasks WHERE token=? AND status='running'",(token,)).fetchone()
        if not row or not available(db):
            raise HTTPException(409,'補查已取消或過期。')
        return row

    @router.post('/heartbeat')
    async def heartbeat(body:Heartbeat):
        with store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if not available(db) and db.execute('SELECT enabled FROM review_settings').fetchone()[0]:
                skip_pending(db)
            if body.state!='ready':
                disconnect(db,body.state)
                evidence.clear()
            else:
                db.execute("UPDATE ai_worker SET state='ready'")
            db.execute('UPDATE review_settings SET heartbeat=?',(int(time.time()),))
        return {'ok':True}

    @router.post('/fill')
    def fill():
        """排一批缺菜單、照片或餐費的店家。每週更新只核對營業狀態，不靠它順便補資料。"""
        with store.db() as db:
            if db.execute("SELECT 1 FROM ai_tasks WHERE status IN ('pending','running')").fetchone():
                return {'queued':0}
            items=[(r[0],None) for r in db.execute("SELECT id FROM local_shops WHERE business_status!='closed'")]
        with store.crawl_run('AI 補查','缺菜單、照片或餐費的店家') as run:
            run['found']=schedule(store,items,None,(),False)
        return {'queued':run['found']}

    @router.post('/search')
    async def claim():
        with store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if not available(db):
                return
            if db.execute("SELECT 1 FROM ai_tasks WHERE status='running'").fetchone():
                return
            for row in db.execute("""SELECT t.* FROM ai_tasks t JOIN crawl_runs c ON c.id=t.run_id
                WHERE t.status='pending' AND c.finished IS NOT NULL
                AND NOT EXISTS (SELECT 1 FROM price_reviews r WHERE r.shop_id=t.shop_id
                    AND r.status IN ('running','pending')) ORDER BY t.id""").fetchall():
                target=target_for(db,row)
                if not target:
                    db.execute("UPDATE ai_tasks SET status='skipped',note='資料過期、已完整或不在範圍內' WHERE id=?",(row['id'],))
                    continue
                token=secrets.token_hex(16)
                db.execute("UPDATE ai_tasks SET status='running',token=?,signature=? WHERE id=?",
                           (token,target['signature'],row['id']))
                db.execute("INSERT INTO ai_usage VALUES(?,'search',?)",(store.month(),row['run_id']))
                evidence.clear()
                return dict(token=token,target={k:target[k] for k in ('name','address','needs','urls')})

    @router.post('/inspect')
    async def inspect(body:Findings):
        with store.db() as db:
            row=active(db,body.token)
            target=target_for(db,row)
            if not target or target['signature']!=row['signature']:
                return []
            pages=saved_menu(db,row['shop_id'],target['needs'])
        try:
            await asyncio.wait_for(collect(body.sources,target,pages),timeout=38)
        except asyncio.TimeoutError:
            pass
        with store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            active(db,body.token)
            if pages:
                db.execute("INSERT INTO ai_usage VALUES(?,'read',?)",(store.month(),row['run_id']))
            evidence[body.token]=pages
        return [{k:v for k,v in page.items() if k not in ('location','pictures')} for page in pages]

    @router.post('/complete')
    async def complete(body:Answer):
        with store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=active(db,body.token)
            pages=evidence.pop(body.token,[])
            target=target_for(db,row)
            sid=row['shop_id']
            status,note='empty',''
            if body.failed:
                status,note='failed','AI 執行失敗，原資料已保留'
            elif not target or target['signature']!=row['signature']:
                status,note='skipped','資料已變更或過期'
            elif pages and body.selection:
                original=json.loads(db.execute('SELECT data FROM shop_sources WHERE shop_id=?',(sid,)).fetchone()[0]) if sid else {}
                changes,credit,photo=changes_for(target,pages,body.selection,original)
                if changes and not sid and any(same_branch(r,target['name'],target['address']) for r in
                        db.execute('SELECT name,address FROM local_shops')):
                    changes={}
                    status,note='skipped','已存在同址門市'
                if changes:
                    context=store.active_run.set(row['run_id'])
                    try:
                        sid=save_catalog(store,changes,sid,from_source=True,menu_credit=credit,
                                         photo_url=photo,transaction=db)['id']
                        status='saved'
                    finally:
                        store.active_run.reset(context)
            db.execute("UPDATE ai_tasks SET token='',status=?,note=?,shop_id=? WHERE id=?",(status,note,sid,row['id']))
        return {'status':status}
    return router
