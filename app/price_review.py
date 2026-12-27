"""Queue one evidence-bound price review per shop. The host runs the signed-in CLI."""
import hashlib
import json
import re
import secrets
import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field


def sync_review(db, shop_id, data, from_source, run_id=None):
    from .catalog import _PRICE, meal_estimate
    candidates = []
    for channel,prefix in [('store',''),('delivery','delivery_')]:
        for line in [*data[prefix+'menu'].splitlines(),data[prefix+'price']]:
            if line and not meal_estimate(line) and (_PRICE.search(line) or re.fullmatch(r'\d+(?:\.\d+)?',line)):
                candidates.append({'channel':channel,'line':line})
    evidence = {k:data.get(k,'') for k in ('name','address','visit_info','menu','price','delivery_menu','delivery_price','source','delivery_source')}
    evidence['candidates'] = candidates
    payload = json.dumps(evidence,ensure_ascii=False,sort_keys=True)
    fingerprint = hashlib.sha256(payload.encode()).hexdigest()
    row = db.execute('SELECT fingerprint,status,payload FROM price_reviews WHERE shop_id=?',(shop_id,)).fetchone()
    if row and row['fingerprint']==fingerprint and row['status']!='failed':
        return
    # A new estimate or a source note does not change previously verified menu lines.
    if row and row['status']=='done' and not data.get('meal_review'):
        old=json.loads(row['payload'])
        if all(old.get(k)==evidence[k] for k in ('name','address','candidates','source','delivery_source')):
            db.execute('UPDATE price_reviews SET fingerprint=?,payload=? WHERE shop_id=?',(fingerprint,payload,shop_id))
            return
    enabled = available(db)
    if from_source and enabled and candidates and not data.get('meal_review'):
        db.execute("""INSERT OR REPLACE INTO price_reviews(shop_id,fingerprint,payload,status,run_id)
                      VALUES(?,?,?,'pending',?)""",(shop_id,fingerprint,payload,run_id))
    elif row and row['fingerprint']!=fingerprint:
        db.execute('DELETE FROM price_reviews WHERE shop_id=?',(shop_id,))


def available(db):
    return bool(db.execute("""SELECT enabled AND state='ready' AND heartbeat>? FROM review_settings
        JOIN ai_worker USING(id)""",(int(time.time())-65,)).fetchone()[0])


def skip_pending(db):
    db.execute("UPDATE ai_tasks SET status='skipped',token='',note='AI 未連線或已關閉' WHERE status IN ('pending','running')")
    db.execute("DELETE FROM price_reviews WHERE status IN ('pending','running')")


class ReviewSwitch(BaseModel):
    search: bool | None = None
    batch: int | None = Field(None,ge=1,le=30)
    enabled: bool


class ReviewResult(BaseModel):
    token: str
    eligible: list[int] = Field(default_factory=list,max_length=1000)
    reason: str = Field('',max_length=600)
    failed: bool = False


def routes(store):
    router = APIRouter(prefix='/api/price-review')

    @router.put('/settings')
    def configure(setting:ReviewSwitch):
        with store.db() as db:
            db.execute('UPDATE review_settings SET enabled=? WHERE id=1',(setting.enabled,))
            db.execute("UPDATE ai_worker SET search=coalesce(?,search),batch=coalesce(?,batch)",(setting.search,setting.batch))
            if not setting.enabled:
                skip_pending(db)
            elif setting.search is False:
                db.execute("UPDATE ai_tasks SET status='skipped',token='',note='補查已關閉' WHERE status IN ('pending','running')")
        return setting

    @router.post('/claim')
    def claim():
        now = int(time.time())
        with store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if not available(db):
                return None
            row = db.execute("""SELECT shop_id,payload FROM price_reviews r WHERE
                             (status='pending' OR (status='running' AND expires<?))
                             AND NOT EXISTS (SELECT 1 FROM crawl_runs c WHERE c.id=r.run_id AND c.finished IS NULL AND c.status='執行中')
                             ORDER BY shop_id LIMIT 1""",(now,)).fetchone()
            if not row:
                return None
            token = secrets.token_hex(16)
            db.execute("UPDATE price_reviews SET status='running',token=?,expires=? WHERE shop_id=?",
                       (token,now+240,row['shop_id']))
            db.execute("INSERT INTO ai_usage SELECT ?, 'review',run_id FROM price_reviews WHERE shop_id=?",(store.month(),row['shop_id']))
            return {'id':row['shop_id'],'token':token,'evidence':json.loads(row['payload'])}

    @router.post('/queue-saved')
    def queue_saved():
        with store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if not available(db):
                raise HTTPException(409,'請確認 AI 已啟用且已連線。')
            for row in db.execute("SELECT * FROM local_shops WHERE meal_review=''").fetchall():
                sync_review(db,row['id'],dict(row),True)
        return {'ok':True}

    @router.post('/{shop_id}/result')
    def finish(shop_id:int, result:ReviewResult):
        with store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("SELECT payload FROM price_reviews WHERE shop_id=? AND status='running' AND token=?",
                             (shop_id,result.token)).fetchone()
            if not row:
                raise HTTPException(409,'這份菜單已更新或複核已取消。')
            options = json.loads(row['payload'])['candidates']
            if any(i<0 or i>=len(options) for i in result.eligible) or not result.reason.strip():
                raise HTTPException(422,'複核結果缺少依據或引用了不存在的品項。')
            selected = {'store':[],'delivery':[]}
            for i in sorted(set(result.eligible)):
                entry = options[i]
                selected[entry['channel']].append(entry['line'])
            db.execute("""UPDATE price_reviews SET status=?,reason=?,store_items=?,delivery_items=?,token=''
                        WHERE shop_id=?""",('failed' if result.failed else 'done',result.reason,
                        '\n'.join(selected['store']),'\n'.join(selected['delivery']),shop_id))
        return {'ok':True}

    return router
