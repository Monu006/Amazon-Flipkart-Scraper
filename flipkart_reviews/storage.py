"""SQLite store for Flipkart reviews.

reviews : one row per UNIQUE review (product + fingerprint). "sorts" lists every sort order
          that has shown this review so far.
hits    : one row per sighting (every time a review is seen in any sort / page). Duplicates are
          scraped and recorded here, but only one row per review is kept in "reviews".
links   : the product address found for a link that carried only a pid (see links.py).
products: one row per product. New: avg_rating, the lifetime rating worked out from the star counts.
          A database made by an earlier version gets the column added automatically when it is opened.
"""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path

from .core import SORT_LABELS, Card

SCHEMA = """
CREATE TABLE IF NOT EXISTS reviews(
    pid TEXT NOT NULL, fp TEXT NOT NULL,
    rating REAL, title TEXT, variant TEXT, body TEXT, truncated INTEGER,
    name TEXT, city TEXT, verified INTEGER, helpful INTEGER, second_count INTEGER,
    date_text TEXT, age_days INTEGER, approx_date TEXT,
    sorts TEXT, first_sort TEXT, first_page INTEGER, first_seen TEXT, last_seen TEXT,
    PRIMARY KEY(pid, fp)
);
CREATE TABLE IF NOT EXISTS hits(pid TEXT, fp TEXT, sort TEXT, page INTEGER, seen_at TEXT);
CREATE TABLE IF NOT EXISTS products(
    pid TEXT PRIMARY KEY, input_url TEXT, name TEXT, total_ratings INTEGER, total_reviews INTEGER,
    last_scraped TEXT, avg_rating REAL
);
CREATE TABLE IF NOT EXISTS runlog(
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, input TEXT, pid TEXT, status TEXT,
    new_reviews INTEGER, sightings INTEGER, pages INTEGER, message TEXT
);
CREATE TABLE IF NOT EXISTS page_log(ts REAL);
CREATE TABLE IF NOT EXISTS links(pid TEXT PRIMARY KEY, slug TEXT, item_id TEXT, resolved_at TEXT);
CREATE INDEX IF NOT EXISTS idx_hits_pid_fp ON hits(pid, fp);
CREATE INDEX IF NOT EXISTS idx_runlog_pid ON runlog(pid, status, ts);
CREATE INDEX IF NOT EXISTS idx_pagelog_ts ON page_log(ts);
"""


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def merge_sorts(existing: str, label: str) -> str:
    have = {s.strip() for s in (existing or "").split(",") if s.strip()}
    have.add(label)
    return ", ".join(s for s in SORT_LABELS if s in have)


def ensure_columns(db) -> None:
    """Add columns that a database made by an earlier version does not have yet. Safe to call any number of times."""
    cols = {r[1] for r in db.execute("PRAGMA table_info(products)")}
    if "avg_rating" not in cols:
        db.execute("ALTER TABLE products ADD COLUMN avg_rating REAL")


class Storage:
    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path))
        self.db.executescript(SCHEMA)
        ensure_columns(self.db)
        # the page counters are only read over the last 24 hours, so older rows are dead weight
        self.db.execute("DELETE FROM page_log WHERE ts < ?", (time.time() - 3 * 86400,))
        self.db.commit()

    def close(self) -> None:
        self.db.commit()
        self.db.close()

    def save_cards(self, pid: str, cards: list[Card], sort_label: str, page: int) -> int:
        """Store a page of cards. Returns how many were NEW unique reviews."""
        now_dt = datetime.now()
        now = now_dt.strftime("%Y-%m-%d %H:%M:%S")
        new = 0
        for c in cards:
            approx = (now_dt.date() - timedelta(days=c.age_days)).isoformat() if c.age_days is not None else None
            cur = self.db.execute(
                "INSERT OR IGNORE INTO reviews VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (pid, c.fp, c.rating, c.title, c.variant, c.body, int(c.truncated), c.name, c.city,
                 int(c.verified), c.helpful, c.second_count, c.date_text, c.age_days, approx,
                 sort_label, sort_label, page, now, now),
            )
            if cur.rowcount == 1:
                new += 1
            else:
                row = self.db.execute("SELECT sorts FROM reviews WHERE pid=? AND fp=?", (pid, c.fp)).fetchone()
                self.db.execute(
                    "UPDATE reviews SET sorts=?, last_seen=?, helpful=MAX(COALESCE(helpful,0), ?) WHERE pid=? AND fp=?",
                    (merge_sorts(row[0], sort_label), now, c.helpful, pid, c.fp),
                )
            self.db.execute("INSERT INTO hits VALUES(?,?,?,?,?)", (pid, c.fp, sort_label, page, now))
        self.db.commit()
        return new

    def upsert_product(self, pid, input_url, name, total_ratings, total_reviews, avg_rating=None) -> None:
        """Add or refresh a product. A value that is None never erases one that is already stored."""
        self.db.execute(
            """INSERT INTO products(pid, input_url, name, total_ratings, total_reviews, last_scraped, avg_rating)
               VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(pid) DO UPDATE SET input_url=excluded.input_url,
                 name=CASE WHEN excluded.name<>'' THEN excluded.name ELSE products.name END,
                 total_ratings=COALESCE(excluded.total_ratings, products.total_ratings),
                 total_reviews=COALESCE(excluded.total_reviews, products.total_reviews),
                 avg_rating=COALESCE(excluded.avg_rating, products.avg_rating),
                 last_scraped=excluded.last_scraped""",
            (pid, input_url, name or "", total_ratings, total_reviews, _now(), avg_rating),
        )
        self.db.commit()

    def count_unique(self, pid: str) -> int:
        return self.db.execute("SELECT COUNT(*) FROM reviews WHERE pid=?", (pid,)).fetchone()[0]

    def get_link(self, pid: str):
        row = self.db.execute("SELECT slug, item_id FROM links WHERE pid=?", (pid,)).fetchone()
        return (row[0], row[1]) if row and row[1] else None

    def save_link(self, pid: str, slug: str, item_id: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO links VALUES(?,?,?,?)", (pid, slug, item_id, _now()))
        self.db.commit()

    def log_run(self, input_, pid, status, new, sightings, pages, message) -> None:
        self.db.execute(
            "INSERT INTO runlog(ts,input,pid,status,new_reviews,sightings,pages,message) VALUES(?,?,?,?,?,?,?,?)",
            (_now(), input_, pid, status, new, sightings, pages, message),
        )
        self.db.commit()

    def finished_recently(self, pid: str, hours: float) -> bool:
        """True if this product finished normally (status 'ok') within the last `hours` hours."""
        if not hours or hours <= 0:
            return False
        cutoff = (datetime.now() - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")
        row = self.db.execute(
            "SELECT 1 FROM runlog WHERE pid=? AND status='ok' AND ts>=? LIMIT 1", (pid, cutoff)).fetchone()
        return row is not None

    # ---- page budget counters (the clock can be injected so the budget logic is testable)
    def record_page(self, ts: float | None = None) -> None:
        self.db.execute("INSERT INTO page_log VALUES(?)", (time.time() if ts is None else ts,))
        self.db.commit()

    def pages_since(self, seconds: float, now: float | None = None) -> int:
        now = time.time() if now is None else now
        return self.db.execute("SELECT COUNT(*) FROM page_log WHERE ts>=?", (now - seconds,)).fetchone()[0]

    def oldest_page_since(self, seconds: float, now: float | None = None):
        now = time.time() if now is None else now
        return self.db.execute("SELECT MIN(ts) FROM page_log WHERE ts>=?", (now - seconds,)).fetchone()[0]
