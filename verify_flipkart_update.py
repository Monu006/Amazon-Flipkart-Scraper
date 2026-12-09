"""Check that the Flipkart speed-and-backup update is installed correctly. Changes nothing.

Run from the project folder (the one with app_flipkart.py):

    python verify_flipkart_update.py

It also runs the scraper against a FAKE Flipkart (no Chrome, no internet) to prove the new
stopping, batching and backup logic works on your machine.
"""
import random
import sys
import tempfile
from pathlib import Path

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))
results = []


def check(label, ok, detail=""):
    results.append(bool(ok))
    print(("PASS  " if ok else "FAIL  ") + label + (("  -> " + detail) if (detail and not ok) else ""))


def note(text):
    print("NOTE  " + text)


def read(rel):
    p = ROOT / rel
    return p.read_text(encoding="utf-8", errors="ignore") if p.exists() else None


print("Project folder:", ROOT)
print()

# ---- 1. files and markers
markers = {
    "flipkart_reviews/scraper.py": ["products_per_batch", "skip_done_within_hours", "TooManyProblems", "def _hold_seconds"],
    "flipkart_reviews/storage.py": ["idx_hits_pid_fp", "def finished_recently", "idx_pagelog_ts"],
    "flipkart_reviews/exporter.py": ["run_pids", "WHERE pid IN (SELECT pid FROM run_pids)"],
    "flipkart_reviews/browser.py": ["def settled_read", "fast_page_read"],
    "flipkart_reviews/job.py": ["Flipkart Batch", "_on_batch_done", "hold_remaining"],
    "app_flipkart.py": ["Products per batch", "Skip products finished", "Automatic Excel backups"],
}
for rel, words in markers.items():
    src = read(rel)
    if src is None:
        check("file exists: " + rel, False)
        continue
    missing = [w for w in words if w not in src]
    check(rel + " is the new version", not missing, "missing: " + ", ".join(missing))

core = read("flipkart_reviews/core.py")
check("flipkart_reviews/core.py has your html.unescape fix", core is not None and "html.unescape" in core and "import html" in core)

# ---- 2. imports and settings
try:
    from flipkart_reviews.scraper import FlipkartScraper, Settings
    from flipkart_reviews.storage import Storage
    from flipkart_reviews.core import SORTS
    imported = True
except Exception as e:
    imported = False
    check("modules import without errors", False, type(e).__name__ + ": " + str(e)[:150])

if imported:
    d = Settings()
    print()
    print("Default settings:")
    for k in ("max_pages_per_sort", "stop_after_dry_pages", "max_pages_per_hour", "max_pages_per_day", "products_per_batch",
              "batch_pause_minutes", "batch_pause_full_pages", "skip_sorts_when_complete", "stop_recent_by_age",
              "fast_page_read", "skip_done_within_hours", "months"):
        print("   %-26s %s" % (k, getattr(d, k, "(missing: old version)")))
    print()

    # ---- 3. behaviour against a fake Flipkart
    from urllib.parse import parse_qs, urlparse

    def card(pid, i):
        return "\n".join(["4.0", "\u2022", "Title %s %d" % (pid, i), "Review for: Color Blue", "Body %s %d" % (pid, i),
                          "User %s %d" % (pid, i), ", Pune", "Helpful", "Verified Purchase", "\u00b7 3 days ago"])

    class Fake:
        def __init__(self, products):
            self.products, self.calls = products, []

        def page_html(self):
            return ""

        def read_page(self, url):
            q = parse_qs(urlparse(url).query)
            pid, sort, page = q["pid"][0], q["sortOrder"][0], int(q.get("page", ["1"])[0])
            self.calls.append((pid, sort, page))
            claimed = self.products.get(pid, 0)
            cards = [card(pid, i) for i in range((page - 1) * 10, min(claimed, page * 10))]
            return {"cards": cards, "count_line": "%d ratings and %d reviews" % (claimed * 9 + 9, claimed),
                    "title": "Phone %s Reviews: Latest" % pid}

    def link(pid):
        return "https://www.flipkart.com/test-phone/p/itm%012x?pid=%s" % (abs(hash(pid)) % 10 ** 9, pid)

    def scrape(tmp, products, inputs, **over):
        s = Settings(db_path=str(Path(tmp) / "t.db"), output_dir=tmp, debug_dir=str(Path(tmp) / "dbg"),
                     page_delay_min=0, page_delay_max=0, sort_delay_min=0, sort_delay_max=0, product_delay_min=0,
                     product_delay_max=0, max_pages_per_hour=0, batch_pause_minutes=5, months=0)
        for k, v in over.items():
            setattr(s, k, v)
        fake, st, holds = Fake(products), Storage(s.db_path), []
        backups = []
        sc = FlipkartScraper(s, st, fake, sleep=lambda x: holds.append(x), rng=random.Random(1),
                             on_batch_done=lambda b, n, p, partial: backups.append((b, n, len(p), partial)) or Path("x.xlsx"))
        summ = sc.run(inputs)
        st.close()
        return summ, fake, backups, holds

    try:
        with tempfile.TemporaryDirectory() as tmp:
            summ, fake, _, _ = scrape(tmp, {"A1": 3}, [link("A1")])
            check("a 3-review product costs 4 pages (was 16)", len(fake.calls) == 4, "used %d pages" % len(fake.calls))
            check("...and still finds all 3 reviews", summ.new_reviews == 3)
        with tempfile.TemporaryDirectory() as tmp:
            summ, fake, _, _ = scrape(tmp, {"A0": 0}, [link("A0")])
            check("a product with no written reviews costs 1 page (was 12)", len(fake.calls) == 1, "used %d pages" % len(fake.calls))
        with tempfile.TemporaryDirectory() as tmp:
            summ, fake, _, _ = scrape(tmp, {"A1": 3}, [link("A1")], skip_sorts_when_complete=True)
            check("'skip other sorts when complete' reads 1 page", len(fake.calls) == 1)
        with tempfile.TemporaryDirectory() as tmp:
            ids = ["B%d" % i for i in range(1, 8)]
            summ, fake, backups, holds = scrape(tmp, {p: 3 for p in ids}, [link(p) for p in ids], products_per_batch=3,
                                                batch_pause_full_pages=60)
            check("7 products in batches of 3 -> 3 backups named 1_of_3 ... 3_of_3",
                  [(b[0], b[1]) for b in backups] == [(1, 3), (2, 3), (3, 3)], str(backups))
            hold_seconds = sum(1 for x in holds if x == 1)       # the hold is counted down in 1-second waits
            check("a light batch (12 pages of 60) holds 60 s of its 300 s (2 holds = 120 s)", hold_seconds == 120,
                  "held %d s in total" % hold_seconds)
        with tempfile.TemporaryDirectory() as tmp:
            ids = ["C%d" % i for i in range(1, 5)]
            scrape(tmp, {p: 3 for p in ids[:2]}, [link(p) for p in ids[:2]])
            summ, fake, _, _ = scrape(tmp, {p: 3 for p in ids}, [link(p) for p in ids], skip_done_within_hours=24)
            check("resume: products finished earlier are skipped", summ.products_skipped == 2 and summ.products_ok == 2,
                  "skipped %d, scraped %d" % (summ.products_skipped, summ.products_ok))
    except Exception as e:
        check("the fake-Flipkart run completes", False, type(e).__name__ + ": " + str(e)[:200])

# ---- 4. old test files that this update would break
for rel in ("tests/test_flipkart.py",):
    src = read(rel)
    if src is not None:
        note(rel + " is from the first version. Its old expectations (15 pages per product, 25-page cap) may fail; "
                   "that is expected, not a problem with the app.")

print()
bad = results.count(False)
print("RESULT: %d of %d checks passed" % (results.count(True), len(results)))
print("Everything is installed correctly." if not bad else "Fix the FAIL lines above, then run this again.")
sys.exit(1 if bad else 0)
