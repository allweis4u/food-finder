"""AI 助理能用的查詢工具。只讀資料庫，不碰網路，也沒有任何寫入。

工具只回資料庫裡有的東西；沒有的欄位回 null，並說明缺了多少，讓模型答得出「不知道」。
"""
import json
import unicodedata
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .catalog import _PRICE, _SHARED, catalog_cte, lowest_price, meal_estimate
from .geo import Region, distance


class Args(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Search(Args):
    keywords: list[str] = Field([], max_length=12, description='餐點或店名的字詞，符合任何一個就算。找一類食物時把常見說法都列出來，例如找麵：["麵","拉麵","烏龍","米線"]。沒有指定食物就留空。')
    exclude: list[str] = Field([], max_length=12, description='不想要的字詞。店名含有就整家排除，菜單裡含有的品項會略過。')
    min_price: int | None = Field(None, ge=0, le=100000, description='最低價格（元）')
    max_price: int | None = Field(None, ge=0, le=100000, description='最高價格（元）。設了之後，不知道價格的店不會列出，只回家數。')
    max_distance_m: int | None = Field(None, ge=1, le=50000, description='離使用者中心點的直線距離上限（公尺）。走路五分鐘約 400。')
    min_rating: float | None = Field(None, ge=0, le=5, description='最低評分。沒有評分的店會被排除。')
    lunch: Literal['any','known'] = Field('any', description='known 只留確定中午有營業的店。確定中午沒開的店一律排除。')
    sort: Literal['price','distance','rating'] = Field('distance', description='排序方式')
    everywhere: bool = Field(False, description='預設只查使用者圈選的區域。使用者說遠一點也可以、開車去、或指定別的地區時才設 true。')
    limit: int = Field(8, ge=1, le=20, description='最多回幾家')


class Detail(Args):
    shop_id: int = Field(description='search_shops 回傳的 id')


class Overview(Args):
    pass


def plain(text):
    return unicodedata.normalize('NFKC',text or '').lower()


def item_price(line):
    """單一品項的價格；合菜、多人份不算，免得把一桌的價格當成一個人的。"""
    line = unicodedata.normalize('NFKC',line)
    found = None if _SHARED.search(line) else _PRICE.search(line)
    return float((found[1] or found[3]).replace(',','')) if found else None


def rows(store):
    office = store.office()
    with store.db() as db:
        db.create_function('lowest_price',6,lowest_price,deterministic=True)
        found = [dict(r) for r in db.execute(catalog_cte()+'''SELECT c.*,st.state AS open_state FROM catalog c
            LEFT JOIN shop_status st ON st.shop_id=c.id WHERE c.business_status!='closed' ORDER BY c.id''')]
        # 和清單頁一樣，只看使用者選定的區域；沒選過就是全部。
        area = db.execute('SELECT a.polygon FROM catalog_area c JOIN areas a ON a.id=c.area_id WHERE c.mode=?',(store.mode,)).fetchone()
    region = Region(json.loads(area['polygon'])) if area else None
    for row in found:
        spot = (row['latitude'],row['longitude'])
        row['in_area'] = region is None or (None not in spot and region.contains(*spot))
        row['distance_m'] = round(distance((office['lat'],office['lng']),spot)) if office and None not in spot else None
    return found


def card(row, items=None, price=None):
    """模型和頁面看到的是同一份：價格、距離都從資料庫來。"""
    estimate = meal_estimate(row['budget_price'])
    if price is None:
        price = lowest_price(row['budget_menu'],row['budget_price'],None,None,row['budget_review'],row['budget_basis'])
    return dict(id=row['id'],name=row['name'],address=row['address'],distance_m=row['distance_m'],
                price=int(price) if price is not None else None,
                price_kind=('外送價' if row['use_delivery'] else '到店價')+(f'（{estimate[0]} 年估算）' if estimate and not items else ''),
                rating=row['rating'],rating_source=row['rating_source'],
                lunch={'yes':'中午有營業','no':'中午沒營業'}.get(row['lunch_service'],'中午營業與否未確認'),
                warning='可能已歇業或改名，出發前請確認' if row['open_state']=='suspect' else '',
                items=(items if items is not None else row['budget_menu'].splitlines())[:6])


def search_shops(store, args):
    wanted, unwanted = ([plain(w).strip() for w in words if w.strip()] for words in (args.keywords,args.exclude))
    has = lambda words,text: any(w in plain(text) for w in words)
    matches, evening, unpriced, outside = [], [], 0, 0
    for row in rows(store):
        if (args.lunch=='known' and row['lunch_service']=='') or has(unwanted,row['name']):
            continue
        if args.max_distance_m is not None and (row['distance_m'] is None or row['distance_m']>args.max_distance_m):
            continue
        if args.min_rating is not None and (row['rating'] is None or row['rating']<args.min_rating):
            continue
        menu = [line for line in row['budget_menu'].splitlines() if line.strip() and not has(unwanted,line)]
        items, price = None, None
        if wanted:
            items = [line for line in menu if has(wanted,line)]
            if not items and not has(wanted,row['name']):
                continue
        inside = lambda value: ((args.min_price is None or value>=args.min_price)
                                and (args.max_price is None or value<=args.max_price))
        bounded = args.min_price is not None or args.max_price is not None
        if items:
            # 問的是某種餐點，預算就要比那幾樣的價格，不能拿同一家店別的便宜品項來充數。
            priced = [(p,line) for line in items if (p:=item_price(line)) is not None]
            kept = [(p,line) for p,line in priced if inside(p)]
            price = min((p for p,_ in kept),default=None)
            if bounded:
                items = [line for _,line in kept]
        else:
            priced = lowest_price('\n'.join(menu),row['budget_price'],None,None,row['budget_review'],row['budget_basis']) is not None
            price = lowest_price('\n'.join(menu),row['budget_price'],args.min_price,args.max_price,row['budget_review'],row['budget_basis'])
            items = menu if unwanted else None
        if bounded and price is None:
            unpriced += not priced and (row['in_area'] or args.everywhere)
            continue
        if not (row['in_area'] or args.everywhere):
            outside += 1
            continue
        if row['lunch_service']=='no':
            evening.append(row['name'])
            continue
        matches.append(card(row,items,price))
    last = lambda value: float('inf') if value is None else value
    matches.sort(key=lambda s:(-(s['rating'] if s['rating'] is not None else -1) if args.sort=='rating'
                               else last(s['price' if args.sort=='price' else 'distance_m']),last(s['distance_m']),s['id']))
    return dict(total=len(matches),shown=min(len(matches),args.limit),unknown_price=unpriced,outside_area=outside,not_open_at_lunch=evening[:5],
                rated=sum(s['rating'] is not None for s in matches),shops=matches[:args.limit])


def get_shop(store, args):
    row = next((r for r in rows(store) if r['id']==args.shop_id),None)
    if not row:
        raise ValueError('找不到這家店，或已經歇業。id 要用 search_shops 回傳的。')
    return card(row) | dict(menu=row['menu'].splitlines(),delivery_menu=row['delivery_menu'].splitlines(),
                            notes=row['visit_info'],source=row['source'],checked=row['checked'])


def catalog_overview(store, args):
    everything = rows(store)
    found = [r for r in everything if r['in_area']]
    cards = [card(r) for r in found]
    count = lambda test: sum(bool(test(c)) for c in cards)
    return dict(shops=len(cards),outside_area=len(everything)-len(cards),with_price=count(lambda c:c['price'] is not None),with_rating=count(lambda c:c['rating'] is not None),
                lunch_confirmed=sum(r['lunch_service']=='yes' for r in found),with_distance=count(lambda c:c['distance_m'] is not None),
                possibly_closed=count(lambda c:c['warning']),
                not_recorded=['即時營業狀態','排隊人數','訂位','熱量','過敏原'])


TOOLS = {
    'search_shops':(Search,search_shops,'依餐點、價格、距離、評分找店。條件寬一點先看有幾家，結果是空的就放寬或換說法再查。'),
    'get_shop':(Detail,get_shop,'看一家店的完整菜單和備註。要比較細節、確認有沒有某樣餐點時使用。'),
    'catalog_overview':(Overview,catalog_overview,'清單整體有幾家店、哪些欄位有資料。被問到資料範圍，或懷疑某個欄位沒有資料時使用。'),
}


def describe():
    listed = []
    for name,(model,_,text) in TOOLS.items():
        schema = model.model_json_schema()
        schema.pop('title',None)
        listed.append(dict(name=name,description=text,inputSchema=schema))
    return listed


def call(store, name, arguments):
    if name not in TOOLS:
        raise ValueError('沒有這個工具：'+name)
    model,function,_ = TOOLS[name]
    try:
        args = model.model_validate(arguments)
    except ValidationError as exc:
        raise ValueError('參數錯誤：'+'；'.join(f"{'.'.join(map(str,e['loc']))} {e['msg']}" for e in exc.errors())) from None
    return function(store,args)
