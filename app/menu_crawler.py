"""Read in-store menus from attributed sources during explicit catalog jobs."""
import asyncio
import base64
import io
import ipaddress
import json
import re
import socket
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlencode, urljoin, urlsplit
from zoneinfo import ZoneInfo
from .catalog import is_meal, lowest_price, save_catalog
from .places import permanently_closed

import httpx
from bs4 import BeautifulSoup
from PIL import Image, ImageOps
from fastapi import HTTPException

@dataclass(frozen=True)
class MenuSource:
    url: str
    label: str
    selector: str
    title_key: str



def compact(text):
    return ''.join(text.casefold().split()).replace('臺','台')


def same_branch(saved,name,address):
    if not address or not saved.get('address'):
        return False
    return compact(saved['address']) in compact(address) and compact(saved['name'])==compact(name)


async def public_get(client,url,limit):
    # Pin the connection to the validated public IP, including on redirects.
    for _ in range(4):
        target = httpx.URL(url)
        if target.scheme != 'https' or target.port not in (443,None) or target.userinfo or not target.host:
            raise ValueError('來源網址無效')
        answers = await asyncio.get_running_loop().getaddrinfo(target.host,443,type=socket.SOCK_STREAM)
        ips = [a[4][0] for a in answers]
        if not ips or not all(ipaddress.ip_address(ip).is_global for ip in ips):
            raise ValueError('來源網址無效')
        ip = next((ip for ip in ips if ':' not in ip),ips[0])
        async with client.stream('GET',target.copy_with(host=ip),headers={'Host':target.host},
                                 extensions={'sni_hostname':target.host}) as response:
            if response.is_redirect and response.headers.get('location'):
                url = urljoin(url,response.headers['location'])
                continue
            response.raise_for_status()
            body = bytearray()
            async for chunk in response.aiter_bytes(65536):
                body.extend(chunk)
                if len(body)>limit:
                    raise ValueError('來源檔案過大')
            return bytes(body),url
    raise ValueError('來源重新導向過多')


def jpeg_image(raw, max_side=3200):
    with Image.open(io.BytesIO(raw)) as image:
        if image.format == 'JPEG':
            image.draft('RGB',(max_side,max_side))
        if min(image.size)<120 or image.width*image.height>48_000_000:
            raise ValueError('菜單圖片尺寸無效')
        image.thumbnail((max_side,max_side))
        rgb = ImageOps.exif_transpose(image).convert('RGB')
        for quality in (88,75,60):
            stream = io.BytesIO()
            rgb.save(stream,'JPEG',quality=quality,optimize=True)
            if stream.tell() <= 1_800_000:
                return base64.b64encode(stream.getvalue()).decode('ascii')
    raise ValueError('菜單圖片過大')


def selected_images(page, url, source):
    if not page.title or source.title_key.casefold() not in page.title.get_text().casefold():
        raise ValueError('頁面店名無法確認')
    base = urljoin(url,page.base.get('href','')) if page.base else url
    urls = []
    for image in page.select(source.selector):
        src = image.get('data-src') or image.get('data-lazy-src') or image.get('src')
        if src:
            urls.append(urljoin(base,src))
    return list(dict.fromkeys(urls))


async def album(client,urls):
    if not 1 <= len(urls) <= 12:
        raise ValueError('未取得可確認的到店菜單')
    photos = []
    for url in urls:
        for attempt in range(2):
            try:
                content,_ = await public_get(client,url,32_000_000)
                break
            except httpx.TransportError:
                if attempt:
                    raise
        photos.append(await asyncio.to_thread(jpeg_image,content))
    return photos


async def fetch_recipe(client,source):
    content,url = await public_get(client,source.url,4_000_000)
    page = BeautifulSoup(content,'html.parser')
    urls = selected_images(page,url,source)
    return await album(client,urls)


def json_nodes(value):
    if isinstance(value, list):
        for item in value:
            yield from json_nodes(item)
    elif isinstance(value, dict):
        yield value
        yield from json_nodes(value.get('@graph',[]))


def image_urls(value):
    urls = []
    for image in value if isinstance(value,list) else [value]:
        if isinstance(image,dict):
            image = image.get('contentUrl') or image.get('url')
        if isinstance(image,str):
            urls.append(image)
    return urls


def menu_items(menu):
    """Use the merchant's published MenuItem and Offer values verbatim."""
    lines = []
    for key in ('hasMenuItem','hasMenuSection'):
        children = menu.get(key,[])
        for child in children if isinstance(children,list) else [children]:
            if not isinstance(child,dict):
                continue
            if key == 'hasMenuSection':
                lines.extend(menu_items(child))
            elif isinstance(child.get('name'),str):
                line = child['name'].strip()
                offer = child.get('offers')
                if isinstance(offer,dict) and offer.get('priceCurrency')=='TWD':
                    price = str(offer.get('price',''))
                    if price.replace('.','',1).isdigit():
                        line += ' NT$'+price
                lines.append(line)
    return lines


async def official_menu(client, website, name, address):
    """Only persist independently published data belonging to the matching branch."""
    content,url = await public_get(client,website,3_000_000)
    page = BeautifulSoup(content,'html.parser')
    nodes = []
    for script in page.select('script[type="application/ld+json"]'):
        try:
            nodes.extend(json_nodes(json.loads(script.get_text())))
        except (TypeError,ValueError):
            continue
    by_id = {node['@id']:node for node in nodes if isinstance(node.get('@id'),str)}
    for node in nodes:
        street = node.get('address')
        if isinstance(street,dict):
            street = street.get('streetAddress')
        title = node.get('name')
        if not isinstance(street,str) or len(street)<5 or not isinstance(title,str):
            continue
        if compact(street) not in compact(address) or compact(title)!=compact(name):
            continue
        menu = node.get('hasMenu') or node.get('menu')
        refs = menu if isinstance(menu,list) else [menu]
        urls = []
        items = []
        for ref in refs[:12]:
            if isinstance(ref,dict):
                menu_node = by_id.get(str(ref.get('@id')),ref)
            else:
                menu_node = by_id.get(ref,{}) if isinstance(ref,str) else {}
            urls.extend(image_urls(menu_node.get('image')))
            items.extend(menu_items(menu_node))
            if isinstance(ref,str) and urlsplit(ref).path.lower().endswith(('.jpg','.jpeg','.png','.webp')):
                urls.append(ref)
            elif isinstance(ref,str) and not menu_node and urlsplit(urljoin(url,ref)).hostname==urlsplit(url).hostname:
                linked,final = await public_get(client,urljoin(url,ref),3_000_000)
                linked_page = BeautifulSoup(linked,'html.parser')
                for img in linked_page.select('img[alt]'):
                    if img['alt'].strip().lower() in ('menu','菜單','到店菜單','完整菜單','內用菜單'):
                        if img.get('src'):
                            urls.append(urljoin(final,img['src']))
        # Use only photos explicitly attached to this address-matched venue.
        venue_photos = image_urls(node.get('photo'))
        venue_photo = None
        if venue_photos:
            try:
                raw,_ = await public_get(client,urljoin(url,venue_photos[0]),14_000_000)
                venue_photo = await asyncio.to_thread(jpeg_image,raw,850)
            except (ValueError,OSError,httpx.HTTPError,Image.DecompressionBombError):
                pass
        contact = []
        for key,label in (('openingHours','營業時間'),('telephone','電話'),('servesCuisine','料理類型')):
            raw = node.get(key)
            values = raw if isinstance(raw,list) else [raw]
            entries = [v.strip() for v in values if isinstance(v,str) and v.strip()]
            if entries:
                contact.append(label+'：'+'、'.join(entries))
        if urls or items or venue_photo or contact:
            changes = {'name':title,'address':street,'source':'店家官網','source_url':url,
                       'checked':datetime.now(ZoneInfo('Asia/Taipei')).date().isoformat()}
            if urls:
                changes['menu_photos'] = await album(client,list(dict.fromkeys(urljoin(url,u) for u in urls)))
            if items:
                changes['menu'] = '\n'.join(dict.fromkeys(items))[:4000]
            if venue_photo:
                changes['photo'] = venue_photo
            if contact:
                changes.update(visit_info='\n'.join(contact)[:1200],visit_source_url=url)
            geo = node.get('geo')
            if isinstance(geo,dict):
                try:
                    lat,lng = float(geo['latitude']),float(geo['longitude'])
                    if -90<=lat<=90 and -180<=lng<=180:
                        changes['location'] = dict(latitude=lat,longitude=lng,source_url=url)
                except (KeyError,TypeError,ValueError):
                    pass
            rating = node.get('aggregateRating')
            if isinstance(rating,dict) and str(rating.get('bestRating',5)) in ('5','5.0'):
                try:
                    value = float(rating.get('ratingValue'))
                except (ValueError,TypeError):
                    value = None
                if value is not None and 0<=value<=5:
                    changes.update(rating=value,rating_source='店家官網刊載評分')
            return changes,url
    return None


def blog_evidence(post, name, address):
    """Accept a single-venue article only when its address identifies this branch."""
    title = BeautifulSoup(post['title']['rendered'],'html.parser').get_text(strip=True)
    if compact(name) not in compact(title) or re.search(r'懶人包|精選|盤點|\d+家',title):
        return None
    page = BeautifulSoup(post['content']['rendered'],'html.parser')
    lines = [t.strip() for t in page.get_text('\n',strip=True).splitlines() if t.strip()]
    def street(value):
        value = compact(unicodedata.normalize('NFKC',value))
        value = re.sub(r'^.*?[區鄉鎮](?:[\u4e00-\u9fff]{2,4}[里村])?', '',value)
        return re.sub(r'號(?:[0-9一二三四五六七八九十]+樓.*)?$', '號',value)
    target = street(address)
    addresses = [line for line in lines if re.match(r'^(?:店家)?地址\s*[：:]',line)]
    if len(set(addresses)) != 1 or not re.search(r'[路街段巷弄].*\d號$',target):
        return None
    address_line = compact(unicodedata.normalize('NFKC',addresses[0])).split(':',1)[-1]
    if street(address_line) != target:
        return None
    city = re.search(r'([\u4e00-\u9fff]{2}[市縣])',compact(address))
    if city and city[1] not in address_line:
        return None
    district = re.search(r'(?:市|縣)([^市縣區鄉鎮]+[區鄉鎮])',compact(address))
    if district and district[1] not in address_line:
        return None
    items = []
    for line in lines:
        match = re.fullmatch(r'([^：:$｜\d]{2,24}?)\s*[：:｜]?\s*(?:(?:NT\$|\$)\s*(\d{1,4})|(\d{1,4})\s*元)',line,re.I)
        if match and is_meal(match[1]) and not re.search(r'起|均消|平均|外送|折扣|雙人|合菜',line):
            items.append((match[1].strip(),int(match[2] or match[3])))
    images = {}
    pictures = page.select('img')
    alt_count = Counter(img.get('alt','').strip() for img in pictures)
    for img in pictures:
        figure = img.find_parent('figure')
        caption = figure.find('figcaption') if figure else None
        label = caption.get_text(strip=True) if caption else img.get('alt','').strip()
        if not label or label == title or len(label)>70 or (not caption and alt_count[label]>1):
            continue
        src = img.get('data-src') or img.get('data-lazy-src') or img.get('src','')
        url = urljoin(post['link'],src)
        if not src or urlsplit(url).scheme != 'https' or re.search(r'示意|廣告|外送|舊址',label):
            continue
        if re.search(r'菜單|價目表',label):
            images.setdefault('menu',url)
        elif re.search(r'店面外觀|店家外觀|店門口|門面照',label):
            images.setdefault('venue',url)
    # A mixed platform / dine-in article needs a human to attribute each amount.
    if any(re.search(r'外送|Uber\s*Eats|foodpanda',line,re.I) for line in lines):
        items = []
    return items,images


async def supplement_from_blog(client, store, shop_id):
    with store.db() as db:
        row = db.execute('SELECT data,jpeg IS NOT NULL AS has_photo FROM shop_sources WHERE shop_id=?',(shop_id,)).fetchone()
    record = json.loads(row['data'])
    need_price = lowest_price(record.get('menu',''),record.get('price',''),None,None) is None
    if not record.get('address') or not (need_price or not record.get('menu_images') or not row['has_photo']):
        return False
    params = urlencode({'search':record['name'],'per_page':3,'_fields':'title,link,date,content'})
    body,_ = await public_get(client,'https://taiwan17go.com/wp-json/wp/v2/posts?'+params,2_000_000)
    for post in json.loads(body):
        evidence = blog_evidence(post,record['name'],record['address'])
        if not evidence:
            continue
        items,images = evidence
        year = str(datetime.fromisoformat(post['date']).year)
        url = post['link']
        credit = (f'熱血台中・{year} 年食記',url)
        changes = {}
        if need_price and items:
            lines = [f'{dish}（{year} 年食記） NT${price}' for dish,price in dict.fromkeys(items) if price>0]
            menu = '\n'.join(filter(None,[record.get('menu',''),*lines]))
            note = f'{year} 年食記到店餐費（現價待確認）：{url}'
            info = '\n'.join(filter(None,[record.get('visit_info'),note]))
            if lines and len(menu)<=4000 and len(info)<=1200:
                changes['menu'] = menu
                changes['visit_info'] = info
                if not record.get('visit_source_url'):
                    changes['visit_source_url'] = url
        for key,field,needed in [('menu','menu_photos',not record.get('menu_images')),('venue','photo',not row['has_photo'])]:
            if needed and key in images:
                try:
                    raw,_ = await public_get(client,images[key],16_000_000)
                    photo = await asyncio.to_thread(jpeg_image,raw,1800 if key=='menu' else 850)
                    changes[field] = [photo] if key=='menu' else photo
                except (ValueError,OSError,httpx.HTTPError,Image.DecompressionBombError):
                    continue
        if changes:
            save_catalog(store,changes,shop_id,from_source=True,menu_credit=credit,photo_url=url)
            return True
    return False


class MenuCrawler:
    def __init__(self,store):
        self.store = store
        self.lock = asyncio.Lock()

    async def run(self, *, area_id=None, places=(), shop_id=None, include_saved=True, stopped=lambda:False, ai=True):
        result = {'saved':0,'missing':0,'failed':0,'results':[]}
        async with self.lock:
            with self.store.db() as db:
                rows = db.execute('SELECT shop_id,data,l.area_id,l.business_status FROM shop_sources s JOIN local_shops l ON l.id=s.shop_id')
                saved = [(r['shop_id'],json.loads(r['data']),r['area_id'],r['business_status']) for r in rows]
                sources = {row['shop_id']: MenuSource(row['url'],row['label'],row['selector'],row['title_key'])
                           for row in db.execute('SELECT * FROM menu_sources')}
            candidates = []
            place_ids = {}
            work = {}
            if include_saved:
                for sid,record,aid,status in saved:
                    if status == 'closed':
                        continue
                    if (shop_id is None or shop_id==sid) and (area_id is None or area_id==aid):
                        official = record.get('source_url') if record.get('source')=='店家官網' else None
                        work[sid] = (sid,record,official)
            for place in places:
                name,address = place.get('name',''),place.get('address','')
                match = next(((sid,r,status) for sid,r,_,status in saved if same_branch(r,name,address)),None)
                if permanently_closed(place) or (match and match[2] == 'closed'):
                    if match:
                        work.pop(match[0],None)
                    continue
                sid,record = match[:2] if match else (None,place)
                key = sid or (compact(name),compact(address))
                place_ids[key] = place.get('id')
                work[key] = (sid,record,place.get('website') or (work[key][2] if key in work else None))
            async with httpx.AsyncClient(trust_env=False,timeout=12,
                    limits=httpx.Limits(max_keepalive_connections=0),headers={'User-Agent':'FoodFinder/1.0'}) as client:
                for key,(sid,record,website) in work.items():
                    if stopped():
                        break
                    name,address = record['name'],record.get('address','')
                    recipe = sources.get(sid)
                    status = 'missing'
                    try:
                        if recipe and recipe.selector:
                            changes = {'menu_photos':await fetch_recipe(client,recipe)}
                            credit = (recipe.label,recipe.url)
                        else:
                            website = recipe.url if recipe else website
                            found = await official_menu(client,website,name,address) if website else None
                            changes = found[0] if found else {}
                            credit = ('店家官網・到店菜單',found[1]) if found else None
                        if changes and not stopped():
                            if sid is None:
                                changes['area_id'] = area_id
                            photo_url = changes.get('source_url','') if changes.get('photo') else ''
                            if sid is not None and not any(k in changes for k in ('menu','menu_photos','rating')):
                                changes = {k:v for k,v in changes.items() if k in ('photo','location','visit_info','visit_source_url')}
                            sid = save_catalog(self.store,changes,sid,from_source=True,menu_credit=credit,photo_url=photo_url)['id']
                            status = 'saved'
                    except (ValueError,OSError,httpx.HTTPError,Image.DecompressionBombError,HTTPException):
                        status = 'failed'
                    if shop_id is not None and not stopped():
                        try:
                            if await supplement_from_blog(client,self.store,shop_id):
                                status = 'saved'
                        except (ValueError,KeyError,TypeError,OSError,httpx.HTTPError,HTTPException):
                            if status == 'missing':
                                status = 'failed'
                    if sid or place_ids.get(key):
                        candidates.append((sid, None if sid else place_ids[key]))
                    result[status] += 1
                    result['results'].append({'name':name,'status':status})
            if ai and not stopped() and self.store.active_run.get():
                from .enrich import schedule
                result['ai_queued'] = schedule(self.store,candidates,area_id,places,shop_id is not None)
        return result

