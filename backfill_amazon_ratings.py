"""Fill in the missing average rating, total ratings and total reviews of Amazon products already in your database.

It opens each product's reviews page ONCE (the same page the scraper opens), reads the rating with the parser, and
writes it into the products table. It does not scrape reviews and does not touch the reviews table.

Before you run it:
  1. install amazon_reviews\\rating_fallback.py and run  python apply_rating_patch.py  (the parser must have the edit);
  2. start Chrome with start_chrome.bat and be signed in to amazon.in in it;
  3. do not run the Amazon app at the same time (both write to the same database).

    python backfill_amazon_ratings.py --limit 5          # a trial on the first 5 products that need it
    python backfill_amazon_ratings.py                    # all of them
    python backfill_amazon_ratings.py --again            # also retry products whose page showed no rating last time

What it does:
  * a product is "missing" when any of avg_rating, total_ratings, total_reviews is empty;
  * a value that is already stored is never replaced; only empty ones are filled;
  * a product whose page shows no rating is remembered (table rating_checked) so the next run skips it, unless --again;
  * every page it opens is also counted in the app's page counter, and it waits when the last hour reached --hourly pages
    (default 150, the same as the app), so running it does not push the Amazon app over its budget;
  * a sign-in, verification, robot-check or "automated access" page stops the run at once (nothing is marked);
    sign in / solve it in Chrome and run the same command again to carry on;
  * Ctrl+C stops it safely: everything done so far is already saved.
"""
import argparse
import random
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))

REVIEWS_URL = "https://www.amazon.in/portal/customer-reviews/{asin}/?ie=UTF8&reviewerType=all_reviews&sortBy=recent"
STOP_MESSAGES = {
    "signin": "Amazon sent the page to a sign-in screen. Sign in to amazon.in in this Chrome.",
    "verify": "Amazon asked for a verification (OTP / device check). Complete it in Chrome.",
    "captcha": "Amazon showed a robot check (captcha). Solve it in Chrome.",
    "blocked": "Amazon reported automated access. Wait a while before running this again.",
}
FIXTURE = ('<html><body><div data-hook="cr-filter-info-review-rating-count">784 customer reviews</div>'
           '<span class="aui-primitive" aria-label="4.2 out of 5 stars, 3,483 ratings"></span></body></html>')


# ------------------------------------------------------------------ database
def ensure_tables(con):
    con.execute("CREATE TABLE IF NOT EXISTS rating_checked(asin TEXT PRIMARY KEY, checked_at TEXT, found INTEGER)")
    con.execute("CREATE TABLE IF NOT EXISTS page_log(ts REAL)")
    con.commit()


def count_missing(con):
    return con.execute("SELECT COUNT(*) FROM products WHERE avg_rating IS NULL OR total_ratings IS NULL OR total_reviews IS NULL").fetchone()[0]


def select_asins(con, again=False, limit=0):
    sql = ("SELECT asin FROM products WHERE (avg_rating IS NULL OR total_ratings IS NULL OR total_reviews IS NULL)"
           + ("" if again else " AND asin NOT IN (SELECT asin FROM rating_checked)") + " ORDER BY asin")
    if limit and limit > 0:
        sql += " LIMIT %d" % int(limit)
    return [r[0] for r in con.execute(sql)]


def apply_product(con, asin, product):
    """Fill only the empty fields of this product's row. Returns the names of the fields that were filled."""
    before = con.execute("SELECT avg_rating, total_ratings, total_reviews FROM products WHERE asin=?", (asin,)).fetchone()
    if before is None:
        return []
    con.execute("UPDATE products SET avg_rating=COALESCE(avg_rating, ?), total_ratings=COALESCE(total_ratings, ?), "
                "total_reviews=COALESCE(total_reviews, ?) WHERE asin=?",
                (product.avg_rating, product.total_ratings, product.total_reviews, asin))
    after = con.execute("SELECT avg_rating, total_ratings, total_reviews FROM products WHERE asin=?", (asin,)).fetchone()
    names = ("avg_rating", "total_ratings", "total_reviews")
    return [n for n, b, a in zip(names, before, after) if b is None and a is not None]


def mark_checked(con, asin, found):
    con.execute("INSERT OR REPLACE INTO rating_checked VALUES(?,?,?)", (asin, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), int(bool(found))))


def wait_for_budget(con, cap, clock=time.time, sleep=time.sleep, log=lambda t: None):
    """Wait until fewer than `cap` pages were opened in the last hour (all programs count: the app's page counter is shared)."""
    if not cap:
        return 0.0
    waited = 0.0
    while True:
        now = clock()
        n, oldest = con.execute("SELECT COUNT(*), MIN(ts) FROM page_log WHERE ts>=?", (now - 3600,)).fetchone()
        if n < cap:
            return waited
        wait = max(1.0, (oldest or now) + 3600 - now + 1)
        if waited == 0:
            log("   hourly page budget reached (%d pages in the last hour); waiting about %d min" % (n, int(wait // 60) + 1))
        step = min(wait, 30.0)                                  # in short steps so Ctrl+C responds
        sleep(step)
        waited += step


# ------------------------------------------------------------------ one page
def read_one(page, asin, wait_ms=4500):
    page.goto(REVIEWS_URL.format(asin=asin), wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(wait_ms)
    return page.url, page.content()


def handle_html(con, asin, url, html):
    """Parse one page and save what it shows. Returns (state, filled_names, product)."""
    from amazon_reviews.parser import detect_state, parse_review_page
    state = detect_state(html, url)
    if state in STOP_MESSAGES:
        return state, [], None
    if state == "not_found":
        mark_checked(con, asin, False)
        con.commit()
        return state, [], None
    product = parse_review_page(html).product
    filled = apply_product(con, asin, product)
    mark_checked(con, asin, product.avg_rating is not None)
    con.commit()
    return "ok", filled, product


def describe(product, filled):
    if product is None:
        return "page not found on Amazon.in (marked, not retried unless --again)"
    parts = []
    if product.avg_rating is not None:
        parts.append("rating %s" % product.avg_rating)
    if product.total_ratings is not None:
        parts.append("%s ratings" % format(product.total_ratings, ","))
    if product.total_reviews is not None:
        parts.append("%s reviews" % format(product.total_reviews, ","))
    seen = ", ".join(parts) if parts else "no rating on the page"
    return seen + ("  [filled: %s]" % ", ".join(filled) if filled else "  [nothing new to fill]")


# ------------------------------------------------------------------ the run
def run(con, page, asins, *, pause=(3.0, 6.0), wait_ms=4500, hourly=150, break_every=40, break_secs=(20.0, 40.0),
        sleep=time.sleep, clock=time.time, rng=random, log=print):
    ensure_tables(con)
    s = {"total": len(asins), "processed": 0, "with_rating": 0, "without_rating": 0, "not_found": 0, "errors": 0,
         "filled_fields": 0, "stopped": "", "interrupted": False}
    opened = 0
    try:
        for i, asin in enumerate(asins, start=1):
            if i > 1:
                sleep(rng.uniform(pause[0], max(pause[0], pause[1])))
                if break_every and opened % break_every == 0:
                    log("   (a short break after %d pages)" % opened)
                    sleep(rng.uniform(break_secs[0], max(break_secs[0], break_secs[1])))
            wait_for_budget(con, hourly, clock, sleep, log)
            try:
                url, html = read_one(page, asin, wait_ms)
            except KeyboardInterrupt:
                raise
            except Exception as e:
                s["errors"] += 1
                log("[%d/%d] %s -> could not open the page: %s: %s" % (i, len(asins), asin, type(e).__name__, str(e)[:90]))
                continue
            opened += 1
            con.execute("INSERT INTO page_log VALUES(?)", (clock(),))
            state, filled, product = handle_html(con, asin, url, html)
            if state in STOP_MESSAGES:
                s["stopped"] = STOP_MESSAGES[state]
                log("[%d/%d] %s -> STOPPED: %s" % (i, len(asins), asin, s["stopped"]))
                break
            s["processed"] += 1
            s["filled_fields"] += len(filled)
            if state == "not_found":
                s["not_found"] += 1
            elif product.avg_rating is not None:
                s["with_rating"] += 1
            else:
                s["without_rating"] += 1
            log("[%d/%d] %s -> %s" % (i, len(asins), asin, describe(product, filled)))
    except KeyboardInterrupt:
        s["interrupted"] = True
        log("Stopped by you (Ctrl+C). Everything done so far is saved.")
    finally:
        con.commit()
    return s


def parser_is_patched() -> bool:
    """True when the installed parser reads the new rating markup (checked on a built-in page, nothing is opened)."""
    try:
        from amazon_reviews.parser import parse_review_page
        p = parse_review_page(FIXTURE).product
        return (p.avg_rating, p.total_ratings, p.total_reviews) == (4.2, 3483, 784)
    except Exception:
        return False


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Fill missing Amazon product ratings from each product's reviews page")
    ap.add_argument("--db", default="output/reviews.db", help="the database (default output/reviews.db)")
    ap.add_argument("--limit", type=int, default=0, help="only this many products (0 = all that need it)")
    ap.add_argument("--again", action="store_true", help="also retry products whose page showed no rating before")
    ap.add_argument("--hourly", type=int, default=150, help="most pages in any hour, counting the app's pages (0 = no limit)")
    ap.add_argument("--pause-min", type=float, default=3.0)
    ap.add_argument("--pause-max", type=float, default=6.0)
    ap.add_argument("--cdp", default="http://127.0.0.1:9222")
    args = ap.parse_args(argv)

    db = Path(args.db).expanduser().resolve()
    if not db.exists():
        print("Database not found: %s (looking from %s). Run this from the project folder or use --db." % (db, Path.cwd()))
        return 2
    if not parser_is_patched():
        print("amazon_reviews\\parser.py does not read the new rating markup yet.")
        print("Copy amazon_reviews\\rating_fallback.py into place and run:  python apply_rating_patch.py")
        return 2
    con = sqlite3.connect(str(db))
    try:
        ensure_tables(con)
        cols = {r[1] for r in con.execute("PRAGMA table_info(products)")}
        if not {"avg_rating", "total_ratings", "total_reviews"} <= cols:
            print("The products table has no rating columns: this is not the Amazon database (%s)." % db)
            return 2
        asins = select_asins(con, args.again, args.limit)
        print("Database: %s" % db)
        print("%d product(s) are missing a rating or a total; this run will open %d page(s)%s." % (
            count_missing(con), len(asins), "" if not args.hourly else ", at most %d per hour" % args.hourly), flush=True)
        if not asins:
            print("Nothing to do. (Products whose page showed no rating are skipped; use --again to retry them.)")
            return 0
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            try:
                browser = pw.chromium.connect_over_cdp(args.cdp)
            except Exception:
                print("Could not connect to Chrome at %s. Start it with start_chrome.bat and keep it open." % args.cdp)
                return 1
            if not browser.contexts:
                print("Chrome has no open window to use. Open amazon.in in it, sign in, and run this again.")
                return 1
            page = browser.contexts[0].new_page()
            try:
                s = run(con, page, asins, pause=(args.pause_min, args.pause_max), hourly=args.hourly, log=lambda t: print(t, flush=True))
            finally:
                try:
                    page.close()
                except Exception:
                    pass
        left = count_missing(con)
    finally:
        con.close()
    print()
    print("Pages opened and read : %d of %d" % (s["processed"], s["total"]))
    print("  with a rating       : %d" % s["with_rating"])
    print("  page showed no rating: %d  (left blank, not retried unless --again)" % s["without_rating"])
    print("  page not found      : %d" % s["not_found"])
    print("  could not open      : %d  (tried again next run)" % s["errors"])
    print("Fields filled         : %d" % s["filled_fields"])
    print("Products still missing something: %d" % left)
    if s["stopped"]:
        print("\nSTOPPED: %s\nThen run the same command again to carry on." % s["stopped"])
        return 1
    if s["interrupted"]:
        print("\nStopped early. Run the same command again to carry on.")
        return 0
    print("\nNext: export again from the Amazon app (tick 'Repeat total ratings/reviews on every review row' for the totals).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
