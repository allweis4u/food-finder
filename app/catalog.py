import base64
import binascii
import hashlib
import json
import re
import unicodedata
from functools import partial
from datetime import date, datetime
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, ValidationError, model_validator
from .geo import Region, distance
from .price_review import sync_review


class Shop(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=150)
    area_id: int | None = None
    address: str = Field('', max_length=250)
    visit_info: str = Field('', max_length=1200)
    lunch_service: Literal['','yes','no'] = ''
    business_status: Literal['','closed'] = ''
    meal_review: str = Field('',max_length=600)
    solo_items: str = Field('',max_length=2400)
    visit_source_url: HttpUrl | None = None
    price: str = Field('', max_length=180)
    menu: str = Field('', max_length=4000)
    menu_images: str = Field('', max_length=779, pattern=r'^(?:[0-9a-f]{64}(?:,[0-9a-f]{64})*)?$')
    rating: float | None = Field(None, ge=0, le=5, allow_inf_nan=False)
    rating_source: str = Field('', max_length=100)
    source: str = Field('自行記錄', min_length=1, max_length=150)
    source_url: HttpUrl | None = None
    checked: date = Field(default_factory=lambda: datetime.now(ZoneInfo('Asia/Taipei')).date())
    delivery_price: str = Field('',max_length=180)
    delivery_menu: str = Field('',max_length=4000)
    delivery_rating: float | None = Field(None, ge=0, le=5, allow_inf_nan=False)
    delivery_rating_source: str = Field('',max_length=100)
    delivery_source: str = Field('',max_length=150)
    delivery_source_url: HttpUrl | None = None
    delivery_checked: date | None = None
    # Omitted keeps a saved photo. An empty string explicitly removes it.
    photo: str | None = Field(None, max_length=800_000)

    @model_validator(mode='after')
    def rating_attribution(self):
        if self.rating is not None and not self.rating_source:
            raise ValueError('請填寫評分來源，例如「我的評分」。')
        if self.delivery_rating is not None and not self.delivery_rating_source:
            raise ValueError('請填寫外送評分來源。')
        return self


class ShopLocation(BaseModel):
    latitude: float = Field(ge=-90,le=90,allow_inf_nan=False)
    longitude: float = Field(ge=-180,le=180,allow_inf_nan=False)
    source_url: HttpUrl


def photo_bytes(photo):
    if photo:
        try:
            jpeg = base64.b64decode(photo, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(422, '照片格式錯誤。')
        if not jpeg.startswith(b'\xff\xd8\xff') or not jpeg.endswith(b'\xff\xd9'):
            raise HTTPException(422, '照片必須是 JPEG 格式。')
        return jpeg
    return None

def save_catalog(store, changes, shop_id=None, from_source=False, photo_url='', follow=(), expected_version=None, menu_credit=None, transaction=None):
    raw_location = changes.pop('location',None)
    try:
        location = ShopLocation.model_validate(raw_location) if raw_location is not None else None
    except ValidationError:
        raise HTTPException(422,'店家定位需要有效的經緯度與來源網址。')
    menu_photos = changes.pop('menu_photos', None)
    if menu_photos is not None and (not isinstance(menu_photos,list) or len(menu_photos)>12 or
            any(not isinstance(img,str) or not img or len(img)>2_400_000 for img in menu_photos)):
        raise HTTPException(422, '菜單最多 12 張，每張 JPEG 不可超過 1.8 MB。')
    if changes.keys() - Shop.model_fields.keys():
        raise HTTPException(422, '含有不支援的店家欄位。')
    from contextlib import nullcontext
    with (nullcontext(transaction) if transaction is not None else store.db()) as db:
        if transaction is None:
            db.execute('BEGIN IMMEDIATE')
        if menu_photos is not None:
            digests = []
            for encoded in menu_photos:
                blob = photo_bytes(encoded)
                digest = hashlib.sha256(blob).hexdigest()
                db.execute('INSERT OR IGNORE INTO menu_images(digest,jpeg) VALUES(?,?)',(digest,blob))
                if menu_credit:
                    db.execute('INSERT OR IGNORE INTO menu_credits(digest,label,url) VALUES(?,?,?)',
                               (digest,*menu_credit))
                digests.append(digest)
            changes['menu_images'] = ','.join(dict.fromkeys(digests))
        original = {}
        overrides = set()
        pending = set()
        current = {}
        version = 0
        if shop_id is not None:
            stored = db.execute('SELECT * FROM shop_sources WHERE shop_id=?', (shop_id,)).fetchone()
            if not stored:
                raise HTTPException(404, '找不到本機店家。')
            original = json.loads(stored['data'])
            overrides = set(json.loads(stored['overrides']))
            pending = set(json.loads(stored['pending']))
            version = db.execute('SELECT max(version) FROM shop_versions WHERE shop_id=?',
                                 (shop_id,)).fetchone()[0]
            if follow and expected_version != version:
                raise HTTPException(409, '來源已再次更新，請重新展開版本對照再採用。')
            current = dict(db.execute('SELECT * FROM local_shops WHERE id=?', (shop_id,)).fetchone())
        prior = dict(original if from_source else current)
        for key in follow:
            if key != 'photo':
                prior[key] = original.get(key, Shop.model_fields[key].default)
        if prior.get('area_id') and not db.execute('SELECT 1 FROM areas WHERE id=?',(prior['area_id'],)).fetchone():
            prior['area_id'] = None
        prior['source_url'] = prior.get('source_url') or None
        prior['visit_source_url'] = prior.get('visit_source_url') or None
        prior['delivery_source_url'] = prior.get('delivery_source_url') or None
        prior['delivery_checked'] = prior.get('delivery_checked') or None
        try:
            shop = Shop.model_validate(prior | changes)
        except ValidationError:
            raise HTTPException(422, '店家欄位或照片格式無效。')
        data = shop.model_dump(mode='json')
        for digest in filter(None,data['menu_images'].split(',')):
            if not db.execute('SELECT 1 FROM menu_images WHERE digest=?',(digest,)).fetchone():
                raise HTTPException(422, '找不到該張菜單圖片。')
        photo = data.pop('photo')
        jpeg = photo_bytes(photo)
        if 'photo' in follow:
            jpeg = stored['jpeg']
            photo = bool(jpeg) or ''
        data['source_url'] = data['source_url'] or ''
        data['visit_source_url'] = data['visit_source_url'] or ''
        data['delivery_source_url'] = data['delivery_source_url'] or ''
        data['delivery_checked'] = data['delivery_checked'] or ''
        if 'area_id' in changes and shop.area_id is not None and not db.execute('SELECT 1 FROM areas WHERE id=?', (shop.area_id,)).fetchone():
            raise HTTPException(422, '選取的區域已不存在。')
        if shop_id is None:
            fields = ','.join(data)
            values = ','.join(':'+key for key in data)
            shop_id = db.execute(f'INSERT INTO local_shops ({fields}) VALUES ({values})', data).lastrowid
            db.execute('INSERT INTO shop_sources(shop_id,data,jpeg,photo_url) VALUES(?,?,?,?)',
                       (shop_id,json.dumps(data,ensure_ascii=False),jpeg,photo_url if jpeg else ''))
        else:
            if from_source:
                for key in overrides - {'photo'}:
                    if data[key] == current[key]:
                        pending.discard(key)
                    elif data[key] != original.get(key):
                        pending.add(key)
                if 'photo' in overrides and photo is not None:
                    effective = db.execute('SELECT jpeg FROM shop_photos WHERE shop_id=?',(shop_id,)).fetchone()
                    if jpeg == (effective[0] if effective else None):
                        pending.discard('photo')
                    elif jpeg != stored['jpeg']:
                        pending.add('photo')
                db.execute('UPDATE shop_sources SET data=? WHERE shop_id=?',
                           (json.dumps(data,ensure_ascii=False),shop_id))
                if photo is not None:
                    db.execute('UPDATE shop_sources SET jpeg=?,photo_url=? WHERE shop_id=?',
                               (jpeg,photo_url if jpeg else '',shop_id))
                data = {key:current[key] if key in overrides else value for key,value in data.items()}
                if 'area_id' not in changes:
                    data['area_id'] = current['area_id']
                if 'photo' in overrides:
                    photo = None
            else:
                for key in data.keys() & changes.keys():
                    if data[key] == original.get(key):
                        overrides.discard(key)
                    elif data[key] != current[key]:
                        overrides.add(key)
                    pending.discard(key)
                if photo is not None:
                    if jpeg == stored['jpeg']:
                        overrides.discard('photo')
                    else:
                        overrides.add('photo')
                    pending.discard('photo')
                overrides.difference_update(follow)
                pending.difference_update(follow)
                db.execute('UPDATE shop_sources SET overrides=? WHERE shop_id=?',
                           (json.dumps(sorted(overrides)),shop_id))
            assignments = ','.join(key+'=:'+key for key in data)
            cursor = db.execute(f'UPDATE local_shops SET {assignments} WHERE id=:id', {**data, 'id':shop_id})
            if not cursor.rowcount:
                raise HTTPException(404, '找不到本機店家。')
        if not version or from_source:
            db.execute('''INSERT INTO shop_versions(shop_id,version,data,jpeg,photo_url)
                SELECT shop_id,?,data,jpeg,photo_url FROM shop_sources WHERE shop_id=?''',
                (version + 1,shop_id))
        if location is not None:
            db.execute('''INSERT OR REPLACE INTO shop_locations(shop_id,address,latitude,longitude,source_url)
                VALUES(?,?,?,?,?)''',(shop_id,shop.address,location.latitude,location.longitude,str(location.source_url)))
        db.execute('UPDATE shop_sources SET pending=? WHERE shop_id=?',
                   (json.dumps(sorted(pending)),shop_id))
        if from_source and store.active_run.get() is not None:
            db.execute('INSERT OR IGNORE INTO crawl_saved(run_id,shop_id,name) VALUES(?,?,?)',
                       (store.active_run.get(),shop_id,data['name']))
        if photo:
            db.execute('INSERT OR REPLACE INTO shop_photos VALUES(?,?)', (shop_id, jpeg))
        elif photo == '':
            db.execute('DELETE FROM shop_photos WHERE shop_id=?', (shop_id,))
        sync_review(db,shop_id,data,from_source,store.active_run.get())
    return {'id':shop_id}


_AMOUNT = r'(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?'
_RANGE = rf'(?:\s*[–—~至-]\s*(?:NT\$|\$)?\s*({_AMOUNT}))?'
_PRICE = re.compile(rf'(?:NT\s*\$|TWD\s*|新台幣\s*|\$)\s*({_AMOUNT}){_RANGE}|({_AMOUNT}){_RANGE}\s*元', re.I)
_MEAL_ESTIMATE = re.compile(r'單人餐費\((\d{4}) 年估算\) NT\$(\d+)–(\d+)')


def meal_estimate(price):
    match = _MEAL_ESTIMATE.fullmatch(unicodedata.normalize('NFKC',price).strip())
    if match:
        year, low, high = map(int,match.groups())
        if 0 < low <= high:
            return year,low,high
    return None


_SHARED = re.compile(r'合菜|桌菜|每桌|一桌|多人|分享餐|家庭餐|全家餐|派對組|雙人|[兩二三四五六七八九十]人|(?<!\d)(?:[2-9]|\d{2,})\s*(?:位|人)|半[隻只]鴨|全鴨|整[隻只]鴨')


def item_name(line):
    return _PRICE.split(unicodedata.normalize('NFKC',line),maxsplit=1)[0].strip()


def lowest_price(menu,price,minimum,maximum,review='',solo_items=''):
    price = unicodedata.normalize('NFKC',price).strip()
    estimate = meal_estimate(price)
    if re.fullmatch(rf'{_AMOUNT}{_RANGE}',price):
        price = 'NT$'+price
    approved = {unicodedata.normalize('NFKC',line).strip() for line in solo_items.splitlines()} if review else set()
    def eligible(line):
        if _SHARED.search(line):
            return False
        if review and len(_PRICE.findall(line))!=1:
            return False
        return (line.strip() in approved or item_name(line) in approved) if review else is_meal(line)
    lines = [line for line in unicodedata.normalize('NFKC',menu).splitlines() if eligible(line)]
    if not estimate and (eligible(price) or (not review and not menu.strip() and not _SHARED.search(price) and _PRICE.match(price))):
        lines.append(price)
    values = [value for line in lines for value in _PRICE.finditer(line)]
    if not values and estimate:
        _,low,high = estimate
        return low if (maximum is None or low<=maximum) and (minimum is None or high>=minimum) else None
    matching = []
    for value in values:
        low = float((value[1] or value[3]).replace(',',''))
        upper = value[2] or value[4]
        high = float(upper.replace(',','')) if upper else low
        if (maximum is None or low<=maximum) and (minimum is None or high>=minimum):
            matching.append(low)
    return min(matching,default=None)


def is_meal(line):
    label = _PRICE.split(line,maxsplit=1)[0]
    if re.search(r'加點|加購|加價|升級|單顆|每顆|每粒|每個|每片|單粒|甜點|奶酪|薯條|脆薯|薯餅單點|飲料|咖啡豆|沙拉及|白飯|小菜|附餐|兒童|/顆|/粒',line):
        return False
    if re.search(r'水餃|鍋貼',label) and not re.search(r'份|盤|[0-9]+\s*顆|套餐',line):
        return False
    return bool(re.search(r'主餐|套餐|午餐|定食|便當|餐盒|早午餐|丼|麵|河粉|咖哩|蛋餅|吐司|捲餅|漢堡|肉堡|起士堡|炒米粉|米線|粥|水餃|鍋貼|飯|三明治|巧巴達|佛卡夏|沙威瑪|鹹派',label))


def price_match(menu,price,minimum,maximum,review='',solo_items=''):
    return lowest_price(menu,price,minimum,maximum,review,solo_items) is not None


def catalog_cte(pricing='auto'):
    """每家店的現行資料，加上這次該用到店價還是外送價。清單頁和 AI 助理共用，算出來的價格才會一致。"""
    # Choose the channel before applying the budget. A cheaper platform meal
    # cannot rescue an over-budget shop that already has an in-store price.
    use_delivery = {'auto':'lowest_price(menu,price,NULL,NULL,budget_review,store_basis) IS NULL AND lowest_price(delivery_menu,delivery_price,NULL,NULL,budget_review,delivery_basis) IS NOT NULL',
                    'store':'0','delivery':'1'}[pricing]
    return f'''WITH reviewed AS (
                    SELECT l.*,loc.latitude,loc.longitude,r.status AS review_status, CASE WHEN l.meal_review!='' THEN l.meal_review
                    WHEN r.status='done' THEN coalesce(nullif(r.reason,''),'已複核') ELSE '' END AS budget_review,
                    r.reason AS review_reason,
                    CASE WHEN l.meal_review!='' THEN l.solo_items ELSE coalesce(r.store_items,'') END AS store_basis,
                    CASE WHEN l.meal_review!='' THEN l.solo_items ELSE coalesce(r.delivery_items,'') END AS delivery_basis
                    FROM local_shops l LEFT JOIN price_reviews r ON r.shop_id=l.id
                    LEFT JOIN shop_locations loc ON loc.shop_id=l.id AND loc.address=l.address),
                    channels AS (SELECT *, ({use_delivery}) AS use_delivery FROM reviewed),
                    catalog AS (SELECT *, CASE WHEN use_delivery THEN delivery_menu ELSE menu END AS budget_menu,
                      CASE WHEN use_delivery THEN delivery_basis ELSE store_basis END AS budget_basis,
                      CASE WHEN use_delivery THEN delivery_price ELSE price END AS budget_price FROM channels) '''


def guest_filter(db):
    """其他人只看得到圈選範圍外的店。範圍通常是住家或公司附近，露出來等於公開位置；沒定位的店也不給看。"""
    regions = [Region(json.loads(row['polygon'])) for row in db.execute('SELECT polygon FROM areas')]
    db.create_function('guest_visible',2,lambda lat,lng: lat is not None and lng is not None
                       and not any(region.contains(lat,lng) for region in regions))
    return ' AND area_id IS NULL AND guest_visible(latitude,longitude)'


def catalog_routes(store, templates, browser_key, mode, sample_name, sample_polygon):
    save = partial(save_catalog, store)
    router = APIRouter()

    @router.get('/')
    def catalog(request: Request, q: str = '', area_id: int | None = None,min_price:str='',max_price:str|None=None,
                sort: Literal['price_asc','price_desc','distance','rating','name','recent'] | None=None,
                view: Literal['list','table','map']='list', lunch: Literal['possible','known','all']='possible',
                pricing: Literal['auto','store','delivery']='auto', show_unpriced: bool=True,
                page: int = Query(1, ge=1), size: Literal['5','10','20'] = '20'):
        catalog_sql = catalog_cte(pricing)
        criteria = '''WHERE business_status != 'closed' AND (instr(lower(name), lower(?)) OR instr(lower(menu), lower(?))
                      OR instr(lower(budget_menu), lower(?)) OR instr(lower(local_shops.address), lower(?)))'''
        args = [q.strip()] * 4
        if lunch=='possible':
            criteria += " AND lunch_service!='no'"
        elif lunch=='known':
            criteria += " AND lunch_service='yes'"
        error = ''
        if max_price is None:
            max_price = '' if min_price else '300'
        try:
            bounds = [int(n) if n else None for n in (min_price,max_price)]
            if any(v is not None and not 0<=v<=1000000 for v in bounds) or (None not in bounds and bounds[0]>bounds[1]):
                raise ValueError
        except ValueError:
            bounds = [None,None]
            error = '請輸入有效的正餐預算，最低價須小於或等於最高價。'
            criteria += ' AND 0'
        guest = bool(request.headers.get('x-guest'))   # 由對外的反向代理標示；不給中心點、距離和圈選範圍
        office = None if guest else store.office()
        if sort is None or (sort == 'distance' and not office):
            sort = 'distance' if office else 'price_asc'
        def office_distance(lat, lng):
            if office is None or lat is None or lng is None:
                return None
            return distance((office['lat'],office['lng']), (lat,lng))

        with store.db() as db:
            db.create_function('office_distance',2,office_distance,deterministic=True)
            db.create_function('price_match',6,price_match,deterministic=True)
            db.create_function('lowest_price',6,lowest_price,deterministic=True)
            db.execute('BEGIN')
            areas = db.execute('''SELECT a.id,a.name,a.polygon FROM areas a
                                  LEFT JOIN catalog_area c ON c.area_id=a.id
                                  WHERE a.mode=? ORDER BY c.area_id IS NULL,a.id DESC''',(mode,)).fetchall()
            regions = []
            if guest:
                criteria += guest_filter(db)
                areas, area_id = [], 0
            for area in areas:
                vertices = json.loads(area['polygon'])
                if area_id and area['id'] != area_id:
                    continue
                if not area_id and area['name'] == sample_name and vertices == sample_polygon:
                    continue
                if area_id is None:
                    area_id = area['id']
                regions.append(Region(vertices))
            area_id = area_id or 0
            if area_id or regions:
                def inside_area(lat, lng):
                    return lat is not None and lng is not None and any(region.contains(lat,lng) for region in regions)
                db.create_function('inside_area',2,inside_area,deterministic=True)
                criteria += ' AND inside_area(latitude,longitude)'
            if not error and (min_price or max_price):
                price_filter = 'price_match(budget_menu,budget_price,?,?,budget_review,budget_basis)'
                if show_unpriced:
                    price_filter += ' OR lowest_price(budget_menu,budget_price,NULL,NULL,budget_review,budget_basis) IS NULL'
                criteria += ' AND (' + price_filter + ')'
                args.extend(bounds)
            elif not show_unpriced:
                criteria += ' AND lowest_price(budget_menu,budget_price,NULL,NULL,budget_review,budget_basis) IS NOT NULL'
            total,priced = db.execute(catalog_sql+'SELECT count(*),count(lowest_price(budget_menu,budget_price,NULL,NULL,budget_review,budget_basis)) FROM catalog local_shops ' + criteria,args).fetchone()
            pages = max(1, (total + int(size)-1) // int(size))
            page = min(page, pages)
            order = {'price_asc':'sort_price IS NULL,sort_price ASC,',
                     'price_desc':'sort_price IS NULL,sort_price DESC,',
                     'distance':'distance_m IS NULL,distance_m ASC,',
                     'rating':'rating IS NULL,rating DESC,','name':'',
                     'recent':'(SELECT max(saved_at) FROM shop_versions WHERE shop_id=local_shops.id) DESC,'}[sort]
            shops = db.execute(catalog_sql+'''SELECT local_shops.*, lowest_price(budget_menu,budget_price,?,?,budget_review,budget_basis) AS sort_price,
                               office_distance(latitude,longitude) AS distance_m, EXISTS(SELECT 1 FROM shop_photos
                               WHERE shop_id=local_shops.id) AS has_photo,
                               json_array_length(s.pending) AS pending_count,
                               mc.label AS menu_credit,mc.url AS menu_url,
                               CASE WHEN NOT EXISTS (SELECT 1 FROM json_each(s.overrides) WHERE value='photo')
                                    THEN s.photo_url END AS photo_url
                               FROM catalog local_shops JOIN shop_sources s ON s.shop_id=local_shops.id
                               LEFT JOIN menu_credits mc ON mc.digest=substr(local_shops.menu_images,1,64) ''' + criteria +
                               ' ORDER BY '+order+'name COLLATE NOCASE, id LIMIT ? OFFSET ?',
                               [*bounds,*args,-1 if view=='map' else int(size),0 if view=='map' else (page-1)*int(size)]).fetchall()
        cards = [dict(row) for row in shops]
        markers = []
        for i,card in enumerate(cards):
            meters = card['distance_m']
            card['distance_band'] = 'unknown'
            card['distance_label'] = '店家位置待確認' if office else '中心點未設定'
            if meters is not None:
                meters = round(meters)
                length = f'{meters:.0f} 公尺' if meters < 1000 else f'{meters/1000:.1f} 公里'
                card['distance_band'] = next((band for limit,band in ((300,'near'),(800,'mid'),(1500,'far'),(3000,'further'))
                                              if meters < limit),'furthest')
                card['distance_label'] = f'距中心點直線約 {length}'
            card['price_label'] = '外送參考價' if card['use_delivery'] else '到店價'
            card['price_display'] = ''
            card['show_price_range'] = False
            if card['sort_price'] is not None:
                low = card['sort_price']
                card['price_display'] = f'NT${low:g} 起'
                card['sort_item'] = next((line for line in card['budget_menu'].splitlines()
                    if lowest_price(line,'',*bounds,card['budget_review'],card['budget_basis'])==card['sort_price']), '')
                dated = re.search(r'（(\d{4}) 年(食記|到店菜單)）',card['sort_item'])
                estimate = meal_estimate(card['budget_price']) if not card['sort_item'] else None
                if estimate:
                    year,low,high = estimate
                    channel = '外送' if card['use_delivery'] else '到店'
                    card['price_label'] = f'{year} 年{channel}估算'
                    card['price_display'] = f'NT${low}–{high}' if high > low else f'約 NT${low}'
                elif dated and not card['use_delivery']:
                    card['price_label'] = f'{dated[1]} 年到店參考價'
                    amounts = [lowest_price(line,'',*bounds,card['budget_review'],card['budget_basis'])
                               for line in card['budget_menu'].splitlines() if dated[0] in line]
                    high = max(amount for amount in amounts if amount is not None)
                    card['show_price_range'] = high > low
                    card['price_display'] = f'NT${low:g}–{high:g}' if high > low else f'NT${low:g}'
            if view=='map' and card['latitude'] is not None:
                markers.append({k:card[k] for k in ('name','address','latitude','longitude','distance_band','distance_label','sort_price','price_label','price_display','use_delivery','id')}
                               | {'page':i//int(size)+1})
        if (min_price or max_price) and not error:
            for card in cards:
                card['budget_items'] = [line for line in card['budget_menu'].splitlines()
                                        if price_match(line,'',*bounds,card['budget_review'],card['budget_basis'])]
        return templates.TemplateResponse(request=request, name='catalog.html', context=dict(
            shops=cards, areas=areas, area_id=area_id, q=q, area_filter=bool(area_id or regions),
            total=total, priced=priced, pricing=pricing, pages=pages, page=page, size=int(size),
            min_price=min_price,max_price=max_price,price_error=error,show_unpriced=show_unpriced,
            sort=sort,view=view,lunch=lunch,markers=markers,office=office,browser_key=browser_key if view=='map' and not guest else ''))

    @router.get('/api/catalog/{shop_id}/photo')
    def photo(shop_id: int, request: Request):
        with store.db() as db:
            allowed = guest_filter(db) if request.headers.get('x-guest') else ''
            row = db.execute('''SELECT p.jpeg FROM shop_photos p JOIN local_shops l ON l.id=p.shop_id
                                LEFT JOIN shop_locations loc ON loc.shop_id=l.id AND loc.address=l.address
                                WHERE l.id=?''' + allowed, (shop_id,)).fetchone()
        if not row:
            raise HTTPException(404, '尚未上傳照片。')
        return Response(row['jpeg'], media_type='image/jpeg')

    @router.get('/api/catalog/menu-images/{digest}')
    def menu_image(digest: str):
        with store.db() as db:
            row = db.execute('SELECT jpeg FROM menu_images WHERE digest=?',(digest,)).fetchone()
        if row is None:
            raise HTTPException(404, '找不到菜單圖片。')
        return Response(row['jpeg'],media_type='image/jpeg',headers={'Cache-Control':'private, max-age=31536000, immutable'})

    @router.post('/api/catalog', status_code=201)
    def add(changes: dict):
        return save(changes)

    @router.put('/api/catalog/{shop_id}')
    def edit(shop_id: int, shop: Shop):
        changes = shop.model_dump(mode='json')
        for field in ('visit_info','visit_source_url','lunch_service','meal_review','solo_items','business_status'):
            if field not in shop.model_fields_set:
                changes.pop(field)
        if 'menu_images' not in shop.model_fields_set:
            changes.pop('menu_images')
        return save(changes, shop_id)

    @router.patch('/api/catalog/{shop_id}')
    def edit_fields(shop_id:int, changes:dict):
        follow = changes.pop('follow_source', [])
        version = changes.pop('expected_version', None)
        if not isinstance(follow,list) or any(not isinstance(k,str) or k not in Shop.model_fields
                                               or k in changes for k in follow):
            raise HTTPException(422, '採用來源的欄位無效。')
        return save(changes, shop_id, follow=follow, expected_version=version)

    @router.patch('/api/catalog/{shop_id}/source')
    def update_source(shop_id:int, changes:dict):
        url = changes.pop('photo_url', '') or ''
        try:
            url = str(HttpUrl(url)) if url else ''
        except ValueError:
            raise HTTPException(422, '照片出處網址無效。')
        with store.db() as db:
            shop = db.execute('SELECT name FROM local_shops WHERE id=?',(shop_id,)).fetchone()
        if not shop:
            raise HTTPException(404,'找不到本機店家。')
        with store.crawl_run('匯入來源資料',shop['name']) as log:
            log['found'] = 1
            return save(changes, shop_id, from_source=True, photo_url=url)

    @router.get('/api/catalog/{shop_id}/source')
    def source(shop_id:int, version:int | None = None):
        with store.db() as db:
            db.execute('BEGIN')
            versions = [dict(r) for r in db.execute(
                'SELECT version,saved_at FROM shop_versions WHERE shop_id=? ORDER BY version DESC',(shop_id,))]
            row = db.execute('''SELECT v.data,v.photo_url,v.jpeg IS NOT NULL AS has_photo,s.overrides,s.pending
                FROM shop_versions v JOIN shop_sources s USING(shop_id)
                WHERE v.shop_id=? AND v.version=?''',
                (shop_id, version if version is not None else versions[0]['version'] if versions else None)).fetchone()
        if not row:
            raise HTTPException(404, '找不到來源資料。')
        return dict(data=json.loads(row['data']), overrides=json.loads(row['overrides']),
                    has_photo=bool(row['has_photo']),photo_url=row['photo_url'],
                    pending=json.loads(row['pending']),versions=versions)

    @router.get('/api/catalog/{shop_id}/source/photo')
    def source_photo(shop_id:int, version:int | None = None):
        with store.db() as db:
            row = db.execute('''SELECT jpeg FROM shop_versions WHERE shop_id=? AND (? IS NULL OR version=?)
                                ORDER BY version DESC LIMIT 1''',(shop_id,version,version)).fetchone()
        if not row or row['jpeg'] is None:
            raise HTTPException(404,'來源尚無照片。')
        return Response(row['jpeg'], media_type='image/jpeg')

    return router
