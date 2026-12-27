import asyncio
import math
import random
from time import monotonic
import httpx
from .geo import distance

FIELDS = 'id,displayName,location,formattedAddress,types,rating,userRatingCount,priceRange,priceLevel,websiteUri,googleMapsUri,currentOpeningHours,attributions,businessStatus'


class PlacesError(Exception):
    pass


def permanently_closed(place):
    return place.get('business_status') == 'CLOSED_PERMANENTLY'


class Places:
    def __init__(self, settings, store):
        self.settings, self.store = settings, store
        self.client = httpx.AsyncClient(timeout=25)
        self.cache = {}
        self.demo_places = self.make_demo()

    def make_demo(self):
        rng = random.Random(42)
        names = ['巷口小食堂', '日常咖啡', '阿姨的麵店', '木禾便當', '午後甜點室', '小島茶所', '好好吃飯', '慢慢早午餐', '一碗暖湯', '轉角飯糰', '青木食堂', '日日烘焙', '山海拉麵', '米香小館', '好日子咖哩', '白日咖啡']
        categories = ['restaurant', 'cafe', 'restaurant', 'meal_takeaway', 'bakery', 'cafe', 'restaurant', 'restaurant', 'restaurant', 'meal_takeaway', 'restaurant', 'bakery', 'restaurant', 'restaurant', 'restaurant', 'cafe']
        result = []
        for i in range(80):
            angle, radius = rng.random()*math.tau, rng.random()**0.5*1300
            lat = self.settings.default_lat + math.sin(angle)*radius/111195
            lng = self.settings.default_lng + math.cos(angle)*radius/(111195*math.cos(math.radians(lat)))
            result.append(dict(id=f'demo-{i}', name=names[i % len(names)] + (f'・{i//len(names)+1}店' if i >= len(names) else ''), lat=lat, lng=lng, address=f'示範街區 {i+1} 號（虛構店家）', types=[categories[i % len(categories)]], rating=round(rng.uniform(3.5,5),1), reviews=rng.randint(5,1800), open_now=(i % 4 != 0), maps_url='', attributions=[]))
        return result

    def remember(self, places):
        self.prune()
        expiry = monotonic() + self.settings.session_minutes*60
        for place in places:
            self.cache[place['id']] = (expiry, place)
        locations = [(p['id'], p['lat'], p['lng']) for p in places
                     if p.get('lat') is not None and p.get('lng') is not None]
        self.store.index_locations('demo' if self.settings.demo else 'google', locations)

    def prune(self):
        now = monotonic()
        self.cache = {k:v for k,v in self.cache.items() if v[0] > now}

    def cached(self, ids):
        self.prune()
        return [self.cache[p][1] for p in ids if p in self.cache]

    def located_ids(self, region):
        self.prune()
        inside, outside = [], []
        for _, place in self.cache.values():
            lat, lng = place.get('lat'), place.get('lng')
            if lat is None or lng is None:
                continue
            matches = inside if region.contains(lat, lng) else outside
            matches.append(place['id'])
        return inside, outside

    @staticmethod
    def normalize(p):
        loc = p.get('location', {})
        return dict(id=p['id'], name=p.get('displayName', {}).get('text', '未命名店家'), lat=loc.get('latitude'), lng=loc.get('longitude'), address=p.get('formattedAddress',''), types=p.get('types', []), price_range=p.get('priceRange'), price_level=p.get('priceLevel'), website=p.get('websiteUri'), rating=p.get('rating'), reviews=p.get('userRatingCount',0), open_now=p.get('currentOpeningHours',{}).get('openNow'), maps_url=p.get('googleMapsUri',''), attributions=p.get('attributions',[]), business_status=p.get('businessStatus'))

    async def request(self, method, path, fields, body=None, kind=None):
        self.store.record_request(kind or ('nearby' if method == 'POST' else 'details'))
        try:
            response = await self.client.request(method, 'https://places.googleapis.com/v1/' + path, headers={'X-Goog-Api-Key':self.settings.google_places_api_key, 'X-Goog-FieldMask': fields}, json=body)
            if response.is_error:
                # Never forward Google's raw message/URL (may contain credentials).
                raise PlacesError(f'Google API 回應 {response.status_code}；請檢查金鑰、API 啟用狀態、配額與帳單。')
            return response.json()
        except (httpx.RequestError, ValueError) as exc:
            raise PlacesError('Google 連線逾時或回傳格式錯誤；進度已保留，可稍後重試。') from exc

    async def nearby(self, lat, lng, radius, max_results=20):
        if self.settings.demo:
            await asyncio.sleep(0.03)
            found = sorted((p for p in self.demo_places if distance((lat,lng),(p['lat'],p['lng'])) <= radius), key=lambda p: distance((lat,lng),(p['lat'],p['lng'])))[:max_results]
        else:
            data = await self.request('POST','places:searchNearby',','.join('places.'+s for s in FIELDS.split(',')), {'includedTypes':['restaurant','cafe','bakery','meal_takeaway'], 'maxResultCount':max_results, 'languageCode':'zh-TW', 'rankPreference':'DISTANCE', 'locationRestriction':{'circle':{'center':{'latitude':lat,'longitude':lng}, 'radius':radius}}})
            found = [self.normalize(p) for p in data.get('places',[])]
        self.remember(found)
        return found

    async def detail(self, place_id):
        if self.settings.demo:
            found = next((p for p in self.demo_places if p['id']==place_id), None)
            if not found:
                raise PlacesError('示範店家不存在。')
        else:
            from urllib.parse import quote
            found = self.normalize(await self.request('GET','places/'+quote(place_id,safe='')+'?languageCode=zh-TW',FIELDS))
        self.remember([found])
        return found
