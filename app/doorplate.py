"""替只有座標、沒有門牌的店找出地址。

地圖上新出現的店常常只有店名和位置。沒有門牌就無法確認網頁講的是不是這家，菜單和價格也補不了。
門牌一定來自公開網頁，而且要說得通：在店旁邊的路上、同一個行政區，並和同一條路上已知的門牌對得起來。
"""
import asyncio
import json
import logging
import math
import re
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup

from . import menu_crawler as crawler
from .evidence import ERRORS, allowed, bare, normalized, sections, titles
from .geo import distance

NEAR = 45            # 幾公尺內的路才算在店旁邊
NEXT_DOOR = 120      # 這麼近的店所在的路也算：商場裡的店離馬路遠，門牌卻是同一條路
AROUND = 1500        # 這個範圍內已知的店用來確認行政區
log = logging.getLogger(__name__)

ADDRESS = re.compile(r'(.{2}[市縣])(.{1,3}?[區鄉鎮市])(?:.{2,3}?里)?(?:\d+鄰)?'
                     r'([^市縣區里鄉鎮\d]+(?:路|街|大道)(?:\d段)?(?:\d+巷)?(?:\d+弄)?)(\d+)(?:[-之]\d+)?(?:[、,~]\d+)*號')


def plain(address):
    return sections(re.sub(r'^\d{3,6}','',normalized(address)))


def init(db):
    db.execute('''CREATE TABLE IF NOT EXISTS shop_roads (
        shop_id INTEGER PRIMARY KEY REFERENCES local_shops(id) ON DELETE CASCADE,
        latitude REAL NOT NULL, longitude REAL NOT NULL, roads TEXT NOT NULL)''')


def meters_to(way, lat, lng):
    k = math.cos(math.radians(lat))*111_320
    points = [((p['lon']-lng)*k,(p['lat']-lat)*110_540) for p in way['geometry']]
    best = math.inf
    for (x1,y1),(x2,y2) in zip(points,points[1:]):
        dx,dy = x2-x1,y2-y1
        size = dx*dx+dy*dy
        t = max(0,min(1,-(x1*dx+y1*dy)/size)) if size else 0
        best = min(best,math.hypot(x1+t*dx,y1+t*dy))
    return best


async def overpass(query):
    async with httpx.AsyncClient(timeout=30,headers={'User-Agent':'FoodFinder/1.0'}) as client:
        response = await client.post('https://overpass-api.de/api/interpreter',data={'data':query})
        response.raise_for_status()
        return response.json()['elements']


async def remember_roads(store):
    """記下每家缺門牌的店旁邊有哪些路。位置沒變就不重查；地圖服務查不到時，下次再補。"""
    with store.db() as db:
        shops = db.execute("""SELECT l.id,g.latitude AS lat,g.longitude AS lng FROM local_shops l
            JOIN shop_locations g ON g.shop_id=l.id LEFT JOIN shop_roads r ON r.shop_id=l.id
            AND r.latitude=g.latitude AND r.longitude=g.longitude
            WHERE l.address='' AND l.business_status!='closed' AND l.lunch_service!='no' AND r.shop_id IS NULL LIMIT 60""").fetchall()
    if not shops:
        return
    wanted = ''.join(f'way["highway"]["name"](around:{NEAR},{s["lat"]},{s["lng"]});' for s in shops)
    try:
        ways = await overpass(f'[out:json][timeout:25];({wanted});out geom tags;')
    except (httpx.HTTPError,ValueError,KeyError) as exc:
        log.warning('nearby roads: %r',exc)
        return
    with store.db() as db:
        for s in shops:
            roads = {w['tags']['name'] for w in ways if meters_to(w,s['lat'],s['lng'])<=NEAR}
            roads = sorted(r for r in roads if re.search(r'(路|街|大道|段|巷|弄)$',r))
            db.execute('INSERT OR REPLACE INTO shop_roads VALUES(?,?,?,?)',(s['id'],s['lat'],s['lng'],json.dumps(roads,ensure_ascii=False)))


def known_plates(db):
    known = []
    for r in db.execute("""SELECT l.address,g.latitude,g.longitude FROM local_shops l
            JOIN shop_locations g ON g.shop_id=l.id AND g.address=l.address WHERE l.address!=''"""):
        if found := ADDRESS.search(plain(r['address'])):
            known.append(dict(area=found[1]+found[2],road=found[3],number=int(found[4]),spot=(r['latitude'],r['longitude'])))
    return known


def beside(roads, spot, known):
    """店旁邊的路，加上隔壁已知店家所在的路。"""
    names = {sections(normalized(r)):r for r in roads}
    for k in known:
        if distance(spot,k['spot'])<=NEXT_DOOR:
            names.setdefault(k['road'],re.sub(r'\d(?=段)',lambda m: '零一二三四五六七八九'[int(m[0])],k['road']))
    return list(names.values())


def plausible(spot, area, road, number, known):
    """True 對得起來，False 對不起來，None 沒有東西可以對照。"""
    areas = {k['area'] for k in known if distance(spot,k['spot'])<=AROUND}
    if areas and area not in areas:
        return False
    same = [k for k in known if k['road']==road and k['area'][:3]==area[:3]]
    if not same:
        return None
    # 門牌差一號約隔幾公尺。長路上的另一間分店，號碼相近的店會離得很遠。
    nearest = min(same,key=lambda k: abs(k['number']-number))
    return distance(spot,nearest['spot'])<=150+5*abs(nearest['number']-number)


def plates(soup, target):
    """這一頁寫的、在店旁邊那幾條路上的門牌。標題沒有店名的頁面不算。"""
    title = normalized(soup.title.get_text() if soup.title else '')
    if not any(n in bare(title) for n in titles(target['name'])) or re.search(r'懶人包|精選|盤點|\d+家|top\d+',title):
        return None
    text = sections(normalized(soup.get_text(' ',strip=True)))
    found = {}
    for name in target['roads']:
        road = sections(normalized(name))
        for m in re.finditer(r'(.{2}[市縣])(.{1,3}?[區鄉鎮市])(?:.{2,3}?里)?(?:\d+鄰)?'+re.escape(road)+r'(\d+)([-之]\d+)?(?:[、,~]\d+)*號',text):
            extra = (m[4] or '').replace('-','之')
            found[(m[1]+m[2],road,int(m[3]),extra)] = f'{m[1]}{m[2]}{name}{m[3]}{extra}號'
    return found


async def find(sources, target, known, report):
    """回傳 (地址, 依據網址)。頁面之間說法不同，或和附近的門牌對不起來，就不採用。"""
    def reject(why):
        report[why] = report.get(why,0)+1
    spot = (target['lat'],target['lng'])
    async with httpx.AsyncClient(trust_env=False,timeout=8,headers={'User-Agent':'FoodFinder/1.0'}) as client:
        async def read(source):
            if not allowed(source.url):
                return reject('不能用的網站')
            try:
                raw,url = await crawler.public_get(client,source.url,3_000_000)
            except ERRORS:
                return reject('網頁打不開')
            found = await asyncio.to_thread(lambda: plates(BeautifulSoup(raw,'html.parser'),target))
            if found is None:
                return reject('標題不是這家店')
            if len(found)!=1:      # 分店列表會列出好幾個門牌，看不出是哪一個
                return reject('沒有寫附近的門牌' if not found else '列了多個門牌')
            (key,address), = found.items()
            verdict = plausible(spot,*key[:3],known)
            if verdict is False:
                return reject('是別間分店')
            return key,address,url,verdict
        pages = [p for p in await asyncio.gather(*(read(s) for s in {s.url:s for s in sources}.values())) if p]
    if len({p[0] for p in pages})>1:
        reject('各網頁門牌不同')
        return None
    if not pages:
        return None
    # 附近沒有同一條路的店可以對照時，要兩個不同網站寫的一樣才算數。
    if not any(p[3] for p in pages) and len({urlsplit(p[2]).hostname.removeprefix('www.') for p in pages})<2:
        reject('只有一個網站寫，無法對照')
        return None
    return pages[0][1],pages[0][2]
