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
        self.db = sqlite3.connect(self.path)
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.commit()
        self.db.close()

    def insert_reviews(self, asin: str, reviews: list[Review]) -> tuple[int, int]:
        """Returns (newly_added, already_known)."""
        added = 0
        for r in reviews:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO reviews VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    asin, r.review_id, self.marketplace,
                    r.review_date.isoformat() if r.review_date else None,
                    r.review_date_text, r.review_country, r.country_flag,
                    r.username, r.rating, r.title, r.body, r.review_url,
                    int(r.verified), r.helpful_votes, r.variant, _now(),
                ),
            )
            added += cur.rowcount
        self.db.commit()
        return added, len(reviews) - added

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
