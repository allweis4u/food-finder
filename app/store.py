import json
import sqlite3
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


class Store:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.mode = 'google'      # 示範資料和真實資料的區域分開存，create_app 會改成目前的模式
        self.active_run = ContextVar('crawl_run', default=None)
        with self.db() as db:
            db.executescript('''
              PRAGMA journal_mode=WAL;
              CREATE TABLE IF NOT EXISTS review_settings (
                id INTEGER PRIMARY KEY CHECK(id=1),enabled INTEGER NOT NULL DEFAULT 0,heartbeat INTEGER NOT NULL DEFAULT 0);
              INSERT OR IGNORE INTO review_settings(id,enabled) VALUES(1,1);
              CREATE TABLE IF NOT EXISTS ai_worker (
                id INTEGER PRIMARY KEY CHECK(id=1), state TEXT NOT NULL DEFAULT 'offline',
                search INTEGER NOT NULL DEFAULT 1, batch INTEGER NOT NULL DEFAULT 10);
              INSERT OR IGNORE INTO ai_worker(id) VALUES(1);
              CREATE TABLE IF NOT EXISTS ai_usage (
                month TEXT NOT NULL, kind TEXT NOT NULL, run_id INTEGER);
              CREATE TABLE IF NOT EXISTS ai_tasks (
                id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES crawl_runs(id),
                shop_id INTEGER, place_id TEXT, area_id INTEGER, status TEXT NOT NULL DEFAULT 'pending',
                token TEXT NOT NULL DEFAULT '', created INTEGER NOT NULL, signature TEXT DEFAULT '',
                note TEXT NOT NULL DEFAULT '');
              CREATE INDEX IF NOT EXISTS ai_tasks_shop ON ai_tasks(shop_id,place_id,created);
              CREATE INDEX IF NOT EXISTS ai_tasks_run ON ai_tasks(run_id);
              CREATE TABLE IF NOT EXISTS ai_summary (
                run_id INTEGER PRIMARY KEY REFERENCES crawl_runs(id), note TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS price_reviews (
                shop_id INTEGER PRIMARY KEY REFERENCES local_shops(id) ON DELETE CASCADE,
                fingerprint TEXT NOT NULL,payload TEXT NOT NULL,status TEXT NOT NULL,token TEXT NOT NULL DEFAULT '',
                expires INTEGER NOT NULL DEFAULT 0,reason TEXT NOT NULL DEFAULT '',store_items TEXT NOT NULL DEFAULT '',
                delivery_items TEXT NOT NULL DEFAULT '',run_id INTEGER);
              CREATE TABLE IF NOT EXISTS office (
                id INTEGER PRIMARY KEY CHECK(id=1), address TEXT NOT NULL, lat REAL NOT NULL,
                lng REAL NOT NULL, approximate INTEGER NOT NULL DEFAULT 0);
              CREATE TABLE IF NOT EXISTS crawl_runs (
                id INTEGER PRIMARY KEY,kind TEXT NOT NULL,scope TEXT NOT NULL,
                started TEXT NOT NULL,finished TEXT,status TEXT NOT NULL DEFAULT '執行中',
                found INTEGER NOT NULL DEFAULT 0,calls INTEGER NOT NULL DEFAULT 0,
                missing INTEGER NOT NULL DEFAULT 0,failed INTEGER NOT NULL DEFAULT 0);
              CREATE TABLE IF NOT EXISTS crawl_saved (
                run_id INTEGER NOT NULL REFERENCES crawl_runs(id),shop_id INTEGER NOT NULL,
                name TEXT NOT NULL,PRIMARY KEY(run_id,shop_id));
              CREATE TABLE IF NOT EXISTS shop_photos (
                shop_id INTEGER PRIMARY KEY REFERENCES local_shops(id) ON DELETE CASCADE,
                jpeg BLOB NOT NULL);
              CREATE TABLE IF NOT EXISTS menu_images (
                digest TEXT PRIMARY KEY, jpeg BLOB NOT NULL);
              CREATE TABLE IF NOT EXISTS shop_locations (
                shop_id INTEGER PRIMARY KEY REFERENCES local_shops(id) ON DELETE CASCADE,
                address TEXT NOT NULL, latitude REAL NOT NULL CHECK(latitude BETWEEN -90 AND 90),
                longitude REAL NOT NULL CHECK(longitude BETWEEN -180 AND 180),source_url TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS menu_credits (
                digest TEXT PRIMARY KEY REFERENCES menu_images(digest),label TEXT NOT NULL,url TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS menu_sources (
                shop_id INTEGER PRIMARY KEY REFERENCES local_shops(id) ON DELETE CASCADE,
                url TEXT NOT NULL,label TEXT NOT NULL,selector TEXT NOT NULL,title_key TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS local_shops (
                id INTEGER PRIMARY KEY, area_id INTEGER REFERENCES areas(id) ON DELETE SET NULL,
                name TEXT NOT NULL, address TEXT NOT NULL, price TEXT NOT NULL,
                menu TEXT NOT NULL, rating REAL, rating_source TEXT NOT NULL,
                source TEXT NOT NULL, source_url TEXT NOT NULL, checked TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS shop_sources (
                shop_id INTEGER PRIMARY KEY REFERENCES local_shops(id) ON DELETE CASCADE,
                data TEXT NOT NULL, jpeg BLOB, photo_url TEXT NOT NULL DEFAULT '',
                overrides TEXT NOT NULL DEFAULT '[]');
              CREATE TABLE IF NOT EXISTS shop_versions (
                shop_id INTEGER NOT NULL REFERENCES local_shops(id) ON DELETE CASCADE,
                version INTEGER NOT NULL, data TEXT NOT NULL, jpeg BLOB, photo_url TEXT NOT NULL,
                saved_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                PRIMARY KEY(shop_id,version));
              CREATE TABLE IF NOT EXISTS areas (
                id INTEGER PRIMARY KEY, name TEXT NOT NULL, polygon TEXT NOT NULL,
                mode TEXT NOT NULL, queue TEXT NOT NULL, seen TEXT NOT NULL DEFAULT '[]',
                completed INTEGER NOT NULL DEFAULT 0, saturated INTEGER NOT NULL DEFAULT 0);
              CREATE TABLE IF NOT EXISTS area_places (
                area_id INTEGER NOT NULL REFERENCES areas(id) ON DELETE CASCADE,
                place_id TEXT NOT NULL, PRIMARY KEY(area_id, place_id));
              CREATE TABLE IF NOT EXISTS catalog_area (
                mode TEXT PRIMARY KEY, area_id INTEGER NOT NULL REFERENCES areas(id) ON DELETE CASCADE);
              CREATE TABLE IF NOT EXISTS requests (
                id INTEGER PRIMARY KEY, month TEXT NOT NULL, kind TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS place_labels (
                mode TEXT NOT NULL, place_id TEXT NOT NULL, label TEXT NOT NULL,
                PRIMARY KEY(mode, place_id));
              CREATE TABLE IF NOT EXISTS unknown_places (
                area_id INTEGER NOT NULL REFERENCES areas(id) ON DELETE CASCADE,
                place_id TEXT NOT NULL, PRIMARY KEY(area_id, place_id));
            ''')
            db.execute('BEGIN IMMEDIATE')
            if 'pending' not in {r['name'] for r in db.execute('PRAGMA table_info(shop_sources)')}:
                db.execute("ALTER TABLE shop_sources ADD COLUMN pending TEXT NOT NULL DEFAULT '[]'")
            columns = {r['name'] for r in db.execute('PRAGMA table_info(local_shops)')}
            for field in ('visit_info','visit_source_url','lunch_service','meal_review','solo_items','business_status'):
                if field not in columns:
                    db.execute(f"ALTER TABLE local_shops ADD COLUMN {field} TEXT NOT NULL DEFAULT ''")
            if 'menu_images' not in columns:
                db.execute("ALTER TABLE local_shops ADD COLUMN menu_images TEXT NOT NULL DEFAULT ''")
            if 'delivery_menu' not in columns:
                for field in ('price','menu','rating_source','source','source_url','checked'):
                    db.execute(f"ALTER TABLE local_shops ADD COLUMN delivery_{field} TEXT NOT NULL DEFAULT ''")
                db.execute('ALTER TABLE local_shops ADD COLUMN delivery_rating REAL')
                db.execute("""UPDATE local_shops SET delivery_menu=menu,delivery_price=price,
                    delivery_rating=rating,delivery_rating_source=rating_source,delivery_source=source,
                    delivery_source_url=source_url,delivery_checked=checked,menu='',price='',rating=NULL,
                    rating_source='',source='到店資料待確認',source_url=''
                    WHERE source='Uber Eats 外送菜單' AND price LIKE '外送%'""")
            existing = db.execute('''SELECT * FROM local_shops s WHERE NOT EXISTS
                (SELECT 1 FROM shop_sources WHERE shop_id=s.id)''')
            for row in existing:
                fields = dict(row)
                shop_id = fields.pop('id')
                db.execute('''INSERT INTO shop_sources(shop_id,data,jpeg) VALUES(?,?,
                    (SELECT jpeg FROM shop_photos WHERE shop_id=?))''',
                    (shop_id, json.dumps(fields, ensure_ascii=False), shop_id))
            db.execute('''INSERT INTO shop_versions(shop_id,version,data,jpeg,photo_url)
                SELECT s.shop_id,1,s.data,s.jpeg,s.photo_url FROM shop_sources s
                WHERE NOT EXISTS (SELECT 1 FROM shop_versions v WHERE v.shop_id=s.shop_id)''')

    @contextmanager
    def db(self):
        with sqlite3.connect(self.path, timeout=15) as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys=ON')
            yield db

    def office(self):
        with self.db() as db:
            row = db.execute('SELECT address, lat, lng, approximate FROM office WHERE id=1').fetchone()
        return dict(row) if row else None

    def areas(self, mode):
        with self.db() as db:
            rows = db.execute('SELECT a.*, (SELECT count(*) FROM area_places p WHERE p.area_id=a.id) AS place_count FROM areas a WHERE mode=? ORDER BY id DESC', (mode,)).fetchall()
        return [self.decode(r) for r in rows]

    @staticmethod
    def decode(row):
        data = dict(row)
        for key in ('polygon', 'queue', 'seen'):
            data[key] = json.loads(data[key])
        return data

    def get(self, area_id, mode):
        with self.db() as db:
            row = db.execute('SELECT * FROM areas WHERE id=? AND mode=?', (area_id, mode)).fetchone()
        return self.decode(row) if row else None

    def create(self, name, polygon, queue, mode, inside=()):
        with self.db() as db:
            cur = db.execute('INSERT INTO areas(name,polygon,queue,mode) VALUES(?,?,?,?)', (name, json.dumps(polygon), json.dumps(queue), mode))
            aid = cur.lastrowid
            db.execute('INSERT OR REPLACE INTO catalog_area(mode,area_id) VALUES(?,?)',(mode,aid))
            db.executemany('INSERT INTO area_places VALUES(?,?)', [(aid, pid) for pid in inside])
            return aid

    def checkpoint(self, area_id, queue, seen, completed, saturated, ids):
        with self.db() as db:
            db.executemany('DELETE FROM unknown_places WHERE area_id=? AND place_id=?', [(area_id, p) for p in ids])
            db.executemany('INSERT OR IGNORE INTO area_places VALUES(?,?)', [(area_id, p) for p in ids])
            db.execute('UPDATE areas SET queue=?,seen=?,completed=?,saturated=? WHERE id=?', (json.dumps(queue), json.dumps(seen), completed, saturated, area_id))

    def ids(self, area_id):
        with self.db() as db:
            return [r[0] for r in db.execute('SELECT place_id FROM area_places WHERE area_id=? ORDER BY place_id', (area_id,))]

    def unknown_ids(self, area_id):
        with self.db() as db:
            return [r[0] for r in db.execute('SELECT place_id FROM unknown_places WHERE area_id=?', (area_id,))]

    def labels(self, area_id, mode):
        with self.db() as db:
            rows = db.execute('''SELECT p.place_id, l.label FROM area_places p
                JOIN place_labels l ON l.place_id=p.place_id AND l.mode=?
                WHERE p.area_id=?''', (mode, area_id))
            return dict(rows)

    def set_label(self, area_id, mode, place_id, label):
        with self.db() as db:
            saved = db.execute('SELECT 1 FROM area_places WHERE area_id=? AND place_id=?',
                               (area_id, place_id)).fetchone()
            if not saved:
                return False
            if label:
                db.execute('INSERT OR REPLACE INTO place_labels VALUES(?,?,?)', (mode, place_id, label))
            else:
                db.execute('DELETE FROM place_labels WHERE mode=? AND place_id=?', (mode, place_id))
            return True

    def index_locations(self, mode, locations):
        from .geo import Region
        if not locations:
            return
        with self.db() as db:
            areas = db.execute('SELECT id,polygon FROM areas WHERE mode=?', (mode,)).fetchall()
            for area in areas:
                region = Region(json.loads(area['polygon']))
                inside, outside = [], []
                for pid, lat, lng in locations:
                    rows = inside if region.contains(lat,lng) else outside
                    rows.append((area['id'],pid))
                db.executemany('INSERT OR IGNORE INTO area_places VALUES(?,?)', inside)
                db.executemany('DELETE FROM area_places WHERE area_id=? AND place_id=?', outside)
                db.executemany('DELETE FROM unknown_places WHERE area_id=? AND place_id=?', inside + outside)

    def resolve_place(self, area_id, place_id, inside):
        with self.db() as db:
            db.execute('DELETE FROM unknown_places WHERE area_id=? AND place_id=?', (area_id,place_id))
            if inside:
                db.execute('INSERT OR IGNORE INTO area_places VALUES(?,?)', (area_id,place_id))
            else:
                db.execute('DELETE FROM area_places WHERE area_id=? AND place_id=?', (area_id,place_id))

    def reset(self, area_id, queue):
        with self.db() as db:
            db.execute('DELETE FROM unknown_places WHERE area_id=?', (area_id,))
            db.execute("UPDATE areas SET queue=?,seen='[]',completed=0,saturated=0 WHERE id=?", (json.dumps(queue), area_id))
            db.execute('DELETE FROM area_places WHERE area_id=?', (area_id,))

    def delete(self, area_id):
        with self.db() as db:
            db.execute('DELETE FROM areas WHERE id=?', (area_id,))

    def update_area(self, area_id, name, polygon, queue, inside, outside):
        with self.db() as db:
            db.execute('UPDATE areas SET name=? WHERE id=?', (name, area_id))
            if queue is not None:
                db.execute('INSERT OR REPLACE INTO catalog_area(mode,area_id) SELECT mode,id FROM areas WHERE id=?',(area_id,))
                db.execute("""UPDATE areas SET polygon=?,queue=?,seen='[]',
                            completed=0,saturated=0 WHERE id=?""",
                           (json.dumps(polygon), json.dumps(queue), area_id))
                db.execute('INSERT OR IGNORE INTO unknown_places SELECT * FROM area_places WHERE area_id=?', (area_id,))
                db.executemany('DELETE FROM unknown_places WHERE area_id=? AND place_id=?', [(area_id, pid) for pid in inside + outside])
                db.execute('DELETE FROM area_places WHERE area_id=?', (area_id,))
                db.executemany('INSERT INTO area_places VALUES(?,?)', [(area_id, pid) for pid in inside])

    @staticmethod
    def month():
        return datetime.now(ZoneInfo('Asia/Taipei')).strftime('%Y-%m')

    def record_request(self, kind):
        # Record attempted calls before sending; timeouts can still be billed.
        with self.db() as db:
            db.execute('INSERT INTO requests(month,kind) VALUES(?,?)', (self.month(), kind))
            db.execute('UPDATE crawl_runs SET calls=calls+1 WHERE id=?',(self.active_run.get(),))

    @contextmanager
    def crawl_run(self,kind,scope):
        def now():
            return datetime.now(ZoneInfo('Asia/Taipei')).isoformat(timespec='seconds')
        with self.db() as db:
            rid = db.execute('INSERT INTO crawl_runs(kind,scope,started) VALUES(?,?,?)',
                             (kind,scope,now())).lastrowid
        token = self.active_run.set(rid)
        counts = dict(found=0,missing=0,failed=0,status='完成')
        try:
            yield counts
        except BaseException:
            counts['status'] = '中斷'
            raise
        finally:
            self.active_run.reset(token)
            with self.db() as db:
                db.execute('''UPDATE crawl_runs SET finished=:finished,found=:found,missing=:missing,
                    failed=:failed,status=:status WHERE id=:id''',dict(counts,finished=now(),id=rid))

    def usage(self):
        with self.db() as db:
            rows = db.execute('SELECT kind,count(*) n FROM requests WHERE month=? GROUP BY kind', (self.month(),)).fetchall()
        return {r['kind']: r['n'] for r in rows}
