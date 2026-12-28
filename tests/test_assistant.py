import json

import pytest
from fastapi.testclient import TestClient

import food_mcp
from app import tools
from app.assistant import amounts
from app.catalog import save_catalog
from app.config import Settings
from app.main import create_app


@pytest.fixture
def client(tmp_path):
    app=create_app(Settings(_env_file=None,database_path=str(tmp_path/'t.sqlite3'),google_places_api_key='fake',google_maps_browser_key=''))
    with TestClient(app) as c:
        store=app.state.store
        with store.db() as db:
            db.execute("INSERT INTO office(id,address,lat,lng) VALUES(1,'中心',24.15,120.66)")
        def shop(name,menu,north=0.001,**more):
            return save_catalog(store,dict(name=name,address=name+'路 1 號',menu=menu,location=dict(latitude=24.15+north,longitude=120.66,source_url='https://example.com'),**more))['id']
        c.ids=dict(noodle=shop('甲店','牛肉麵 NT$200\n滷肉飯 NT$40'),cheap=shop('乙店','陽春麵 NT$50',.02,rating=4.5,rating_source='我的評分'),
                   blank=shop('丙麵店',''),night=shop('丁店','炒麵 NT$60',lunch_service='no'),gone=shop('戊店','湯麵 NT$30',business_status='closed'),
                   table=shop('己店','八人合菜 NT$3000\n二人合菜麵 NT$90'))
        c.find=lambda **args:tools.call(store,'search_shops',args)
        yield c


def names(result):
    return [s['name'] for s in result['shops']]


def test_budget_applies_to_the_dish_asked_for(client):
    result=client.find(keywords=['麵'],max_price=100)
    # 甲店有 40 元的飯，但麵要 200 元；問麵的時候不能算符合。
    assert names(result)==['乙店']
    assert result['shops'][0]['price']==50 and result['unknown_price']==2
    assert result['not_open_at_lunch']==['丁店']


def test_filters_and_order(client):
    assert '戊店' not in names(client.find(limit=20))
    assert '乙店' not in names(client.find(max_distance_m=500,limit=20))
    assert names(client.find(min_rating=4))==['乙店']
    assert names(client.find(sort='rating'))[0]=='乙店'
    assert names(client.find(sort='price',max_price=1000))==['甲店','乙店']
    assert names(client.find(exclude=['麵','合菜'],max_price=100))==['甲店']


def test_only_the_chosen_area_unless_asked(client):
    with client.app.state.store.db() as db:
        box=[[24.149,120.659],[24.149,120.661],[24.155,120.661],[24.155,120.659]]
        db.execute("INSERT INTO areas(id,name,polygon,mode,queue) VALUES(1,'公司',?,'google','[]')",(json.dumps(box),))
        db.execute("INSERT INTO catalog_area(mode,area_id) VALUES('google',1)")
    near=client.find(keywords=['麵'],max_price=100)
    assert names(near)==[] and near['outside_area']==1
    assert names(client.find(keywords=['麵'],max_price=100,everywhere=True))==['乙店']
    overview=client.post('/api/tools/catalog_overview',json={}).json()
    assert (overview['shops'],overview['outside_area'])==(4,1)


def test_tool_errors_explain_themselves(client):
    for name,args in (('search_shops',{'limit':99}),('search_shops',{'city':'台北'}),('get_shop',{'shop_id':client.ids['gone']}),('drop_table',{})):
        response=client.post('/api/tools/'+name,json={'arguments':args})
        assert response.status_code==422 and isinstance(response.json()['detail'],str)


def start(client,question='150 以內的麵',previous=''):
    client.post('/api/ask-worker/claim?wait=0')
    key=client.post('/api/ask',json=dict(question=question,previous=previous)).json()['id']
    job=client.post('/api/ask-worker/claim?wait=0').json()
    assert job['id']==key and client.post(f'/api/ask-worker/{key}/accept',json=dict(token=job['token'])).status_code==200
    use=lambda name,**args:client.post('/api/tools/'+name,json=dict(arguments=args,ask=f"{key}:{job['token']}"))
    answer=lambda **body:client.post(f'/api/ask-worker/{key}/answer',json=dict(token=job['token'],**body)).json()
    return key,job,use,answer


def test_answer_is_checked_against_what_was_looked_up(client):
    key,job,use,answer=start(client)
    use('search_shops',keywords=['麵'],max_price=150)
    cheap,noodle=client.ids['cheap'],client.ids['noodle']
    # 沒查到的店、寫錯的金額，都會被退回重寫。
    bad=answer(text='甲店也不錯',picks=[dict(id=noodle,reason='便宜')])
    assert not bad['ok'] and str(noodle) in bad['problems'][0]
    assert answer(text='乙店的麵 50 元，在 150 元以內。',picks=[dict(id=cheap,reason='陽春麵 NT$50')])['ok']
    done=client.get('/api/ask/'+key).json()
    assert done['status']=='done' and done['shops'][0]['price']==50 and done['shops'][0]['reason']=='陽春麵 NT$50'
    assert done['steps'][0]=='找店：麵 · 150 元以內 → 1 家'
    assert client.post(f'/api/ask-worker/{key}/answer',json=dict(token=job['token'],text='再一次')).status_code==409


def test_second_failure_hides_the_wording(client):
    key,_,use,answer=start(client)
    use('search_shops',keywords=['麵'],max_price=150)
    wrong=dict(text='只要 35 元',picks=[dict(id=client.ids['cheap'],reason='只要 35 元')])
    assert not answer(**wrong)['ok']
    assert answer(**wrong)['ok']
    done=client.get('/api/ask/'+key).json()
    assert '35' not in json.dumps([done['text'],done['shops']],ensure_ascii=False) and done['shops'][0]['name']=='乙店'


def test_price_must_belong_to_that_shop(client):
    _,_,use,answer=start(client,'有什麼麵')
    use('search_shops',keywords=['麵'])
    mixed=answer(text='兩家都有麵',picks=[dict(id=client.ids['cheap'],reason='牛肉麵 200 元')])
    assert not mixed['ok'] and '乙店' in mixed['problems'][0]


def test_follow_up_remembers_the_shops(client):
    key,_,use,answer=start(client)
    use('search_shops',keywords=['麵'],max_price=150)
    answer(text='推薦乙店',picks=[dict(id=client.ids['cheap'],reason='近')])
    _,job,_,answer=start(client,'第一家多少錢',key)
    assert job['history'][0]['shops']==[dict(id=client.ids['cheap'],name='乙店')]
    assert answer(text='50 元',picks=[dict(id=client.ids['cheap'],reason='陽春麵')])['ok']


def test_question_taken_by_a_closed_window_comes_back(client,monkeypatch):
    client.post('/api/ask-worker/claim?wait=0')
    key=client.post('/api/ask',json=dict(question='麵')).json()['id']
    lost=client.post('/api/ask-worker/claim?wait=0').json()
    assert client.post('/api/ask-worker/claim?wait=0').json() is None
    monkeypatch.setattr('app.assistant.ACCEPT',0)
    again=client.post('/api/ask-worker/claim?wait=0').json()
    assert again['id']==key and again['token']!=lost['token']
    accept=lambda job:client.post(f'/api/ask-worker/{key}/accept',json=dict(token=job['token'])).status_code
    assert (accept(lost),accept(again),accept(again))==(409,200,409)


def test_only_for_the_owner_and_only_when_online(client):
    assert client.post('/api/ask',json={'question':'麵'}).status_code==503
    assert client.get('/api/ask/status').json()=={'online':False}
    for method,path in (('get','/ask'),('get','/api/tools'),('post','/api/ask-worker/claim')):
        assert getattr(client,method)(path,headers={'x-guest':'1'}).status_code==403
    assert client.post('/api/tools/get_shop',json={'arguments':{'shop_id':1}},headers={'x-guest':'1'}).status_code==403
    assert '問助理' in client.get('/ask').text


def test_too_many_lookups_stop(client):
    _,_,use,_=start(client)
    codes=[use('catalog_overview').status_code for _ in range(13)]
    assert codes==[200]*12+[422]


@pytest.mark.parametrize('text,expected',[('NT$1,200',{1200}),('90–140 元',{90,140}),('示範路 120 號，2024 年，300 公尺',set()),('大約50塊',{50}),('$80 到 $120',{80,120}),
    ('三百元',{300}),('兩百五十塊',{250}),('一百五元',{150}),('一百零五元',{105}),('十五元',{15}),('一千兩百元',{1200}),('一百元',{100}),('三家都在十字路口',set())])
def test_amounts(text,expected):
    assert amounts(text)==expected


def test_mcp_protocol(monkeypatch,client):
    def request(path,data=None,timeout=0):
        return (client.get(path) if data is None else client.post(path,json=data)).json()
    monkeypatch.setattr(food_mcp,'request',request)
    assert food_mcp.handle(dict(method='initialize',params=dict(protocolVersion='2025-06-18')))['protocolVersion']=='2025-06-18'
    assert food_mcp.handle(dict(method='initialize',params=dict(protocolVersion='1999')))['protocolVersion']==food_mcp.VERSIONS[0]
    listed=food_mcp.handle(dict(method='tools/list'))['tools']
    assert [t['name'] for t in listed]==list(tools.TOOLS) and all(t['inputSchema']['type']=='object' for t in listed)
    reply=food_mcp.handle(dict(method='tools/call',params=dict(name='get_shop',arguments=dict(shop_id=client.ids['cheap']))))
    assert not reply['isError'] and json.loads(reply['content'][0]['text'])['name']=='乙店'
    with pytest.raises(LookupError):
        food_mcp.handle(dict(method='resources/list'))
