"""Local metric projection for compact neighbourhoods (not global GIS)."""
import math
from shapely.geometry import Point, Polygon

EARTH = 6371008.8


def distance(a, b):
    lat1, lat2 = math.radians(a[0]), math.radians(b[0])
    dlat, dlng = lat2 - lat1, math.radians(b[1] - a[1])
    h = math.sin(dlat / 2)**2 + math.cos(lat1)*math.cos(lat2)*math.sin(dlng / 2)**2
    return 2 * EARTH * math.asin(math.sqrt(min(1, h)))


class Region:
    # Public coordinates consistently use [latitude, longitude].
    def __init__(self, vertices):
        self.lat = sum(p[0] for p in vertices) / len(vertices)
        self.lng = sum(p[1] for p in vertices) / len(vertices)
        self.sx = EARTH * math.pi / 180 * math.cos(math.radians(self.lat))
        self.sy = EARTH * math.pi / 180
        self.polygon = Polygon([self.xy(*p) for p in vertices])
        if not self.polygon.is_valid or self.polygon.area < 100:
            raise ValueError('範圍需為不交叉的多邊形，面積至少 100 平方公尺。')
        if self.polygon.area > 25_000_000 or max(self.polygon.bounds[2]-self.polygon.bounds[0], self.polygon.bounds[3]-self.polygon.bounds[1]) > 15000:
            raise ValueError('單一區域限 25 平方公里，長寬各不超過 15 公里。')

    def xy(self, lat, lng):
        return (lng - self.lng) * self.sx, (lat - self.lat) * self.sy

    def ll(self, x, y):
        return [self.lat + y / self.sy, self.lng + x / self.sx]

    def contains(self, lat, lng):
        return self.polygon.covers(Point(*self.xy(lat, lng)))

    def intersects(self, cell):
        return self.polygon.distance(Point(*self.xy(cell['lat'], cell['lng']))) <= cell['radius']

    def grid(self, radius=800):
        x0, y0, x1, y1 = self.polygon.bounds
        dx, dy = math.sqrt(3) * radius, 1.5 * radius
        cells = []
        row = 0
        y = y0 - radius
        while y <= y1 + radius:
            x = x0 - radius + (row % 2) * dx / 2
            while x <= x1 + radius:
                lat, lng = self.ll(x, y)
                cell = dict(lat=lat, lng=lng, radius=radius)
                if self.intersects(cell):
                    cells.append(cell)
                x += dx
            y += dy
            row += 1
        return cells

    def subdivide(self, cell):
        # Four overlapping disks cover the parent's bounding square. At the
        # minimum radius a saturated cell remains explicitly unresolved.
        r = cell['radius']
        if r <= 60:
            return []
        x, y = self.xy(cell['lat'], cell['lng'])
        result = []
        for sx, sy in [(-1,-1), (1,-1), (-1,1), (1,1)]:
            lat, lng = self.ll(x + sx*r/2, y + sy*r/2)
            child = dict(lat=lat, lng=lng, radius=max(60, r / math.sqrt(2)))
            if self.intersects(child):
                result.append(child)
        return result
