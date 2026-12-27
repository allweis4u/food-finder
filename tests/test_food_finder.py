import asyncio
import json
import math
from unittest.mock import AsyncMock
import httpx
import pytest
from fastapi.testclient import TestClient
from shapely.geometry import Point
from app.config import Settings
from app.geo import Region, distance
from app.main import create_app
from app.places import Places, PlacesError
from app.scanner import Scanner
from app.store import Store

POLYGON = [[24.15,120.66],[24.15,120.666],[24.156,120.666],[24.156,120.66]]


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, database_path=str(tmp_path/'test.sqlite3'), google_places_api_key='', google_maps_browser_key='')


def test_geo_validation_and_distance():
    assert 110 < distance((24,120),(24.001,120)) < 112
    region = Region(POLYGON)
    assert region.contains(*POLYGON[0])
    assert not region.contains(25,121)
    with pytest.raises(ValueError):
        Region([[24,120],[24.01,120.01],[24,120.01],[24.01,120]])


def test_manual_menu_crawl_uses_saved_source_and_keeps_edits(settings,monkeypatch):
    import io
    from PIL import Image
    from app import menu_crawler
    image = io.BytesIO()
    Image.new('RGB',(400,500),'white').save(image,'PNG')
    url = 'https://example.org/visit'
    page = b'<title>Lunch</title><img class="dish" src="/dish"><img class="menu" src="/menu">'
    async def get(client,target,limit):
        assert target in (url,'https://example.org/menu')
        return (page if target==url else image.getvalue()),target
    fetch = AsyncMock(side_effect=get)
    monkeypatch.setattr(menu_crawler,'public_get',fetch)
    with TestClient(create_app(settings)) as client:
        sid = client.post('/api/catalog',json={'name':'Lunch'}).json()['id']
        path = f'/api/catalog/{sid}'
        assert client.put(path+'/menu-source',json={'url':url,'label':'現場菜單','selector':'img.menu',
                                                  'title_key':'Lunch'}).is_success
        assert client.get('/?max_price=').is_success
        fetch.assert_not_awaited()
        assert client.post(path+'/crawl-menu').json()['saved']==1
        from bs4 import BeautifulSoup
        entry = BeautifulSoup(client.get('/?max_price=').text,'html.parser').select_one('#entries')
        assert json.loads(entry.string)[0]['menu_credit']=='現場菜單'
        assert client.patch(path,json={'menu_photos':[]}).is_success
        assert client.post(path+'/crawl-menu').json()['saved']==1
        second = client.get(path+'/source').json()
        assert len(second['versions'])==3 and second['overrides']==['menu_images']
        assert 'class="text-button view-menu"' not in client.get('/?max_price=').text
        page = b'<title>Wrong branch</title>'
        assert client.post(path+'/crawl-menu').json()['failed']==1
        assert client.get(path+'/source').json()==second
        assert client.get('/api/state').json()['usage']=={}


def test_explicit_blog_lookup_checks_branch_and_attributes_prices_and_images(settings,monkeypatch):
    from io import BytesIO
    from bs4 import BeautifulSoup
    from PIL import Image
    from app import menu_crawler
    article = 'https://taiwan17go.com/test/'
    media = BytesIO()
    Image.new('RGB',(240,320)).save(media,'JPEG')
    body = '<p>地址：台中市西區五權七街139號</p><p>肉絲炒飯 80元</p><p>蝦仁炒飯 NT$95</p>'
    body += '<figure><img src="/menu.jpg"><figcaption>到店菜單</figcaption></figure><img alt="店家外觀" src="/front.jpg">'
    post = dict(link=article,date='2023-10-13T00:00:00',title={'rendered':'小食堂食記'},content={'rendered':body})
    assert menu_crawler.blog_evidence(post,'小食堂','台中市西區五權七街13號') is None
    async def get(client,url,limit):
        if '/wp-json/' in url:
            return json.dumps([post]).encode(),url
        assert url in ('https://taiwan17go.com/menu.jpg','https://taiwan17go.com/front.jpg')
        return media.getvalue(),url
    fetch = AsyncMock(side_effect=get)
    monkeypatch.setattr(menu_crawler,'public_get',fetch)
    with TestClient(create_app(settings)) as client:
        sid = client.post('/api/catalog',json={'name':'小食堂','address':'403029臺中市西區五權七街139號一樓'}).json()['id']
        path = f'/api/catalog/{sid}'
        client.get('/')
        fetch.assert_not_awaited()
        assert client.post(path+'/crawl-menu').json()['saved']==1
        assert client.get(path+'/photo').headers['content-type']=='image/jpeg'
        doc = BeautifulSoup(client.get('/').text,'html.parser')
        shop = json.loads(doc.select_one('#entries').string)[0]
        assert shop['price_label']=='2023 年到店參考價' and shop['price_display']=='NT$80–95'
        assert shop['menu_url']==article and shop['visit_source_url']==article
        assert client.get('/api/catalog/menu-images/'+shop['menu_images']).is_success
        assert client.get('/api/state').json()['usage']=={}


def test_nearby_discovers_independent_menu_for_new_branch(settings,monkeypatch):
    from app import menu_crawler
    settings.google_places_api_key='unused'
    app = create_app(settings)
    url = 'https://example.org/branch'
    restaurant = {'@type':'Restaurant','name':'Lunch','address':{'streetAddress':'中山路100號'},
                  'hasMenu':{'hasMenuItem':{'name':'午餐飯','offers':{'priceCurrency':'TWD','price':110}}}}
    html = '<script type="application/ld+json">'+json.dumps(restaurant)+'</script>'
    monkeypatch.setattr(menu_crawler,'public_get',AsyncMock(return_value=(html.encode(),url)))
    candidates = [{'name':'Lunch','address':'台中市中山路100號','website':url},
                  {'name':'Lunch','address':'台中市中山路200號','website':url}]
    app.state.places.nearby = AsyncMock(return_value=candidates)
    with TestClient(app) as client:
        result = client.post('/api/nearby',json={'lat':24.15,'lng':120.66,'radius':500}).json()
        assert result['menus']['saved']==1 and result['menus']['missing']==1
        assert client.get('/api/catalog/1/source').json()['data']['menu']=='午餐飯 NT$110'
        assert client.post('/api/nearby',json={'lat':24.15,'lng':120.66,'radius':500}).is_success
        assert len(client.get('/api/catalog/1/source').json()['versions'])==2
        assert client.get('/').text.count('<article class="catalog-shop">')==1


def test_grid_covers_region():
    region=Region(POLYGON)
    cells=region.grid()
    x0,y0,x1,y1=region.polygon.bounds
    for i in range(31):
        for j in range(31):
            x,y=x0+(x1-x0)*i/30,y0+(y1-y0)*j/30
            if region.polygon.covers(Point(x,y)):
                assert any(math.dist((x,y),region.xy(c['lat'],c['lng'])) <= c['radius'] for c in cells)


def test_subdivision_covers_parent_in_region():
    region=Region(POLYGON)
    cell=dict(lat=24.153,lng=120.663,radius=200)
    children=region.subdivide(cell)
    x,y=region.xy(cell['lat'],cell['lng'])
    for i in range(0,360,3):
        for frac in [0,.3,.7,1]:
            px,py=x+200*frac*math.cos(math.radians(i)),y+200*frac*math.sin(math.radians(i))
            assert any(math.dist((px,py),region.xy(c['lat'],c['lng'])) <= c['radius']+1e-7 for c in children)
    assert region.subdivide(dict(lat=24.153,lng=120.663,radius=60))==[]


def test_resume_budget_dedup_and_crop(settings):
    async def scenario():
        store=Store(settings.database_path)
        places=Places(settings,store)
        scanner=Scanner(store,places,settings)
        cell=dict(lat=24.153,lng=120.663,radius=100)
        aid=store.create('午餐',POLYGON,[cell,dict(cell,lat=24.154)],'demo')
        places.nearby=AsyncMock(return_value=[dict(id='in',lat=24.153,lng=120.663),dict(id='out',lat=25,lng=121)])
        scanner.start(store.get(aid,'demo'),limit=1)
        await scanner.tasks[aid]
        a=store.get(aid,'demo')
        assert a['completed']==1 and len(a['queue'])==1
        assert store.ids(aid)==['in']
        scanner.start(a,limit=1)
        await scanner.tasks[aid]
        assert store.get(aid,'demo')['queue']==[]
        assert store.ids(aid)==['in']
        assert places.nearby.await_count==2
        await places.client.aclose()
    asyncio.run(scenario())


def test_failure_keeps_pending_and_recovers(settings):
    async def scenario():
        store=Store(settings.database_path);places=Places(settings,store);scanner=Scanner(store,places,settings)
        cells=[dict(lat=24.153,lng=120.663,radius=100)]
        aid=store.create('午餐',POLYGON,cells,'demo')
        places.nearby=AsyncMock(side_effect=PlacesError('配額不足'))
        scanner.start(store.get(aid,'demo'),limit=1);await scanner.tasks[aid]
        assert store.get(aid,'demo')['queue']==cells
        assert scanner.status[aid]['error']=='配額不足'
        places.nearby=AsyncMock(return_value=[])
        scanner.start(store.get(aid,'demo'),limit=1);await scanner.tasks[aid]
        assert not store.get(aid,'demo')['queue']
        assert not scanner.status[aid]['error']
        await places.client.aclose()
    asyncio.run(scenario())


def test_saturation_and_hard_cap(settings):
    async def scenario():
        store=Store(settings.database_path);places=Places(settings,store)
        settings.max_requests_per_scan=1
        scanner=Scanner(store,places,settings)
        aid=store.create('午餐',POLYGON,[dict(lat=24.153,lng=120.663,radius=100)],'demo')
        places.nearby=AsyncMock(return_value=[dict(id=str(i),lat=24.153,lng=120.663) for i in range(20)])
        scanner.start(store.get(aid,'demo'),limit=200);await scanner.tasks[aid]
        assert places.nearby.await_count==1
        assert len(store.get(aid,'demo')['queue'])==4
        aid2=store.create('密集',POLYGON,[dict(lat=24.153,lng=120.663,radius=60)],'demo')
        scanner.start(store.get(aid2,'demo'),limit=1);await scanner.tasks[aid2]
        assert store.get(aid2,'demo')['saturated']==1
        assert not store.get(aid2,'demo')['queue']
        await places.client.aclose()
    asyncio.run(scenario())


def test_api_lifecycle_and_validation(settings):
    app=create_app(settings)
    with TestClient(app) as client:
        assert client.get('/').status_code==200
        assert '巷口' in client.get('/').text
        data=client.get('/api/state').json()
        assert data['demo'] and len(data['areas'])==1
        aid=data['areas'][0]['id']
        assert client.get(f'/api/areas/{aid}/places').json()['places']
        assert client.post('/api/areas',json={'name':'無效','polygon':[[0,0],[0,0],[0,0]]}).status_code==422
        assert client.post('/api/nearby',json={'lat':24,'lng':120,'radius':2001}).status_code==422
        assert client.post('/api/areas',json={'name':'x','polygon':POLYGON},headers={'Origin':'https://evil.example'}).status_code==403
        assert client.post('/api/areas',json={'name':'x','polygon':POLYGON},headers={'Origin':'http://testserver'}).status_code==201
        assert client.get('/api/state',headers={'Host':'evil.example'}).status_code==400
        assert client.post('/api/nearby',json={'lat':24.1518,'lng':120.6638,'radius':500}).status_code==200
        query = {'lat':24.1518,'lng':120.6638,'radius':2000,'max_results':1}
        assert client.post('/api/nearby',json=query).json()['total']==1
        assert client.post('/api/nearby',json={**query,'max_results':0}).status_code==422
        assert not client.get('/api/state').json()['usage']
        assert client.get('/terms').status_code==200
        assert client.get('/health').json()['ok']
        assert client.get('/static/app.js').status_code==200
        assert client.post(f'/api/areas/{aid}/reset').status_code==200
        assert not client.get(f'/api/areas/{aid}/places').json()['total']
        assert client.delete(f'/api/areas/{aid}').status_code==200
        assert client.get(f'/api/areas/{aid}/places').status_code==404


def test_local_catalog_search_paging_and_restart(settings):
    import base64
    # One-pixel JPEG fixture for the photo round trip.
    jpeg = base64.b64decode(
        '/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAMCAgMCAgMDAwMEAwMEBQgFBQQEBQoHBwYIDAoMDAsKCwsNDhIQ'
        'DQ4RDgsLEBYQERMUFRUVDA8XGBYUGBIUFRT/2wBDAQMEBAUEBQkFBQkUDQsNFBQUFBQUFBQUFBQUFBQUFBQU'
        'FBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBT/wAARCAABAAEDASIAAhEBAxEB/8QAHwAAAQUBAQEB'
        'AQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKB'
        'kaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1'
        'dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl'
        '5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcF'
        'BAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5'
        'OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0'
        'tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD8qqKKKAP/'
        '2Q=='
    )
    with TestClient(create_app(settings)) as client:
        for number in range(21):
            response = client.post('/api/catalog',json={'name':f'餐廳 {number}','menu':'手工水餃',
                'price':'NT$90','rating':4.5,'rating_source':'我的評分'})
            assert response.status_code == 201
        shop_id = response.json()['id']
        shop = {'name':'照片測試', 'menu':'手工水餃', 'photo':base64.b64encode(jpeg).decode()}
        assert client.patch(f'/api/catalog/{shop_id}', json=shop).is_success
        assert client.post('/api/catalog',json={'name':' ','rating':10}).status_code == 422
    with TestClient(create_app(settings)) as client:
        assert client.get('/?max_price=').text.count('<article class="catalog-shop">') == 20
        html = client.get('/', params={'max_price':'','q':'水餃','page':2,'size':5}).text
        assert '第 2 / 5 頁' in html and html.count('<article class="catalog-shop">') == 5
        assert 'NT$90' in html and '我的評分' in html and '手工水餃' in html
        photo_url = f'/api/catalog/{shop_id}/photo'
        from bs4 import BeautifulSoup
        pager = BeautifulSoup(html,'html.parser').select_one('nav.pagination')
        assert pager.select_one('[aria-current=page]').text == '2'
        assert [link.text for link in pager.select('a')] == ['上一頁','1','3','4','5','下一頁']
        last_page = BeautifulSoup(client.get(pager.find('a',string='5')['href']).text,'html.parser')
        assert last_page.select_one('.pagination [aria-current=page]').text == '5'
        assert last_page.select_one('.pagination [aria-disabled=true]').text == '下一頁'
        assert last_page.select_one('[name=q]')['value'] == '水餃'
        page = BeautifulSoup(client.get('/',params={'max_price':'','q':'照片測試'}).text,'html.parser')
        trigger = page.select_one('.shop-visual button[aria-haspopup="dialog"]')
        assert trigger.img['src'] == photo_url and '照片測試' in trigger['aria-label']
        assert page.select_one('#menuGallery #imageZoom img')
        assert client.patch(f'/api/catalog/{shop_id}',json={'name':'更新名稱'}).is_success
        assert client.get(photo_url).content == jpeg
        assert client.patch(f'/api/catalog/{shop_id}/source',
                            json={'price':'來源新價','name':'來源新店名','photo':shop['photo']}).is_success
        source = client.get(f'/api/catalog/{shop_id}/source').json()
        assert source['data']['name'] == '來源新店名'
        assert 'name' in source['overrides']
        current = client.get('/', params={'max_price':'','q':'更新名稱'}).text
        assert '來源新價' in current and '更新名稱' in current
        assert client.put(f'/api/catalog/{shop_id}',json={'name':'移除照片','photo':''}).is_success
        assert client.get(photo_url).status_code == 404
        assert client.get(f'/api/catalog/{shop_id}/source/photo').content == jpeg
        path = f'/api/catalog/{shop_id}'
        assert 'class="text-button view-menu"' not in client.get('/?max_price=').text
        assert client.patch(path+'/source',json={'menu_photos':[shop['photo']]}).is_success
        source = client.get(path+'/source').json()
        digest = source['data']['menu_images']
        assert client.get('/api/catalog/menu-images/'+digest).content == jpeg
        assert 'class="text-button view-menu"' in client.get('/',params={'max_price':'','q':'移除照片'}).text
        assert client.patch(path,json={'menu_photos':[]}).is_success
        assert 'class="text-button view-menu"' not in client.get('/',params={'max_price':'','q':'移除照片'}).text
        assert client.patch(path+'/source',json={'menu_photos':['invalid']}).status_code == 422
        assert client.patch(path,json={'follow_source':['menu_images'],
                                      'expected_version':source['versions'][0]['version']}).is_success
        assert 'class="text-button view-menu"' in client.get('/',params={'max_price':'','q':'移除照片'}).text
        assert client.get('/api/state').json()['usage'] == {}


def test_append_source_history_and_release_one_override(settings):
    with TestClient(create_app(settings)) as client:
        shop_id = client.post('/api/catalog',json={'name':'午餐','price':'100','menu':'飯'}).json()['id']
        path = f'/api/catalog/{shop_id}'
        assert client.patch(path,json={'price':'110'}).is_success
        assert client.patch(path+'/source',json={'price':'120','menu':'麵'}).is_success
        assert client.patch(path+'/source',json={'price':'120'}).is_success
    with TestClient(create_app(settings)) as client:
        latest = client.get(path+'/source').json()
        assert [v['version'] for v in latest['versions']] == [3,2,1]
        assert latest['pending'] == ['price']
        assert client.get(path+'/source?version=1').json()['data']['price'] == '100'
        assert client.get(path+'/source?version=2').json()['data']['menu'] == '麵'
        assert client.get(path+'/source?version=99').status_code == 404
        assert '110' in client.get('/',params={'max_price':'','q':'麵'}).text
        assert client.patch(path,json={'expected_version':2,'follow_source':['price']}).status_code == 409
        assert client.patch(path,json={'expected_version':3,'follow_source':['price']}).is_success
        assert client.get(path+'/source').json()['overrides'] == []
        assert client.get(path+'/source').json()['pending'] == []
        assert client.patch(path+'/source',json={'price':'130'}).is_success
        assert '130' in client.get('/?max_price=').text
        assert client.get('/api/state').json()['usage'] == {}


def test_saved_places_survive_restart_without_google_requests(settings):
    settings.google_places_api_key = 'unused'
    first = create_app(settings)
    with TestClient(first) as client:
        aid = client.post('/api/areas', json={'name':'午餐','polygon':POLYGON}).json()['id']
        first.state.store.checkpoint(aid, [], [], 1, 0, ['one','two'])
        path = f'/api/areas/{aid}/places'
        assert client.put(path+'/one/label', json={'label':' 我的午餐 '}).json()['label'] == '我的午餐'
        assert client.put(path+'/unknown/label', json={'label':'x'}).status_code == 404
    with TestClient(create_app(settings)) as client:
        listing = client.get(path).json()
        assert listing['total'] == 2 and listing['missing_ids'] == ['one','two']
        assert listing['labels'] == {'one':'我的午餐'}
        assert client.get('/api/state').json()['usage'] == {}


def test_budget_filter_and_history(settings):
    with TestClient(create_app(settings)) as client:
        client.post('/api/catalog',json={'name':'到店午餐','menu':'炒飯 NT$85\n牛肉麵 NT$140'})
        client.post('/api/catalog',json={'name':'外送午餐','delivery_price':'NT$80'})
        client.post('/api/catalog',json={'name':'套餐午餐','price':'120～150元（2025/08）'})
        def count(low,high):
            return client.get('/',params={'min_price':low,'max_price':high}).text.count('<article class="catalog-shop">')
        assert count('',100)==2 and count(100,119)==0 and count(140,140)==2
        assert count(0,'')==3 and count('','')==3
        assert '最低價須小於' in client.get('/?min_price=120&max_price=10').text
        assert client.post('/api/catalog/1/crawl-menu').json()['missing']==1
    with TestClient(create_app(settings)) as client:
        page=client.get('/history').text
        assert '店家菜單' in page and '到店午餐' in page and '未確認菜單 1 家' in page and 'Places 0 次' in page
        assert client.get('/api/state').json()['usage']=={}


def test_catalog_price_sort_and_filtered_map(settings):
    from bs4 import BeautifulSoup
    with TestClient(create_app(settings)) as client:
        for i in range(7):
            data = {'name':f'分店{i}','address':f'中山路{i}號','menu':f'飯 NT${80+i}',
                    'location':{'latitude':24+i/1000,'longitude':120,'source_url':'https://example.org/store'}}
            assert client.post('/api/catalog',json=data).is_success
        assert client.post('/api/catalog',json={'name':'尚無定位','delivery_menu':'加點白飯 NT$5'}).is_success
        def doc(url):
            response=client.get(url)
            assert response.is_success
            return BeautifulSoup(response.text,'html.parser')
        def names(url):
            return [h.get_text() for h in doc(url).select('.catalog-shop h2')]
        assert names('/?size=5')==[f'分店{i}' for i in range(5)]
        assert names('/?sort=price_desc&max_price=')[-2:]==['分店0','尚無定位']
        assert not doc('/').select_one('#catalogMapData')
        map_doc = doc('/?view=map&size=5&max_price=86&sort=price_desc')
        pins = json.loads(map_doc.select_one('#catalogMapData').string)['shops']
        assert len(pins)==7 and pins[-1]['page']==2 and pins[0]['name']=='分店6'
        assert client.put('/api/office',json={'address':'公司','lat':24.006,'lng':120}).is_success
        assert names('/?sort=distance&size=5')==[f'分店{i}' for i in (6,5,4,3,2)]
        assert names('/?sort=distance&size=5&page=2&max_price=')==['分店1','分店0','尚無定位']
        nearby = doc('/?view=map')
        nearest = json.loads(nearby.select_one('#catalogMapData').string)['shops'][:2]
        assert [p['distance_label'] for p in nearest]==['距中心點直線約 0 公尺','距中心點直線約 111 公尺']
        listing = doc('/?size=5&max_price=')
        assert listing.select_one('[name=sort] option[selected]')['value']=='distance'
        assert names('/?size=5')==names('/?sort=distance&size=5')
        by_price = doc('/?sort=price_asc')
        price_table = doc(by_price.find('a',string='距離表')['href'])
        assert price_table.select_one('tbody a').text=='分店0'
        assert listing.select('.distance-indicator')[1]['aria-label']==nearest[1]['distance_label']
        assert [s['data-band'] for s in listing.select('.distance-indicator')]==['near','near','near','mid','mid']
        assert not listing.select_one('.distance-indicator').get_text(strip=True)
        table = doc(listing.find('a',string='距離表')['href'])
        assert [row.a.text for row in table.select('tbody tr')]==names('/?sort=distance&size=5')
        assert table.select('tbody .distance-indicator')[1]['aria-label']==nearest[1]['distance_label']
        last_page = doc(table.find('a',string='下一頁')['href'])
        assert last_page.select('tbody .distance-indicator')[-1]['data-band']=='unknown'
        link = last_page.select_one('tbody a')['href']
        url, anchor = link.split('#')
        assert doc(url).find(id=anchor).h2.text=='分店1'
        assert client.put('/api/office',json={'address':'公司','lat':24.02,'lng':120}).is_success
        far = doc('/?view=table&sort=distance').select_one('tbody .distance-indicator')
        assert far['aria-label']=='距中心點直線約 1.6 公里' and far['data-band']=='further'
        assert client.patch('/api/catalog/1',json={'address':'已搬遷'}).is_success
        pins=json.loads(doc('/?view=map').select_one('#catalogMapData').string)['shops']
        assert len(pins)==6 and all(p['id']!=1 for p in pins)
        assert client.get('/api/state').json()['usage']=={}


def test_default_budget_can_be_cleared_and_includes_exact_upper_bound(settings):
    from bs4 import BeautifulSoup
    with TestClient(create_app(settings)) as client:
        for price in (150,300,301):
            client.post('/api/catalog',json={'name':f'炒飯{price}','menu':f'蛋炒飯 NT${price}'})
        client.post('/api/catalog',json={'name':'未定價','menu':'炒飯',
                    'location':{'latitude':24,'longitude':120,'source_url':'https://example.org/store'}})
        def listing(params):
            return BeautifulSoup(client.get('/',params=params).text,'html.parser')
        default = listing({})
        assert default.select_one('[name=max_price]')['value']=='300'
        assert [s.text for s in default.select('.catalog-shop h2')]==['炒飯150','炒飯300','未定價']
        assert len(default.select('.budget-slider input[type=range]'))==2
        assert len(listing({'max_price':''}).select('.catalog-shop'))==4
        reduced = listing({'max_price':'150'})
        assert [s.text for s in reduced.select('.catalog-shop h2')]==['炒飯150','未定價']
        assert '價格待確認 1 家' in reduced.select_one('.catalog-count').text
        unknown = reduced.select('.catalog-shop')[-1]
        assert unknown.select_one('.sort-price').text=='單人餐費待確認' and not unknown.select_one('.budget-match')
        pins=json.loads(listing({'min_price':'301','view':'map'}).select_one('#catalogMapData').string)['shops']
        assert [(pin['name'],pin['sort_price']) for pin in pins]==[('未定價',None)]


def test_catalog_shows_estimate_range_as_fallback(settings):
    from bs4 import BeautifulSoup
    with TestClient(create_app(settings)) as client:
        estimate = '單人餐費（2025 年估算） NT$100–150'
        new = client.post('/api/catalog',json={'name':'秤重店','price':estimate})
        assert new.is_success

        def card(query):
            return BeautifulSoup(client.get('/?'+query).text,'html.parser').select_one('.sort-price')

        assert card('min_price=140&max_price=200').get_text(' ',strip=True) == '2025 年到店估算 NT$100–150'
        assert card('min_price=151&max_price=200') is None
        assert client.patch(f"/api/catalog/{new.json()['id']}",json={'menu':'便當 NT$180'}).is_success
        assert card('max_price=150') is None
        assert card('max_price=180').get_text(' ',strip=True) == '到店價 NT$180 起 · 便當'


def test_closed_and_unpriced_filters_apply_to_every_catalog_view(settings):
    from bs4 import BeautifulSoup
    with TestClient(create_app(settings)) as client:
        location = {'latitude':24,'longitude':120,'source_url':'https://example.org/store'}
        for name,menu in [('便當店','便當 NT$100'),('缺價店',''),('歇業店','便當 NT$80')]:
            response = client.post('/api/catalog',json={'name':name,'menu':menu,'location':location})
            assert response.is_success
        source = f"/api/catalog/{response.json()['id']}/source"
        assert client.patch(source,json={'business_status':'closed'}).is_success
        assert len(client.get(source).json()['versions']) == 2
        for maximum in ('','150'):
            for query,expected in [('',{'便當店','缺價店'}),('&show_unpriced=0',{'便當店'}),
                                   ('&show_unpriced=0&show_unpriced=1',{'便當店','缺價店'})]:
                for view in ('list','table','map'):
                    doc = BeautifulSoup(client.get(f'/?view={view}&max_price={maximum}'+query).text,'html.parser')
                    assert doc.select_one('.unpriced-option input').has_attr('checked') == ('缺價店' in expected)
                    if view == 'map':
                        names = {s['name'] for s in json.loads(doc.select_one('#catalogMapData').string)['shops']}
                    else:
                        names = {s.text for s in doc.select('.catalog-shop h2, .distance-table tbody a')}
                    assert names == expected
                    assert f'共 {len(expected)} 家' in doc.select_one('.catalog-count').text


def test_catalog_reads_current_polygons_without_changing_saved_shops(settings):
    from bs4 import BeautifulSoup
    with TestClient(create_app(settings)) as client:
        for i,coords in enumerate([POLYGON[0], [24.154,120.664], [24.17,120.67], None]):
            data = {'name':f'午餐{i}','address':str(i),'menu':'炒飯 NT$150'}
            if coords:
                data['location'] = {'latitude':coords[0],'longitude':coords[1],'source_url':'https://example.org/map'}
            assert client.post('/api/catalog',json=data).is_success
        area = {'name':'公司','polygon':POLYGON}
        aid = client.post('/api/areas',json=area).json()['id']
        def visible(query):
            doc = BeautifulSoup(client.get('/?'+query).text,'html.parser')
            if 'view=map' in query:
                return [p['name'] for p in json.loads(doc.select_one('#catalogMapData').string)['shops']]
            return [el.text for el in doc.select('.catalog-shop h2, .distance-table tbody a')]
        assert visible('')==['午餐0','午餐1']
        small = [[24.15,120.66],[24.15,120.662],[24.152,120.662],[24.152,120.66]]
        assert client.put(f'/api/areas/{aid}',json=dict(area,polygon=small)).is_success
        for query in ('', 'view=table', 'view=map', f'area_id={aid}'):
            assert visible(query)==['午餐0']
        other = [[24.169,120.669],[24.169,120.671],[24.171,120.67]]
        assert client.post('/api/areas',json={'name':'第二區','polygon':other}).is_success
        assert visible('')==['午餐2']
        assert visible('area_id=0')==['午餐0','午餐2']
        assert visible(f'area_id={aid}')==['午餐0']
        assert client.put(f'/api/areas/{aid}',json=area).is_success
        assert visible('')==['午餐0','午餐1']
        assert visible(f'area_id={aid}')==['午餐0','午餐1']
        with client.app.state.store.db() as db:
            assert db.execute('SELECT count(*) FROM local_shops').fetchone()[0]==4
        assert client.get('/api/state').json()['usage']=={}


def test_price_source_precedes_budget_and_agrees_with_map(settings):
    from bs4 import BeautifulSoup
    with TestClient(create_app(settings)) as client:
        client.post('/api/catalog',json={'name':'兩種價格','menu':'咖哩飯 NT$220',
                    'delivery_menu':'肉絲炒飯 NT$110'})
        client.post('/api/catalog',json={'name':'只有外送主餐','menu':'紅茶 NT$35',
                    'delivery_menu':'奶酪 NT$50\n便當 NT$140',
                    'location':{'latitude':24,'longitude':120,'source_url':'https://example.org/store'}})
        def read(params):
            return BeautifulSoup(client.get('/',params=params).text,'html.parser')
        budget={'max_price':150}
        rows=read(budget).select('article')
        assert len(rows)==1 and rows[0].h2.text=='只有外送主餐'
        assert '外送參考價' in rows[0].select_one('.sort-price .delivery-price').text
        assert '可能高於到店價' in rows[0].select_one('.sort-price .price-note').text
        assert '外送品項' in rows[0].select_one('.budget-match').text
        store_price = read({'q':'兩種價格'}).select_one('.sort-price')
        assert '到店價' in store_price.text and not store_price.select_one('.delivery-price')
        assert '便當 NT$140' in rows[0].select_one('.budget-match').text
        store_only = read(budget|{'pricing':'store'}).select('article')
        assert [r.h2.text for r in store_only]==['只有外送主餐']
        assert store_only[0].select_one('.sort-price').text=='單人餐費待確認'
        assert [r.h2.text for r in read(budget|{'pricing':'delivery'}).select('article')]==['兩種價格','只有外送主餐']
        pin=json.loads(read(budget|{'view':'map'}).select_one('#catalogMapData').string)['shops'][0]
        assert pin['sort_price']==140 and pin['price_label']=='外送參考價' and pin['use_delivery']


def test_post_crawl_price_review_switch_stale_results_and_units(settings):
    from app.catalog import save_catalog
    with TestClient(create_app(settings)) as c:
        store=c.app.state.store
        shop=save_catalog(store,{'name':'外帶店','menu':'肉捲餅 NT$100\n三人烤鴨套餐 NT$900'},from_source=True)['id']
        url=f'/api/catalog/{shop}/source'
        assert c.post('/api/price-review/claim').json() is None
        assert c.put('/api/price-review/settings',json={'enabled':True}).is_success
        assert c.post('/api/price-review/heartbeat',json={'state':'ready'}).is_success
        with store.crawl_run('測試','外帶店'):
            save_catalog(store,{'delivery_menu':'個人便當 NT$150'},shop,from_source=True)
            assert c.post('/api/price-review/claim').json() is None
            assert '外帶店' in c.get('/?max_price=150').text
        job=c.post('/api/price-review/claim').json()
        assert len(job['evidence']['candidates'])==3
        assert c.post(f'/api/price-review/{shop}/result',json={'token':job['token'],'eligible':[99],'reason':'無資料'}).status_code==422
        assert c.post(f'/api/price-review/{shop}/result',json={'token':job['token'],'eligible':[1,2],'reason':'只有個人便當可確認為一人餐。'}).is_success
        assert '外帶店' not in c.get('/?max_price=120').text
        assert '外送參考價 <b>NT$150' in c.get('/').text
        assert '肉捲餅 NT$100' in c.get(url).text
        assert c.post('/api/price-review/queue-saved').is_success and c.post('/api/price-review/claim').json() is None
        save_catalog(store,{'menu':'咖哩飯 NT$130'},shop,from_source=True)
        job=c.post('/api/price-review/claim').json()
        assert c.put('/api/price-review/settings',json={'enabled':False}).is_success
        assert c.post(f'/api/price-review/{shop}/result',json={'token':job['token'],'eligible':[0],'reason':'單人'}).status_code==409
        assert store.usage()=={}


def test_meal_budget_office_and_lunch(settings):
    with TestClient(create_app(settings)) as client:
        client.post('/api/catalog',json={'name':'午間咖哩','price':'咖哩套餐 NT$250–420','menu':'季節奶酪 NT$55\n豬肉咖哩 NT$350','lunch_service':'yes'})
        client.post('/api/catalog',json={'name':'晚餐麵店','menu':'牛肉麵 NT$120','lunch_service':'no'})
        assert '午間咖哩' not in client.get('/?max_price=150').text
        assert '晚餐麵店' not in client.get('/?max_price=150').text
        assert '晚餐麵店' in client.get('/?lunch=all&max_price=150').text
        assert 'NT$250</b>' in client.get('/?lunch=known').text
        center=dict(address='公司',lat=24.1,lng=120.6)
        assert client.put('/api/office',json=center).is_success
        assert client.put('/api/office',json=center|{'lat':120}).status_code==422
        assert 'catalogMapData' in client.get('/?view=map&q=無符合').text
        assert client.app.state.store.office()['lat']==24.1
        assert client.app.state.store.usage()=={}


def test_google_contract_usage_and_no_disk_content(settings):
    async def scenario():
        settings.google_places_api_key='server-secret'
        store=Store(settings.database_path);places=Places(settings,store)
        async def mock(request):
            assert request.headers['X-Goog-Api-Key']=='server-secret'
            mask=request.headers['X-Goog-FieldMask']
            if request.method=='POST':
                body=json.loads(request.content)
                assert body['maxResultCount']==20 and body['rankPreference']=='DISTANCE'
                assert body['locationRestriction']['circle']['radius']==500
                assert {'places.rating','places.priceRange','places.priceLevel','places.websiteUri'} <= set(mask.split(','))
                assert 'places.reviews' not in mask.split(',')
                return httpx.Response(200,json={'places':[{'id':'abc','displayName':{'text':'秘密店名'},'location':{'latitude':24.153,'longitude':120.663},'rating':4.5}]})
            assert request.url.path=='/v1/places/abc'
            assert 'rating' in mask
            return httpx.Response(200,json={'id':'abc','displayName':{'text':'秘密店名'}})
        await places.client.aclose()
        places.client=httpx.AsyncClient(transport=httpx.MockTransport(mock))
        found=await places.nearby(24.153,120.663,500)
        assert found[0]['name']=='秘密店名'
        await places.detail('abc')
        assert store.usage()=={'nearby':1,'details':1}
        aid=store.create('測試',POLYGON,[],'google')
        store.checkpoint(aid,[],[],1,0,['abc'])
        with store.db() as db:
            dump='\n'.join(db.iterdump())
        assert '秘密店名' not in dump and 'server-secret' not in dump
        assert store.ids(aid)==['abc']
        assert places.cached(['abc'])
        places.cache['abc']=(0,found[0])
        assert not places.cached(['abc'])
        await places.client.aclose()
    asyncio.run(scenario())


def test_google_error_is_redacted(settings):
    async def scenario():
        settings.google_places_api_key='server-secret'
        store=Store(settings.database_path);places=Places(settings,store)
        await places.client.aclose()
        places.client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(403,json={'error':{'message':'server-secret'}})))
        with pytest.raises(PlacesError) as err:
            await places.nearby(24,120,500)
        assert 'server-secret' not in str(err.value)
        assert store.usage()=={'nearby':1}
        await places.client.aclose()
    asyncio.run(scenario())


def test_stop_checkpoint_and_exclusive_jobs(settings):
    async def scenario():
        store=Store(settings.database_path);places=Places(settings,store);scanner=Scanner(store,places,settings)
        cells=[dict(lat=24.153,lng=120.663,radius=100),dict(lat=24.154,lng=120.663,radius=100)]
        aid=store.create('暫停測試',POLYGON,cells,'demo')
        gate=asyncio.Event()
        async def waiting(**kwargs):
            await gate.wait()
            return []
        places.nearby=waiting
        scanner.start(store.get(aid,'demo'),limit=20)
        await asyncio.sleep(0)
        with pytest.raises(ValueError):
            scanner.start(store.get(aid,'demo'),limit=20)
        scanner.stop_flags.add(aid)
        gate.set()
        await scanner.tasks[aid]
        assert store.get(aid,'demo')['completed']==1
        assert len(store.get(aid,'demo')['queue'])==1
        await places.client.aclose()
    asyncio.run(scenario())


def test_refresh_only_missing_with_budget(settings):
    async def scenario():
        store=Store(settings.database_path);places=Places(settings,store);scanner=Scanner(store,places,settings)
        aid=store.create('更新測試',POLYGON,[],'demo')
        for place in places.demo_places[:3]:
            place.update(lat=24.153,lng=120.663)
        store.checkpoint(aid,[],[],0,0,['demo-0','demo-1','demo-2'])
        places.remember([places.demo_places[0]])
        scanner.start(store.get(aid,'demo'),kind='refresh',limit=1);await scanner.tasks[aid]
        assert len(places.cached(store.ids(aid)))==2
        scanner.start(store.get(aid,'demo'),kind='refresh',limit=1);await scanner.tasks[aid]
        assert len(places.cached(store.ids(aid)))==3
        scanner.start(store.get(aid,'demo'),kind='refresh',limit=1);await scanner.tasks[aid]
        assert scanner.status[aid]['calls']==0
        await places.client.aclose()
    asyncio.run(scenario())


def test_edit_boundary_refilters_without_api(settings):
    app = create_app(settings)
    with TestClient(app) as client:
        store = app.state.store
        places = app.state.places
        places.cache.clear()
        places.remember([dict(id='edge',lat=24.15,lng=120.66),
                         dict(id='within',lat=24.153,lng=120.663),
                         dict(id='elsewhere',lat=25,lng=121)])
        aid = store.create('original', POLYGON, [], 'demo')
        store.checkpoint(aid, [], [], 4, 0, ['expired','elsewhere'])
        vertices = [POLYGON[0],POLYGON[1],[24.157,120.666],POLYGON[3]]
        url = f'/api/areas/{aid}'
        assert client.put(url,json={'name':'edited','polygon':vertices}).status_code == 200
        result = client.get(url+'/places').json()
        assert {p['id'] for p in result['places']} == {'edge','within'}
        assert result['unknown'] == 1 and result['total'] == 2
        assert store.unknown_ids(aid) == ['expired']
        store.checkpoint(aid, [], [], 5, 0, [])
        assert client.put(url,json={'name':'renamed','polygon':vertices}).status_code == 200
        assert store.get(aid,'demo')['completed'] == 5
        assert store.usage() == {}


def test_guest_cannot_see_personal_areas(settings):
    app = create_app(settings)
    with TestClient(app) as client:
        office = {'address':'秘密地址','lat':24.0005,'lng':120.0005}
        assert client.put('/api/office',json=office).is_success
        aid = client.post('/api/areas',json={'name':'秘密範圍','polygon':POLYGON}).json()['id']
        ids = {name: client.post('/api/catalog',json={'name':name,'address':name}).json()['id'] for name in ('InsideShop','OutsideShop','UnknownShop')}
        with app.state.store.db() as db:
            for name,point in (('InsideShop',POLYGON[0]),('OutsideShop',(25,121))):
                db.execute('INSERT INTO shop_locations(shop_id,address,latitude,longitude,source_url) VALUES(?,?,?,?,?)',(ids[name],name,*point,'https://example.org'))
            db.executemany('INSERT INTO shop_photos VALUES(?,?)',[(i,b'x') for i in ids.values()])
        guest = {'X-Guest':'1'}
        for query in ('view=list','view=table&sort=distance','view=map',f'view=map&area_id={aid}','view=list&area_id=0&q=Inside'):
            page = client.get('/?max_price=&'+query,headers=guest).text
            assert 'InsideShop' not in page and 'UnknownShop' not in page and '秘密' not in page
        assert 'OutsideShop' in client.get('/?max_price=',headers=guest).text
        assert 'InsideShop' in client.get('/?max_price=').text
        assert [client.get(f'/api/catalog/{i}/photo',headers=guest).status_code for i in ids.values()]==[404,200,404]
        assert client.get(f"/api/catalog/{ids['InsideShop']}/photo").is_success
