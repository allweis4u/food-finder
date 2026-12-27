import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app import weekly as module
from app.catalog import save_catalog
from app.config import Settings
from app.main import create_app
from app.menu_crawler import MenuCrawler
from app.places import Places, PlacesError
from app.scanner import Scanner
from app.store import Store

POLYGON = [[24.15,120.66],[24.15,120.67],[24.16,120.67],[24.16,120.66]]


@pytest.fixture
def job(tmp_path,monkeypatch):
    settings = Settings(_env_file=None,database_path=str(tmp_path/'t.sqlite3'),google_places_api_key='test')
    store = Store(settings.database_path)
    places,menus = Places(settings,store),MenuCrawler(store)
    monkeypatch.setattr(module.asyncio,'sleep',AsyncMock())
    store.create('公司',POLYGON,[],'google')
    return module.Weekly(store,places,menus,Scanner(store,places,settings,menus),settings)


def add(job,name,lat=24.155,lng=120.665):
    return save_catalog(job.store,{'name':name,'location':dict(latitude=lat,longitude=lng,source_url='https://example.org/')})['id']


def google(name,status,lat=24.155,lng=120.665):
    return {'id':'g-'+name,'displayName':{'text':name},'location':{'latitude':lat,'longitude':lng},'businessStatus':status}


def status(job,sid):
    with job.store.db() as db:
        return db.execute('SELECT business_status FROM local_shops WHERE id=?',(sid,)).fetchone()[0]


def test_only_confirmed_match_is_hidden_and_manual_choice_wins(job):
    gone,far,paused = add(job,'老王麵店'),add(job,'八方雲集'),add(job,'小林咖啡')
    answers = {'老王麵店':google('老王麵店 本店','CLOSED_PERMANENTLY'),
               '八方雲集':google('八方雲集','CLOSED_PERMANENTLY',lat=24.158),
               '小林咖啡':google('小林咖啡','CLOSED_TEMPORARILY')}
    async def request(method,path,fields,body=None,kind=None):
        if method == 'GET':
            return next(p for p in answers.values() if path.startswith('places/'+p['id']+'?'))
        return {'places':[answers[body['textQuery']]]}
    job.places.request = request
    asyncio.run(job.check_status(dict(found=0)))
    assert (status(job,gone),status(job,far),status(job,paused)) == ('closed','','')
    summary = job.summary()
    assert [s['id'] for s in summary['closed']] == [gone]
    assert {s['id'] for s in summary['suspect']} == {far,paused}
    save_catalog(job.store,{'business_status':''},gone)
    asyncio.run(job.check_status(dict(found=0)))
    assert status(job,gone) == ''


def test_same_doorplate_allows_a_shifted_pin():
    place = dict(name='50嵐 水湳店',address='406台灣臺中市西屯區大福里中清路二段225號',lat=24.1567,lng=120.665)
    assert module.same_shop('50嵐',(24.155,120.665),place,'40754臺中市西屯區中清路二段225號')
    assert not module.same_shop('50嵐',(24.155,120.665),place,'40754臺中市西屯區中清路二段227號')
    assert not module.same_shop('50嵐',(24.155,120.665),place)


def test_new_shops_need_a_baseline_and_are_not_duplicated(job):
    add(job,'已存小吃')
    def node(n,name):
        return {'type':'node','id':n,'lat':24.155,'lon':120.665,'tags':{'name':name,'amenity':'restaurant'}}
    old = [node(1,'原有店家')]
    job.overpass = AsyncMock(return_value=old)
    counts = dict(found=0)
    asyncio.run(job.find_new(counts))
    assert counts['found'] == 0
    job.overpass.return_value = old+[node(2,'新開餐館'),node(3,'已存小吃')]
    for _ in range(2):
        asyncio.run(job.find_new(counts))
    assert counts['found'] == 1
    with job.store.db() as db:
        assert [r[0] for r in db.execute('SELECT name FROM local_shops ORDER BY id')] == ['已存小吃','新開餐館']


def test_stops_on_api_errors_and_monthly_limit(job):
    for n in range(6):
        add(job,f'店家{n}')
    job.places.request = AsyncMock(side_effect=PlacesError('403'))
    with pytest.raises(PlacesError):
        asyncio.run(job.check_status(dict(found=0)))
    assert job.places.request.await_count == 3
    job.settings.weekly_monthly_limit = 0
    with pytest.raises(ValueError):
        asyncio.run(job.check_status(dict(found=0)))
    assert job.places.request.await_count == 3


def test_each_round_asks_google_about_only_part_of_the_list(job,monkeypatch):
    """每輪只查一部分。一口氣查完整份名單，名單越長帳單越大，而且每週都重查一次。"""
    monkeypatch.setattr(module,'FIRST_RUN',4)
    monkeypatch.setattr(module,'EVERY_WEEK',2)
    ids = [add(job,f'店家{n}') for n in range(7)]
    job.places.request = AsyncMock(return_value={'places':[]})
    asyncio.run(job.check_status(dict(found=0)))
    assert job.places.request.await_count == 4
    assert job.summary()['budget'] == 4          # 第一輪沒跑完整輪，還是第一輪的額度

    with job.store.db() as db:
        db.execute('UPDATE weekly_state SET first_done=1 WHERE id=1')
    job.places.request.reset_mock()
    asyncio.run(job.check_status(dict(found=0)))
    assert job.places.request.await_count == 2
    assert job.summary()['budget'] == 2

    # 沒輪到的不是漏掉：剩下的家數和還要幾輪都要講得出來，不然會以為它們被跳過了。
    assert len(ids) == 7 and job.summary()['waiting'] == 1   # 兩輪共查了 6 家
    assert job.summary()['rounds'] == 1


def test_the_longest_unchecked_shops_come_first(job,monkeypatch):
    """輪著查才不會有店永遠排在後面。順序錯了，名單尾端的店就再也不會被核對。"""
    monkeypatch.setattr(module,'FIRST_RUN',2)
    monkeypatch.setattr(module,'EVERY_WEEK',2)
    ids = [add(job,f'店家{n}') for n in range(4)]
    asked = []
    async def request(method,path,fields,body=None,kind=None):
        asked.append(body['textQuery'] if body else path)
        return {'places':[]}
    job.places.request = request
    asyncio.run(job.check_status(dict(found=0)))
    with job.store.db() as db:
        db.execute('UPDATE weekly_state SET first_done=1 WHERE id=1')
        # 第一輪查過的記成昨天，才看得出第二輪挑的是沒查過的那兩家。
        db.execute("UPDATE shop_status SET checked='2000-01-01'")
    asyncio.run(job.check_status(dict(found=0)))
    assert asked == ['店家0','店家1','店家2','店家3']


def test_a_run_that_broke_off_does_not_count_as_the_first_round(job,monkeypatch):
    """中斷的那一輪沒把名單盤完，下一輪還是該用第一輪的額度。"""
    monkeypatch.setattr(module,'FIRST_RUN',9)
    monkeypatch.setattr(module,'EVERY_WEEK',3)
    for n in range(4):
        add(job,f'店家{n}')
    job.menus.run = AsyncMock(return_value={'missing':0,'failed':0})
    job.overpass = AsyncMock(return_value=[])
    job.places.request = AsyncMock(side_effect=PlacesError('403'))
    asyncio.run(job.run())
    assert job.summary()['budget'] == 9
    job.places.request = AsyncMock(return_value={'places':[]})
    asyncio.run(job.run())
    assert job.summary()['budget'] == 3


def test_schedule_runs_weekly_and_retries_failures(job,monkeypatch):
    assert job.due()
    start = module.now()
    with job.store.crawl_run(module.KIND,'') as counts:
        counts['status'] = '部分失敗'
    for hours,expected in ((5,False),(7,True)):
        monkeypatch.setattr(module,'now',lambda:start+timedelta(hours=hours))
        assert job.due() is expected
    with job.store.crawl_run(module.KIND,''):
        pass
    for days,expected in ((6,False),(8,True)):
        monkeypatch.setattr(module,'now',lambda:start+timedelta(days=days))
        assert job.due() is expected


def test_history_page_and_demo_mode(tmp_path):
    settings = Settings(_env_file=None,database_path=str(tmp_path/'d.sqlite3'),google_places_api_key='',google_maps_browser_key='')
    with TestClient(create_app(settings)) as client:
        assert '每週更新' in client.get('/history?tab=settings').text
        assert '沒有符合的紀錄' in client.get('/history?kind=沒有這種').text
        assert client.post('/api/weekly-update').status_code == 409
