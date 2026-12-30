"""Optional, bounded follow-up to an explicit menu crawl. No Places requests here."""
import asyncio
import hashlib
import json
import secrets
import time
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import doorplate
from .catalog import lowest_price, save_catalog
from .evidence import Source, Selection, collect, saved_menu, changes_for
from .geo import distance, Region
from .menu_crawler import same_branch
from .price_review import available, skip_pending


RULES='2'     # 核對方式有改進就加一，之前查無證據的店才會再查一次，不用等 30 天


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
            r.status,r.reason,r.store_items,r.delivery_items,g.latitude,g.longitude,g.source_url AS spot_url,w.roads
            FROM local_shops l JOIN shop_sources s ON s.shop_id=l.id
            LEFT JOIN price_reviews r ON r.shop_id=l.id
            LEFT JOIN shop_locations g ON g.shop_id=l.id AND g.address=l.address
            LEFT JOIN shop_roads w ON w.shop_id=l.id AND w.latitude=g.latitude AND w.longitude=g.longitude WHERE l.id=?""",(sid,)).fetchone()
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
        roads=json.loads(row['roads'] or '[]')
        if not address and row['spot_url']:
            roads=doorplate.beside(roads,(lat,lng),doorplate.known_plates(db))
        if not address and roads:
            needs=['address']      # 先有門牌，才能確認網頁講的是不是這家
        signature=hashlib.sha256((RULES+row['data']+row['overrides']+str(needs)).encode()).hexdigest()
    elif place:
        name,address=place['name'],place.get('address','')
        lat,lng=place.get('lat'),place.get('lng')
        needs=['price','delivery','venue','menu']
        signature=''
        urls,roads=[],[]
    else:
        return
    if not (address or 'address' in needs) or not needs:
        return
    if area:
        current=db.execute('SELECT polygon FROM areas WHERE id=?',(area,)).fetchone()
        if not current or lat is None or lng is None or not Region(json.loads(current[0])).contains(lat,lng):
            return
    return dict(name=name,address=address,needs=needs,urls=urls,lat=lat,lng=lng,area_id=area,signature=signature,
                **({'roads':roads,'spot_url':row['spot_url']} if 'address' in needs else {}))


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
        # 清單頁預設只列圈選範圍內的店，範圍外的補了也看不到，所以排在後面。
        chosen=[Region(json.loads(r[0])) for r in db.execute('SELECT polygon FROM areas')]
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
            # 沒查過的先查。分店沒有人寫食記的連鎖店會一直查無證據，不能每天都佔掉名額。
            tried=bool(db.execute('SELECT 1 FROM ai_tasks WHERE shop_id IS ? AND place_id IS ?',(sid,pid)).fetchone())
            outside=bool(chosen) and (target['lat'] is None or target['lng'] is None or
                                      not any(r.contains(target['lat'],target['lng']) for r in chosen))
            ranked.append((outside,tried,not {'price','address'} & set(target['needs']),'delivery' not in target['needs'],meters,sid,pid))
        batch=sorted(ranked,key=lambda x:x[:5])[:settings['batch']]
        db.executemany('INSERT INTO ai_tasks(run_id,shop_id,place_id,area_id,created) VALUES(?,?,?,?,?)',
                       [(rid,sid,pid,area,now) for *_,sid,pid in batch])
        summary(f'符合 {len(ranked)} 家，排入 {len(batch)} 家' if ranked else '無需補查或近期已查過')
        return len(batch)


class Heartbeat(BaseModel):
    state: Literal['ready','missing','login','error']


class Findings(BaseModel):
    token: str
    sources: list[Source] = Field(max_length=8)


class Answer(BaseModel):
    token: str
    selection: Selection | None = None
    failed: bool = False


def routes(store,places):
    with store.db() as db:
        doorplate.init(db)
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
    async def fill():
        """排一批缺菜單、照片或餐費的店家。每週更新只核對營業狀態，不靠它順便補資料。"""
        with store.db() as db:
            if db.execute("SELECT 1 FROM ai_tasks WHERE status IN ('pending','running')").fetchone():
                return {'queued':0}
            items=[(r[0],None) for r in db.execute("SELECT id FROM local_shops WHERE business_status!='closed'")]
        await doorplate.remember_roads(store)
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
                return dict(token=token,target={k:target[k] for k in ('name','address','needs','urls','roads') if k in target})

    async def locate(body,target,known,row,report):
        try:
            found=await asyncio.wait_for(doorplate.find(body.sources,target,known,report),timeout=45)
        except asyncio.TimeoutError:
            found,report['讀取逾時']=None,1
        note=f'找門牌：找到 {len(body.sources)} 個網頁'+''.join(f'，{why} {n}' for why,n in report.items())
        with store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            active(db,body.token)
            db.execute('UPDATE ai_tasks SET note=? WHERE id=?',(note+(f'，{found[0]}' if found else ''),row['id']))
        if found:
            evidence[body.token]=found
        return []

    @router.post('/inspect')
    async def inspect(body:Findings):
        with store.db() as db:
            row=active(db,body.token)
            target=target_for(db,row)
            if not target or target['signature']!=row['signature']:
                return []
            pages=saved_menu(db,row['shop_id'],target['needs'])
            known=doorplate.known_plates(db) if 'address' in target['needs'] else None
        report={}
        if known is not None:
            return await locate(body,target,known,row,report)
        saved=len(pages)
        try:
            await asyncio.wait_for(collect(body.sources,target,pages,report),timeout=45)
        except asyncio.TimeoutError:
            report['讀取逾時']=1
        note=f'找到 {len(body.sources)} 個網頁'+''.join(f'，{why} {n}' for why,n in report.items())
        if len(pages)>saved:
            note+=f'，{len(pages)-saved} 個是這家店'
        with store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            active(db,body.token)
            db.execute('UPDATE ai_tasks SET note=? WHERE id=?',(note,row['id']))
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
            status,note='empty',row['note'] or '沒有找到網頁'
            if body.failed:
                status,note='failed','AI 執行失敗，原資料已保留'
            elif not target or target['signature']!=row['signature']:
                status,note='skipped','資料已變更或過期'
            elif 'address' in target['needs']:
                if pages:
                    address,url=pages
                    info=db.execute('SELECT visit_info FROM local_shops WHERE id=?',(sid,)).fetchone()[0]
                    info='\n'.join(filter(None,[info,f'門牌來源（{datetime.now(ZoneInfo("Asia/Taipei")).date()} 查核）：{url}']))
                    context=store.active_run.set(row['run_id'])
                    try:
                        save_catalog(store,dict(address=address,**({'visit_info':info} if len(info)<=1200 else {}),
                                     location=dict(latitude=target['lat'],longitude=target['lng'],source_url=target['spot_url'])),
                                     sid,from_source=True,transaction=db)
                    finally:
                        store.active_run.reset(context)
                    status='saved'
                    # 有門牌了，同一批接著找菜單和價格。
                    db.execute('INSERT INTO ai_tasks(run_id,shop_id,area_id,created) VALUES(?,?,?,?)',
                               (row['run_id'],sid,row['area_id'],int(time.time())))
            elif pages and body.selection:
                original=json.loads(db.execute('SELECT data FROM shop_sources WHERE shop_id=?',(sid,)).fetchone()[0]) if sid else {}
                changes,credit,photo=changes_for(target,pages,body.selection,original)
                if changes and not sid and any(same_branch(r,target['name'],target['address']) for r in
                        db.execute('SELECT name,address FROM local_shops')):
                    changes={}
                    status,note='skipped','已存在同址門市'
                elif not changes:
                    note+='，但沒有能用的菜單、價格或照片'
                if changes:
                    context=store.active_run.set(row['run_id'])
                    try:
                        sid=save_catalog(store,changes,sid,from_source=True,menu_credit=credit,
                                         photo_url=photo,transaction=db)['id']
                        status='saved'
                    finally:
                        store.active_run.reset(context)
            db.execute("UPDATE ai_tasks SET token='',status=?,note=?,shop_id=? WHERE id=?",(status,note,sid,row['id']))
        return {'status':status,'note':note}
    return router
