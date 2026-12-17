"""SQLite store: checkpointing, de-duplication, rate-limit counters and run log."""  
from __future__ import annotations  
import sqlite3  
import time  
from dataclasses import dataclass  
from datetime import datetime  
from pathlib import Path  
from .parser import ProductInfo, Review  
SCHEMA = """  
CREATE TABLE IF NOT EXISTS reviews(  
    asin TEXT NOT NULL, review_id TEXT NOT NULL, marketplace TEXT,  
    review_date TEXT, review_date_text TEXT, review_country TEXT, country_flag TEXT,  
    username TEXT, rating REAL, title TEXT, body TEXT, review_url TEXT,  
    verified INTEGER, helpful_votes INTEGER, variant TEXT, scraped_at TEXT,  
    PRIMARY KEY(asin, review_id)  
);  
CREATE TABLE IF NOT EXISTS products(  
    asin TEXT PRIMARY KEY, input_url TEXT, name TEXT, avg_rating REAL,  
    total_ratings INTEGER, total_reviews INTEGER, last_scraped_at TEXT  
);  
CREATE TABLE IF NOT EXISTS progress(  
    asin TEXT PRIMARY KEY, last_page INTEGER, complete INTEGER, updated_at TEXT  
);  
CREATE TABLE IF NOT EXISTS runlog(  
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, input TEXT, asin TEXT,  
    status TEXT, reviews_added INTEGER, pages INTEGER, message TEXT  
);  
CREATE TABLE IF NOT EXISTS page_log(ts REAL);  
CREATE TABLE IF NOT EXISTS slice_progress(  
    asin TEXT NOT NULL, slice_key TEXT NOT NULL, scope_key TEXT NOT NULL,  
    last_page INTEGER NOT NULL DEFAULT 0, complete INTEGER NOT NULL DEFAULT 0,  
    updated_at TEXT, PRIMARY KEY(asin, slice_key, scope_key)  
);  
CREATE TABLE IF NOT EXISTS sku_origin(
    asin TEXT PRIMARY KEY, initially_empty INTEGER NOT NULL, first_seen_at TEXT
);
CREATE TABLE IF NOT EXISTS slice_reviews(  
    asin TEXT NOT NULL, slice_key TEXT NOT NULL, scope_key TEXT NOT NULL,  
    review_id TEXT NOT NULL, PRIMARY KEY(asin, slice_key, scope_key, review_id)  
);  
"""  
@dataclass  
class Progress:  
    last_page: int  
    complete: bool  
def _now() -> str:  
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")  
class Storage:  
    def __init__(self, path: str | Path, marketplace: str = "Amazon.in"):  
        self.path = str(path)  
        if self.path != ":memory:":  
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)  
        self.marketplace = marketplace  
        existing_db = self.path != ":memory:" and Path(self.path).exists() and Path(self.path).stat().st_size > 0  
        self.db = sqlite3.connect(self.path)  
        if existing_db and not self.db.execute(  
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='slice_progress'"  
        ).fetchone():  
            # SQLite's backup API includes committed WAL content and doesn't  
            # disturb the existing data. Keep one pre-upgrade copy beside it.  
            backup = Path(self.path).with_name(Path(self.path).name + ".before-slices.bak")  
            if not backup.exists():  
                with sqlite3.connect(str(backup)) as destination:  
                    self.db.backup(destination)  
        self.db.executescript(SCHEMA)  
        self._migrate()  
    def _migrate(self) -> None:  
        """Idempotent additive migration; keep all legacy progress and ~6k review rows.  
        Old installations can lack columns even when CREATE IF NOT EXISTS succeeds.  
        Our new slice tables are independent of the legacy product-level progress.  
        """  
        required = {  
            "reviews": {"marketplace": "TEXT", "review_date": "TEXT", "review_date_text": "TEXT",  
                        "review_country": "TEXT", "country_flag": "TEXT", "username": "TEXT",  
                        "rating": "REAL", "title": "TEXT", "body": "TEXT", "review_url": "TEXT",  
                        "verified": "INTEGER", "helpful_votes": "INTEGER", "variant": "TEXT", "scraped_at": "TEXT"},  
            "products": {"input_url": "TEXT", "name": "TEXT", "avg_rating": "REAL",  
                         "total_ratings": "INTEGER", "total_reviews": "INTEGER", "last_scraped_at": "TEXT"},  
            "progress": {"last_page": "INTEGER", "complete": "INTEGER", "updated_at": "TEXT"},  
        }  
        with self.db:  
            sp_cols = {r[1] for r in self.db.execute("PRAGMA table_info(slice_progress)")}
            for column, sqltype in (("matching_reviews", "INTEGER"), ("finish_reason", "TEXT")):
                if column not in sp_cols:
                    self.db.execute(f"ALTER TABLE slice_progress ADD COLUMN {column} {sqltype}")
            for table, columns in required.items():  
                existing = {r[1] for r in self.db.execute(f"PRAGMA table_info({table})")}  
                for name, sqltype in columns.items():  
                    if name not in existing:  
                        self.db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {sqltype}")  
    def close(self) -> None:  
        self.db.commit()  
        self.db.close()  
    def insert_reviews(self, asin: str, reviews: list[Review]) -> tuple[int, int]:  
        """Returns (newly_added, already_known)."""  
        added = 0  
        for r in reviews:  
            cur = self.db.execute(  
                """INSERT OR IGNORE INTO reviews(  
                   asin,review_id,marketplace,review_date,review_date_text,review_country,  
                   country_flag,username,rating,title,body,review_url,verified,helpful_votes,  
                   variant,scraped_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",  
                (  
                    asin, r.review_id, self.marketplace,  
                    r.review_date.isoformat() if r.review_date else None,  
                    r.review_date_text, r.review_country, r.country_flag,  
                    r.username, r.rating, r.title, r.body, r.review_url,  
                    int(r.verified), r.helpful_votes, r.variant, _now(),  
                ),  
            )  
            added += cur.rowcount
            if cur.rowcount == 0 and r.variant:
                self.db.execute("""UPDATE reviews SET variant=?
                    WHERE asin=? AND review_id=? AND (variant IS NULL OR TRIM(variant)='')""",
                    (r.variant, asin, r.review_id))
        self.db.commit()  
        return added, len(reviews) - added  
    def insert_slice_reviews(self, asin: str, slice_key: str, scope_key: str,  
                             reviews: list[Review]) -> tuple[int, int]:  
        """Atomically save globally unique reviews and slice membership.  
        'Known' here means seen in THIS slice, not just in other star/media lists.  
        This is essential for a reliable per-slice caught-up decision.  
        """  
        added = known_in_slice = 0  
        with self.db:  
            for r in reviews:  
                seen = self.db.execute(  
                    "INSERT OR IGNORE INTO slice_reviews VALUES(?,?,?,?)",  
                    (asin, slice_key, scope_key, r.review_id),  
                ).rowcount  
                known_in_slice += (1 - seen)  
                added += self.db.execute(  
                    """INSERT OR IGNORE INTO reviews(  
                        asin,review_id,marketplace,review_date,review_date_text,review_country,  
                        country_flag,username,rating,title,body,review_url,verified,helpful_votes,  
                        variant,scraped_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",  
                    (asin, r.review_id, self.marketplace,  
                     r.review_date.isoformat() if r.review_date else None,  
                     r.review_date_text, r.review_country, r.country_flag, r.username,  
                     r.rating, r.title, r.body, r.review_url, int(r.verified),  
                     r.helpful_votes, r.variant, _now()),  
                ).rowcount
                if r.variant:
                    self.db.execute("""UPDATE reviews SET variant=?
                        WHERE asin=? AND review_id=? AND (variant IS NULL OR TRIM(variant)='')""",
                        (r.variant, asin, r.review_id))
        return added, known_in_slice  
    def get_slice_progress(self, asin: str, slice_key: str, scope_key: str) -> Progress | None:  
        row = self.db.execute(  
            "SELECT last_page, complete FROM slice_progress WHERE asin=? AND slice_key=? AND scope_key=?",  
            (asin, slice_key, scope_key),  
        ).fetchone()  
        return Progress(row[0], bool(row[1])) if row else None  
    def count_slice_reviews(self, asin: str, slice_key: str, scope_key: str) -> int:  
        return self.db.execute(  
            "SELECT COUNT(*) FROM slice_reviews WHERE asin=? AND slice_key=? AND scope_key=?",  
            (asin, slice_key, scope_key),  
        ).fetchone()[0]  
    def set_slice_progress(self, asin: str, slice_key: str, scope_key: str,  
                           last_page: int, complete: bool, reason: str = "") -> None:  
        self.db.execute(  
            """INSERT INTO slice_progress(asin,slice_key,scope_key,last_page,complete,updated_at,finish_reason)
               VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(asin,slice_key,scope_key) DO UPDATE SET
                last_page=excluded.last_page, complete=excluded.complete,
                updated_at=excluded.updated_at,
                finish_reason=CASE WHEN excluded.finish_reason<>'' THEN excluded.finish_reason
                                   ELSE slice_progress.finish_reason END""",
            (asin, slice_key, scope_key, last_page, int(complete), _now(), reason),  
        )  
        self.db.commit()  
    def was_new_sku(self, asin: str) -> bool:
        """Freeze first-attempt eligibility before the first review is inserted.

        This makes the cap survive a stopped or resumed run, while preserving the
        legacy max_reviews_per_product rule for SKUs already in the database.
        """
        row = self.db.execute("SELECT initially_empty FROM sku_origin WHERE asin=?", (asin,)).fetchone()
        if row is None:
            was_empty = self.count_reviews(asin) == 0
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO sku_origin VALUES(?,?,?)",
                                (asin, int(was_empty), _now()))
            return was_empty
        return bool(row[0])

    def set_slice_listing(self, asin: str, slice_key: str, scope_key: str,
                          matching_reviews: int | None) -> None:
        if matching_reviews is not None:
            with self.db:
                self.db.execute("""UPDATE slice_progress SET matching_reviews=?
                    WHERE asin=? AND slice_key=? AND scope_key=?""",
                    (matching_reviews, asin, slice_key, scope_key))

    def count_reviews(self, asin: str) -> int:  
        return self.db.execute("SELECT COUNT(*) FROM reviews WHERE asin=?", (asin,)).fetchone()[0]  
    def upsert_product(self, asin: str, input_url: str, info: ProductInfo) -> None:  
        self.db.execute(  
            """INSERT INTO products(asin,input_url,name,avg_rating,total_ratings,total_reviews,last_scraped_at)  
               VALUES(?,?,?,?,?,?,?)  
               ON CONFLICT(asin) DO UPDATE SET  
                 input_url=excluded.input_url,  
                 name=CASE WHEN excluded.name<>'' THEN excluded.name ELSE products.name END,  
                 avg_rating=COALESCE(excluded.avg_rating, products.avg_rating),  
                 total_ratings=COALESCE(excluded.total_ratings, products.total_ratings),  
                 total_reviews=COALESCE(excluded.total_reviews, products.total_reviews),  
                 last_scraped_at=excluded.last_scraped_at""",  
            (asin, input_url, info.name, info.avg_rating, info.total_ratings,  
             info.total_reviews, _now()),  
        )  
        self.db.commit()  
    def get_progress(self, asin: str) -> Progress | None:  
        row = self.db.execute(  
            "SELECT last_page, complete FROM progress WHERE asin=?", (asin,)  
        ).fetchone()  
        return Progress(row[0], bool(row[1])) if row else None  
    def set_progress(self, asin: str, last_page: int, complete: bool) -> None:  
        self.db.execute(  
            "INSERT OR REPLACE INTO progress VALUES(?,?,?,?)",  
            (asin, last_page, int(complete), _now()),  
        )  
        self.db.commit()  
    def log_run(self, input_: str, asin: str, status: str, added: int, pages: int, message: str) -> None:  
        self.db.execute(  
            "INSERT INTO runlog(ts,input,asin,status,reviews_added,pages,message) VALUES(?,?,?,?,?,?,?)",  
            (_now(), input_, asin, status, added, pages, message),  
        )  
        self.db.commit()  
    def record_page(self) -> None:  
        self.db.execute("INSERT INTO page_log VALUES(?)", (time.time(),))  
        self.db.commit()  
    def pages_since(self, seconds: float, now: float | None = None) -> int:  
        now = time.time() if now is None else now  
        return self.db.execute("SELECT COUNT(*) FROM page_log WHERE ts>=?", (now - seconds,)).fetchone()[0]  
    def oldest_page_since(self, seconds: float, now: float | None = None) -> float | None:  
        now = time.time() if now is None else now  
        return self.db.execute("SELECT MIN(ts) FROM page_log WHERE ts>=?", (now - seconds,)).fetchone()[0]