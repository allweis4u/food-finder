"""Constrain AI choices to the public pages and image bytes we actually retrieved."""
import asyncio
import base64
import json
import re
import unicodedata
from datetime import datetime
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup
from PIL import Image
from pydantic import BaseModel, Field

from . import menu_crawler as crawler
from .catalog import _SHARED
from .geo import distance


class Source(BaseModel):
    url: str = Field(max_length=1200)
    menu: str = Field('',max_length=1500)
    venue: str = Field('',max_length=1500)


class Meal(BaseModel):
    dish: str = Field(min_length=2,max_length=50,pattern=r'^[^\r\n<>]+$')
    price: int = Field(ge=1,le=9999,strict=True)


class Selection(BaseModel):
    page: int = -1
    year: int = 0
    meals: list[Meal] = Field(default_factory=list,max_length=6)
    menu: int = -1
    venue: int = -1
    image_price: bool = False
    menu_image: int = -1
    venue_image: int = -1


def normalized(value):
    return crawler.compact(unicodedata.normalize('NFKC',value))


def allowed(url):
    host = (urlsplit(url).hostname or '').lower().strip('.')
    return (url.startswith('https://') and not re.search(
        r'(^|\.)(google\.[a-z.]+|googleusercontent\.com|googleapis\.com|gstatic\.com|youtu\.be|youtube\.com|tiktok\.com)$',host)
        and not re.search(r'/(reel|videos?|shorts)/',url,re.I))


DIGITS = str.maketrans('一二三四五六七八九','123456789')


def bare(name):
    """店名只留文字和數字：「小食堂-示範店」和「小食堂示範店」是同一家。"""
    return re.sub(r'[\W_]','',normalized(name))


def sections(text):
    # 「示範路二段」和「示範路2段」都有人寫。只換「段」前面那個字，路名裡的數字不動。
    return re.sub(r'[一二三四五六七八九](?=段)',lambda m: m[0].translate(DIGITS),text)


def branch(soup, target):
    """頁面是不是這間分店：標題有店名，內文有同一個城市、同一條路、同一個門牌。

    食記很少把「台中市中區範例里」寫全，所以不要求整串地址一字不差；門牌一定要對，
    同一條路上的另一間分店不能混進來。
    """
    title = normalized(soup.title.get_text() if soup.title else '')
    if not bare(target['name']) or bare(target['name']) not in bare(title) or re.search(r'懶人包|精選|盤點|\d+家',title):
        return None
    address = sections(re.sub(r'^\d{3,6}','',normalized(target['address'])))
    found = re.match(r'(?:(.{2})[市縣])?(?:.{1,3}?[區鄉鎮市])?(?:.{1,3}?里)?(?:\d+鄰)?(.+?[路街段巷弄])(\d+(?:[之-]\d+)?)(?:[、,~]\d+)*號',address)
    if not found:
        return None
    city,road,number = found.groups()
    text = soup.get_text(' ',strip=True)
    flat = sections(normalized(text))
    if city and city not in flat:
        return None
    # 門牌後面不能再接數字或「之」：1 號不是 13 號，也不是 1 之 2 號。
    if not re.search(re.escape(road)+re.escape(number).replace('之','[之-]')+r'(?:[、,~]\d+)*號(?!之)',flat):
        return None
    return text


def coordinates(soup,target,url):
    if target.get('lat') is None or target.get('lng') is None:
        return None
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            nodes = crawler.json_nodes(json.loads(script.get_text()))
            for node in nodes:
                if normalized(str(node.get('name'))) != normalized(target['name']):
                    continue
                geo = node.get('geo') or {}
                lat,lng = float(geo['latitude']),float(geo['longitude'])
                if -90<=lat<=90 and -180<=lng<=180 and distance((lat,lng),(target['lat'],target['lng']))<=150:
                    addr=re.sub(r'^\d{3,6}', '', normalized(target['address'])).split('號',1)[0]+'號'
                    if addr in normalized(soup.get_text(' ',strip=True)):
                        return dict(latitude=lat,longitude=lng,source_url=url,name=node['name'],address=addr)
        except (TypeError,KeyError,ValueError):
            continue


ERRORS = (OSError,ValueError,httpx.HTTPError,httpx.InvalidURL,Image.DecompressionBombError)


PICTURES = 6          # 每頁最多給 AI 看幾張
SMALL = 900           # 給 AI 挑的縮圖邊長；存檔用的是另一份較大的


async def gallery(client,soup,url,page):
    """把內文的大圖抓下來給 AI 看著挑。以前要它憑網址猜哪張是菜單，猜不中就沒有圖。"""
    links = []
    for img in soup.select('img'):
        src = next((img.get(k) for k in ('data-src','data-lazy-src','data-original','src') if img.get(k)),'')
        src = urljoin(url,src)
        if (allowed(src) and src not in links and not re.search(r'logo|icon|avatar|banner|sprite|\.(svg|gif)(\?|$)',src,re.I)
                and not (str(img.get('width','')).isdigit() and int(img['width'])<200)):
            links.append(src)
    async def load(src):
        try:
            raw,final = await crawler.public_get(client,src,12_000_000)
            if not allowed(final):
                return None
            large = await asyncio.to_thread(crawler.jpeg_image,raw,1800)
            small = await asyncio.to_thread(crawler.jpeg_image,base64.b64decode(large),SMALL)
            return large,small
        except ERRORS:
            return None
    # 前面幾張常是版面圖，多抓一些再取前幾張成功的。
    found = [x for x in await asyncio.gather(*(load(src) for src in links[:PICTURES*2])) if x and len(x[1])>24_000]
    page['pictures'],page['images'] = [x[0] for x in found[:PICTURES]],[x[1] for x in found[:PICTURES]]


async def collect(sources,target,pages):
    async with httpx.AsyncClient(trust_env=False,timeout=8,headers={'User-Agent':'FoodFinder/1.0'}) as client:
        for source in sources:
            try:
                if not allowed(source.url) or any(p['url']==source.url for p in pages):
                    continue
                raw,url = await crawler.public_get(client,source.url,3_000_000)
                if not allowed(url):
                    continue
                soup = BeautifulSoup(raw,'html.parser')
                text = branch(soup,target)
                if not text:
                    continue
                delivery = bool(re.search(r'ubereats\.|foodpanda\.',urlsplit(url).hostname or ''))
                if not delivery and re.search(r'外送價|外送菜單|平台價格',text):
                    continue
                page = dict(url=url,text=text[:6500],delivery=delivery,location=coordinates(soup,target,url))
                pages.append(page)
                if delivery:
                    continue
                embedded = {urljoin(url,img.get(k,'')) for img in soup.select('img') for k in ('src','data-src','data-lazy-src') if img.get(k)}
                for field in ('menu','venue'):
                    if field not in target['needs'] or any(p.get(field) for p in pages):
                        continue
                    try:
                        src = getattr(source,field)
                        if src not in embedded or not allowed(src):
                            continue
                        raw,final = await crawler.public_get(client,src,12_000_000)
                        if not allowed(final):
                            continue
                        image = await asyncio.to_thread(crawler.jpeg_image,raw,1800 if field=='menu' else 840)
                        if len(image)<=(2_400_000 if field=='menu' else 800_000):
                            page[field] = image
                    except ERRORS:
                        continue
                if {'menu','venue'} & set(target['needs']):
                    await gallery(client,soup,url,page)
            except ERRORS:
                continue
    return pages


def saved_menu(db,sid,needs):
    if not sid or 'price' not in needs:
        return []
    row=db.execute("""SELECT i.jpeg,c.label,c.url FROM local_shops l
        JOIN menu_images i ON i.digest=substr(l.menu_images,1,64) JOIN menu_credits c ON c.digest=i.digest
        WHERE l.id=?""",(sid,)).fetchone()
    if not row or not allowed(row['url']) or re.search(r'外送|影片',row['label']):
        return []
    return [dict(url=row['url'],text=row['label'],menu=base64.b64encode(row['jpeg']).decode(),
                 saved=True,delivery=False)]


def supported(page,meal,image_price):
    dish = normalized(meal.dish)
    if _SHARED.search(dish) or re.search(r'加點|加購|單顆|甜點|飲料|小菜|白飯|平均|均消|元起',dish):
        return False
    if image_price:
        return bool(page.get('menu'))
    # A proposed amount must belong to this dish, not simply occur elsewhere on the page.
    return bool(re.search(re.escape(dish)+r'[:|/-]?(?:nt\$?|\$)?'+str(meal.price)+r'(?![\d.])',normalized(page['text'])))


def changes_for(target,pages,pick,original):
    today=datetime.now(ZoneInfo('Asia/Taipei')).date()
    changes={}
    credit=None
    photo_url=''
    primary=None
    def get(i):
        return pages[i] if 0<=i<len(pages) else {}
    for kind,i,n in [('menu',pick.menu,pick.menu_image),('venue',pick.venue,pick.venue_image)]:
        pictures=get(i).get('pictures') or []
        if 0<=n<len(pictures):
            pages[i][kind]=pictures[n]
    for kind,i in [('menu',pick.menu),('venue',pick.venue)]:
        page=get(i)
        if kind not in target['needs'] or not page.get(kind) or page.get('saved'):
            continue
        if kind=='menu':
            changes['menu_photos']=[page[kind]]
            credit=(f'AI 核對到店菜單 · {today} 查閱',page['url'])
        else:
            changes['photo']=page[kind]
            photo_url=page['url']
        primary=page
    page=get(pick.page)
    if page and 'price' in target['needs'] and (not pick.image_price or pick.menu==pick.page):
        delivery=page['delivery']
        prefix='delivery_' if delivery else ''
        prices={m.dish:m.price for m in pick.meals if supported(page,m,pick.image_price)}
        if prices and (not delivery or 'delivery' in target['needs']):
            year=pick.year if 2000<=pick.year<=today.year and re.search(r'(?<!\d)'+str(pick.year)+r'(?!\d)',page['text']) else 0
            channel='外送' if delivery else '到店'
            items='、'.join(f'{k} {v} 元' for k,v in prices.items())
            when=f'{year} 年' if year else f'{today.year} 年查閱，來源未標年份'
            note=f'{when} · AI {channel}估算（{today} 查核） {items}　{page["url"]}'
            info='\n'.join(filter(None,[original.get('visit_info'),note]))
            if len(info)<=1200:
                changes['visit_info']=info
                changes[prefix+'price']=f'單人餐費（{year or today.year} 年估算） NT${min(prices.values())}–{max(prices.values())}'
                if delivery:
                    changes.update(delivery_source='外送平台 · AI 估算',delivery_source_url=page['url'],delivery_checked=str(today))
                elif not original.get('visit_source_url'):
                    changes['visit_source_url']=page['url']
                primary=page
    if changes and not original:
        # Persist only independently confirmed identity and location, never Google coordinates.
        loc=next((p['location'] for p in pages if p.get('location')),None)
        if not loc:
            return {},None,''
        loc=dict(loc)
        changes.update(name=loc.pop('name'),address=loc.pop('address'),location=loc,source='公開資料 · AI 核對',
                       source_url=primary['url'],area_id=target['area_id'])
    return changes,credit,photo_url
