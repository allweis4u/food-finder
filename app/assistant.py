"""AI 助理的網站端：收問題、執行工具、核對答案。

模型在 Windows 上由 assistant_worker.py 呼叫，這裡不碰模型。工具在這裡執行，所以網站自己知道
這一題實際查到了哪些店、哪些金額，答案拿這份紀錄核對，不必相信模型說它查過什麼。

對話只放記憶體，重新啟動就清掉。
"""
import asyncio
import re
import secrets
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from . import tools

LEASE = 240        # 一題最久幾秒，超過就當作失敗
ONLINE = 45        # 多久沒來領工作就算離線
ACCEPT = 3         # 領走題目後幾秒內要回「收到」
KEEP = 200         # 記憶體裡最多留幾題
STEPS = 12         # 一題最多查幾次，避免一直繞
_MONEY = re.compile(r'(?:NT\s*\$|\$|新台幣)\s*(\d[\d,]*)(?:\s*[–—~～至到-]\s*(?:NT\s*\$|\$)?\s*(\d[\d,]*))?'
                    r'|(\d[\d,]*)(?:\s*[–—~～至到-]\s*(\d[\d,]*))?\s*(?:多)?\s*(?:元|塊)', re.I)

_DIGITS = {c:i for i,c in enumerate('零一二三四五六七八九')}|{'兩':2}
_UNITS = {'十':10,'百':100,'千':1000}


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    previous: str = Field('', max_length=64)


class Pick(BaseModel):
    id: int
    reason: str = Field(max_length=400)


class Accept(BaseModel):
    token: str


class Reply(BaseModel):
    token: str
    text: str = Field('', max_length=3000)
    picks: list[Pick] = Field([], max_length=20)
    error: str = Field('', max_length=300)


class Call(BaseModel):
    arguments: dict = {}
    ask: str = ''


def digits(text):
    """把「三百」「兩百五十」「一百五」換成阿拉伯數字，國字寫的金額才核對得到。"""
    def convert(match):
        total, number, unit = 0, 0, 10
        for char in match[0]:
            if char in _UNITS:
                unit = _UNITS[char]
                total, number = total+(number or 1)*unit, 0
            else:
                number = _DIGITS[char]
                unit = 10 if char=='零' else unit
        # 「一百五」是 150，「一百零五」是 105。
        return str(total+number*(unit//10 if match[0][-2] in _UNITS else 1))
    return re.sub('[零一二兩三四五六七八九十百千]*[十百千][零一二兩三四五六七八九十百千]*',
                  lambda m: convert(m) if len(m[0])>1 else str(_UNITS[m[0]]),text)


def amounts(text):
    """文字裡提到的金額。只抓有錢的單位的數字，不管地址、年份和距離。"""
    return {int(n.replace(',','')) for m in _MONEY.finditer(digits(text)) for n in m.groups() if n and n.strip(',')}


def facts(shop):
    """這家店查到的資料裡出現過的金額，包括食記備註裡寫的。"""
    text = '\n'.join([*shop.get('items',[]),*shop.get('menu',[]),*shop.get('delivery_menu',[]),shop.get('notes','')])
    return amounts(text)|({shop['price']} if shop.get('price') is not None else set())


def problems(job, reply):
    """逐項核對，回傳不符的地方；空的代表可以給使用者看。"""
    found, seen = [], job['seen']
    asked = set().union(*(amounts(q) for q in job['questions']))
    # 「150 以內」沒寫元也算使用者說過的數字。
    asked |= {int(n) for q in job['questions'] for n in re.findall(r'\d{1,6}',digits(q))}
    for pick in reply.picks:
        if pick.id not in seen:
            found.append(f'店家 id {pick.id} 沒有出現在這次的查詢結果裡。')
        elif wrong := amounts(pick.reason)-seen[pick.id]['money']-asked:
            found.append(f"「{seen[pick.id]['card']['name']}」的資料裡沒有這些金額：{sorted(wrong)}。")
    # 「我放寬到 200 元」講的是搜尋條件，不是店家的價格。
    everything = (asked|job['bounds']).union(*(s['money'] for s in seen.values()))
    if wrong := amounts(reply.text)-everything:
        found.append(f'說明文字裡的這些金額查無出處：{sorted(wrong)}。')
    if not reply.text.strip():
        found.append('沒有寫說明文字。')
    return found


def summary(name, arguments, result):
    """給使用者看的一行查詢過程。"""
    if name=='search_shops':
        a, parts = arguments, []
        if a.get('keywords'): parts.append('、'.join(a['keywords'][:4])+('…' if len(a['keywords'])>4 else ''))
        if a.get('exclude'): parts.append('不要'+'、'.join(a['exclude'][:3]))
        if a.get('min_price') is not None: parts.append(f"{a['min_price']} 元以上")
        if a.get('max_price') is not None: parts.append(f"{a['max_price']} 元以內")
        if a.get('max_distance_m') is not None: parts.append(f"{a['max_distance_m']} 公尺內")
        if a.get('min_rating') is not None: parts.append(f"{a['min_rating']} 分以上")
        if a.get('lunch')=='known': parts.append('確定中午有開')
        if a.get('everywhere'): parts.append('包含區域外')
        return f"找店：{' · '.join(parts) or '全部店家'} → {result['total']} 家"
    if name=='get_shop':
        return f"看「{result['name']}」的完整資料"
    return '看清單有哪些資料'


def routes(store, templates):
    router = APIRouter()
    jobs = {}
    seen_at = {'worker':float('-inf')}

    def local(request):
        # 查一次就用掉一次訂閱額度，答案也帶著離中心點的距離，都不給訪客。
        if request.headers.get('x-guest'):
            raise HTTPException(403,'這個功能只給本機使用。')

    def running(ask, token):
        job = jobs.get(ask)
        if not job or job['status']!='running' or not secrets.compare_digest(job['token'],token):
            raise HTTPException(409,'這一題已經結束。')
        return job

    def expire():
        for job in jobs.values():
            if job['status']=='running' and time.monotonic()-job['started']>LEASE:
                job.update(status='failed',error='等太久沒有回應，請再問一次。')
        for old in list(jobs)[:-KEEP]:
            if jobs[old]['status'] not in ('waiting','running'):
                del jobs[old]

    def online():
        # 正在答題時不會來領下一題，那段時間也算在線上。
        return time.monotonic()-seen_at['worker']<ONLINE or any(j['status']=='running' for j in jobs.values())

    @router.get('/ask',response_class=HTMLResponse)
    async def page(request:Request):
        local(request)
        return templates.TemplateResponse(request=request,name='ask.html',context={})

    @router.get('/api/ask/status')
    async def status(request:Request):
        local(request)
        expire()
        return {'online':online()}

    @router.post('/api/ask',status_code=202)
    async def ask(body:Question,request:Request):
        local(request)
        expire()
        if sum(j['status'] in ('waiting','running') for j in jobs.values())>=20:
            raise HTTPException(429,'排隊的問題太多，請稍後再問。')
        if not online():
            raise HTTPException(503,'助理還沒開啟。')
        before = jobs.get(body.previous)
        key = secrets.token_urlsafe(9)
        jobs[key] = dict(status='waiting',token='',offered=float('-inf'),question=body.question.strip(),started=0.0,steps=[],calls=0,bounds=set(),
                         text='',shops=[],error='',tries=0,created=time.monotonic(),seconds=None,
                         # 追問時「第二家」要認得出是誰，所以帶著前面的對話和查過的店。
                         history=(before['history']+[dict(question=before['question'],answer=before['text'],
                                  shops=[dict(id=s['id'],name=s['name']) for s in before['shops']])])[-4:] if before else [],
                         seen={k:dict(card=v['card'],money=set(v['money'])) for k,v in before['seen'].items()} if before else {},
                         questions=(before['questions'] if before else [])+[body.question])
        return {'id':key}

    @router.get('/api/ask/{key}')
    async def progress(key:str,request:Request):
        local(request)
        expire()
        if not (job := jobs.get(key)):
            raise HTTPException(404,'找不到這一題，可能網站重新啟動過。')
        return {k:job[k] for k in ('status','steps','text','shops','error','seconds')}

    @router.post('/api/ask-worker/claim')
    async def claim(request:Request,wait:int=20):
        local(request)
        until = time.monotonic()+min(max(wait,0),25)
        while True:
            seen_at['worker'] = time.monotonic()
            for key,job in jobs.items():
                # 助理視窗剛關掉時，等到一半的那次領取還掛著，會把題目領走卻沒人回答。
                # 所以領到要再回一聲「收到」，沒回的過幾秒就讓別人領。
                if job['status']=='waiting' and time.monotonic()-job['offered']>ACCEPT:
                    job.update(offered=time.monotonic(),token=secrets.token_urlsafe(16))
                    return dict(id=key,token=job['token'],question=job['question'],history=job['history'])
            if time.monotonic()>=until:
                return None
            await asyncio.sleep(.3)

    @router.post('/api/ask-worker/{key}/accept')
    async def accept(key:str,body:Accept,request:Request):
        local(request)
        job = jobs.get(key)
        if not job or job['status']!='waiting' or not secrets.compare_digest(job['token'],body.token):
            raise HTTPException(409,'這一題已經交給別人。')
        job.update(status='running',started=time.monotonic())
        return {'ok':True}

    @router.post('/api/ask-worker/{key}/answer')
    async def answer(key:str,body:Reply,request:Request):
        local(request)
        job = running(key,body.token)
        seen_at['worker'] = time.monotonic()
        done = lambda **values: job.update(seconds=round(time.monotonic()-job['created'],1),**values)
        if body.error:
            done(status='failed',error=body.error)
            return {'ok':True,'problems':[]}
        wrong = problems(job,body)
        job['tries'] += 1
        if wrong and job['tries']<2:
            job['steps'].append('核對答案：有對不上資料的地方，重寫一次')
            return {'ok':False,'problems':wrong}
        shops = [job['seen'][p.id]['card']|dict(reason=p.reason) for p in body.picks if p.id in job['seen']]
        text = body.text
        if wrong:
            # 改過一次還是對不上，寧可不給文字，只列資料庫裡的內容。
            text = '這次整理的說明有對不上資料的地方，所以沒有顯示。下面只列出查到的店家資料。' if shops else '這次的回答對不上店家資料，所以沒有顯示。請換個方式再問一次。'
            shops = [s|dict(reason='') for s in shops]
        done(status='done',text=text,shops=shops,checked=not wrong)
        return {'ok':True,'problems':wrong}

    @router.get('/api/tools')
    async def listed(request:Request):
        local(request)
        return tools.describe()

    @router.post('/api/tools/{name}')
    def use(name:str,body:Call,request:Request):
        local(request)
        job = None
        if body.ask:
            key,_,token = body.ask.partition(':')
            job = running(key,token)
            job['calls'] += 1
            if job['calls']>STEPS:
                raise HTTPException(422,'這一題查太多次了，請用已經查到的資料回答。')
        try:
            result = tools.call(store,name,body.arguments)
        except ValueError as exc:
            raise HTTPException(422,str(exc)) from None
        if job:
            job['bounds'] |= {body.arguments[k] for k in ('min_price','max_price') if type(body.arguments.get(k)) is int}
            job['steps'].append(summary(name,body.arguments,result))
            for shop in {'search_shops':result.get('shops'),'get_shop':[result]}.get(name,[]):
                known = job['seen'].get(shop['id'])
                card = {k:shop[k] for k in ('id','name','address','distance_m','price','price_kind','rating','rating_source','lunch','warning','items')}
                # 看完整菜單時不要蓋掉搜尋結果：搜尋的價格是照這一題的條件挑出來的。
                job['seen'][shop['id']] = dict(card=known['card'] if known and name=='get_shop' else card,
                                               money=facts(shop)|(known['money'] if known else set()))
        return result

    return router
