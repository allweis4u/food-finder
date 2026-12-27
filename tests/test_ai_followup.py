import io
import json
import time
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from bs4 import BeautifulSoup
from PIL import Image
from app import menu_crawler
from app.catalog import save_catalog
from app.config import Settings
from app.main import create_app
import price_review_worker as worker


BASE='/api/price-review/'
URL='https://lunch.example/food'
ADDR='台中市西區五權路17號'


@pytest.fixture
def client(tmp_path,monkeypatch):
    settings=Settings(_env_file=None,database_path=str(tmp_path/'test.sqlite3'),google_places_api_key='fake',google_maps_browser_key='')
    app=create_app(settings)
    photo=io.BytesIO()
    Image.new('RGB',(250,300)).save(photo,'JPEG')
    async def get(_,url,limit):
        if '/wp-json/' in url:
            return b'[]',url
        if url.endswith('.jpg'):
            return photo.getvalue(),url
        geo=json.dumps(dict(name='小食堂',geo=dict(latitude=24.152,longitude=120.661)))
        html=f'<meta charset="UTF-8"><title>小食堂</title><p>{ADDR} 2024 年 雞肉飯 90元</p><img src="/menu.jpg"><script type="application/ld+json">{geo}</script>'
        return html.encode(),url
    monkeypatch.setattr(menu_crawler,'public_get',get)
    with TestClient(app) as c:
        yield c
        assert app.state.store.usage()=={} or app.state.store.usage()=={'nearby':1}


def ready(c):
    assert c.put(BASE+'settings',json=dict(enabled=True,search=True,batch=1)).is_success
    assert c.post(BASE+'heartbeat',json=dict(state='ready')).is_success


def test_offline_no_backfill_or_paid_requests(client):
    c=client
    c.post('/api/catalog',json=dict(name='小食堂',address=ADDR))
    c.post(BASE+'heartbeat',json=dict(state='login'))
    assert c.post('/api/catalog/1/crawl-menu').json()['ai_queued']==0
    assert '已跳過' in c.get('/history').text
    ready(c)
    c.get('/')
    assert not c.post(BASE+'search').json()
    assert c.post('/api/catalog/1/crawl-menu').json()['ai_queued']==1
    token=c.post(BASE+'search').json()['token']
    c.post(BASE+'heartbeat',json=dict(state='error'))
    assert c.post(BASE+'complete',json=dict(token=token)).status_code==409
    assert c.post(BASE+'queue-saved').status_code==409
    ready(c)
    with c.app.state.store.db() as db:
        db.execute('UPDATE review_settings SET heartbeat=?',(int(time.time())-300,))
    assert c.post('/api/catalog/1/crawl-menu').json()['ai_queued']==0


def test_estimate_evidence_and_versions(client):
    c=client
    ready(c)
    c.post('/api/catalog',json=dict(name='小食堂',address=ADDR))
    c.patch('/api/catalog/1',json=dict(rating=4.4,rating_source='自己'))
    c.post('/api/catalog/1/crawl-menu')
    token=c.post(BASE+'search').json()['token']
    pages=c.post(BASE+'inspect',json=dict(token=token,sources=[dict(url=URL,menu='https://lunch.example/menu.jpg')])).json()
    assert len(pages)==1 and pages[0]['menu']
    pick=dict(page=0,menu=0,year=2024,meals=[dict(dish='雞肉飯',price=90),dict(dish='炒麵',price=5)])
    data=dict(token=token,selection=pick)
    assert c.post(BASE+'complete',json=data).json()['status']=='saved'
    assert c.post(BASE+'complete',json=data).status_code==409
    doc=c.get('/api/catalog/1/source').json()
    assert len(doc['versions'])==2 and doc['data']['price']=='單人餐費（2024 年估算） NT$90–90'
    assert doc['data']['menu_images'] and URL in doc['data']['visit_info']
    assert '4.4' in c.get('/').text and '2024 年到店估算' in c.get('/').text
    assert '已補 1 家' in c.get('/history').text


def test_wrong_branch_no_overwrite_and_stale(client):
    c=client
    ready(c)
    c.post('/api/catalog',json=dict(name='小食堂',address=ADDR.replace('17','1')))
    path='/api/catalog/1/crawl-menu'
    c.post(path)
    token=c.post(BASE+'search').json()['token']
    assert c.post(BASE+'inspect',json=dict(token=token,sources=[dict(url=URL)])).json()==[]
    assert c.post(BASE+'complete',json=dict(token=token)).json()['status']=='empty'
    c.post(path)
    token=c.post(BASE+'search').json()['token']
    c.patch('/api/catalog/1',json={'price':'120元'})
    assert c.post(BASE+'complete',json=dict(token=token)).json()['status']=='skipped'


def test_new_place_needs_independent_source_and_no_repeated_search(client):
    c=client
    ready(c)
    places=c.app.state.places
    details=dict(id='pid',name='小食堂',address=ADDR,lat=24.152,lng=120.661)
    places.remember([details])
    places.nearby=AsyncMock(return_value=[details])
    def crawl():
        return c.post('/api/nearby',json={'lat':24.152,'lng':120.661}).json()['menus']
    assert crawl()['ai_queued']==1
    token=c.post(BASE+'search').json()['token']
    assert c.post(BASE+'inspect',json=dict(token=token,sources=[dict(url=URL)])).json()
    pick=dict(page=0,year=2024,meals=[dict(dish='雞肉飯',price=90)])
    assert c.post(BASE+'complete',json=dict(token=token,selection=pick)).json()['status']=='saved'
    assert c.get('/api/catalog/1/source').json()['data']['source_url']==URL
    assert crawl()['ai_queued']==1
    job=c.post(BASE+'search').json()
    assert 'price' not in job['target']['needs']
    c.post(BASE+'complete',json=dict(token=job['token']))
    assert crawl()['ai_queued']==0


def test_monthly_totals_do_not_mix_calls_and_shops(client):
    store=client.app.state.store
    with store.crawl_run('Google 附近查詢','範圍') as run:
        run['found']=20
        store.record_request('nearby')
        sid=save_catalog(store,{'name':'同一間'},from_source=True)['id']
    with store.crawl_run('補查','同一間'):
        save_catalog(store,{'price':'100元'},sid,from_source=True)
    with store.db() as db:
        db.execute("INSERT INTO requests(month,kind) VALUES('2020-01','details')")
    def totals(path):
        doc=BeautifulSoup(client.get(path).text,'html.parser')
        return [x.text for x in doc.select('.metrics strong')]
    assert totals('/history')==['1','20','1','0']
    assert totals('/history?month=2020-01')==['1','—','0','0']
    assert 'Google 探索' not in client.get('/').text


def test_worker_no_login_or_missing(monkeypatch):
    monkeypatch.setattr(worker,'executable',lambda:None)
    assert worker.available()=='missing'
    monkeypatch.setattr(worker,'executable',lambda:'codex')
    monkeypatch.setattr(worker.subprocess,'run',lambda *a,**kw:worker.subprocess.CompletedProcess([],1))
    assert worker.available()=='login'


@pytest.mark.parametrize('address,title,text,ok',[
    ('400臺中市中區示範路二段1234號','小食堂-示範店 食記','台中 示範路2段1234號',True),
    ('台中市中區範例里範例路51、153號','小食堂示範店','臺中市中區範例路51號',True),
    ('台中市中區示範路二段123號','小食堂示範店','台中 示範路2段1234號',False),       # 門牌只有開頭一樣
    ('台中市中區測試路9號','小食堂示範店','台中 測試路9之2號',False),
    ('台中市中區測試路9號','小食堂示範店','台北市 測試路9號',False),                 # 別的城市
    ('台中市中區測試路9號','小食堂示範店 懶人包','台中 測試路9號',False),
    ('台中市中區測試路9號','別家店','台中 測試路9號 小食堂示範店',False)])
def test_a_page_must_be_about_this_branch(address,title,text,ok):
    from app.evidence import branch
    page=BeautifulSoup(f'<title>{title}</title><p>{text}</p>','html.parser')
    assert bool(branch(page,dict(name='小食堂示範店',address=address)))==ok


def test_ai_picks_a_picture_the_program_downloaded(client,monkeypatch):
    c=client
    noise=io.BytesIO()
    Image.effect_noise((900,1200),90).convert('RGB').save(noise,'JPEG')
    old=menu_crawler.public_get
    async def get(_,url,limit):
        return (noise.getvalue(),url) if url.endswith('.jpg') else await old(_,url,limit)
    monkeypatch.setattr(menu_crawler,'public_get',get)
    ready(c)
    c.post('/api/catalog',json=dict(name='小食堂',address=ADDR))
    assert c.post(BASE+'fill').json()=={'queued':1}
    assert c.post(BASE+'fill').json()=={'queued':0}       # 還沒做完不重複排
    token=c.post(BASE+'search').json()['token']
    pages=c.post(BASE+'inspect',json=dict(token=token,sources=[dict(url=URL)])).json()
    assert len(pages[0]['images'])==1 and 'pictures' not in pages[0]
    pick=dict(page=0,menu=0,menu_image=0,meals=[dict(dish='雞肉飯',price=90)])
    assert c.post(BASE+'complete',json=dict(token=token,selection=pick)).json()=={'status':'saved'}
    with c.app.state.store.db() as db:
        assert db.execute('SELECT menu_images FROM local_shops').fetchone()[0]
    assert '缺菜單、照片或餐費的店家' in c.get('/history').text
