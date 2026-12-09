"""Check that the Flipkart lifetime-rating update is installed correctly. Changes nothing, needs no Chrome.

Run from the project folder (the one with app_flipkart.py):

    python verify_rating.py

It also scrapes two products from a FAKE Flipkart in a temporary folder, exports them to Excel, and reads the
new columns back, so a PASS means the whole path works on your machine.
"""
import logging
import sqlite3
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))
logging.disable(logging.CRITICAL)
results = []


def check(label, ok, detail=""):
    results.append(bool(ok))
    print(("PASS  " if ok else "FAIL  ") + label + (("  -> " + detail) if (detail and not ok) else ""))


def read(rel):
    p = ROOT / rel
    return p.read_text(encoding="utf-8", errors="ignore") if p.exists() else None


print("Project folder:", ROOT)
print()
markers = {
    "flipkart_reviews/core.py": ["def rating_from_summary", "def parse_star_breakdown", "summary_lines"],
    "flipkart_reviews/storage.py": ["avg_rating", "def ensure_columns", "ALTER TABLE products ADD COLUMN"],
    "flipkart_reviews/scraper.py": ["rating_from_summary(data.get", "class LinkProblem"],
    "flipkart_reviews/exporter.py": ["Product lifetime rating", "Total ratings (product)", "Total reviews (product)"],
    "check_columns.py": ["def inspect_workbook"],
}
for rel, words in markers.items():
    src = read(rel)
    if src is None:
        check("file exists: " + rel, False)
        continue
    missing = [w for w in words if w not in src]
    check(rel + " is the new version", not missing, "missing: " + ", ".join(missing))

ok = True
for module, required in (("core", True), ("links", True), ("storage", True), ("scraper", True), ("exporter", True),
                         ("browser", False), ("collector", False), ("job", False)):
    name = "flipkart_reviews." + module
    if not required and not (ROOT / "flipkart_reviews" / (module + ".py")).exists():
        continue
    try:
        __import__(name)
        check("imports without errors: " + name, True)
    except Exception as e:
        if required:
            ok = False
        hint = "  (an older file in flipkart_reviews\\ : copy the new one from the zip)" if isinstance(e, ImportError) else ""
        check("imports without errors: " + name, False, type(e).__name__ + ": " + str(e)[:140] + hint)

if ok:
    from openpyxl import load_workbook
    from flipkart_reviews.core import rating_from_summary
    from flipkart_reviews.exporter import export_excel
    from flipkart_reviews.scraper import FlipkartScraper, Settings
    from flipkart_reviews.storage import Storage

    REAL = ["1,355 ratings and 119 reviews", "1", "\u2605", "101", "2", "\u2605", "35", "3", "\u2605", "122",
            "4", "\u2605", "294", "5", "\u2605", "803"]
    check("your page's star counts (101, 35, 122, 294, 803 = 1,355 ratings) give a lifetime rating of 4.23",
          rating_from_summary(REAL, 1355) == 4.23, str(rating_from_summary(REAL, 1355)))
    check("a page that shows other totals is not trusted", rating_from_summary(REAL, 2000) is None)

    def card(pid, i):
        return "\n".join(["4.0", "\u2022", "Title %s %d" % (pid, i), "Review for: Color Blue", "Body %s %d" % (pid, i),
                          "User %s %d" % (pid, i), ", Pune", "Helpful", "Verified Purchase", "\u00b7 3 days ago"])

    class Fake:
        def page_html(self):
            return ""

        def read_page(self, url):
            q = parse_qs(urlparse(url).query)
            pid, page = q["pid"][0], int(q.get("page", ["1"])[0])
            n = 3
            summary = REAL if pid == "AAA" else ["60 ratings and 2 reviews", "1", "\u2605", "10", "2", "\u2605", "10", "3", "\u2605", "10",
                                                  "4", "\u2605", "10", "5", "\u2605", "20"]
            return {"cards": [card(pid, i) for i in range((page - 1) * 10, min(n, page * 10))],
                    "count_line": "1,355 ratings and 119 reviews" if pid == "AAA" else "60 ratings and 2 reviews",
                    "title": "Product %s Reviews: Latest" % pid, "summary_lines": summary}

    def link(pid):
        return "https://www.flipkart.com/test-product/product-reviews/itm0123456789ab?pid=%s&lid&marketplace=FLIPKART" % pid

    try:
        with tempfile.TemporaryDirectory() as tmp:
            s = Settings(db_path=str(Path(tmp) / "t.db"), output_dir=tmp, debug_dir=str(Path(tmp) / "dbg"), page_delay_min=0,
                         page_delay_max=0, sort_delay_min=0, sort_delay_max=0, product_delay_min=0, product_delay_max=0,
                         max_pages_per_hour=0, months=0, sorts=["MOST_RECENT"])
            st = Storage(s.db_path)
            summ = FlipkartScraper(s, st, Fake(), sleep=lambda x: None).run([link("AAA"), link("BBB")])
            rows = {r[0]: r[1:] for r in st.db.execute("SELECT pid, avg_rating, total_ratings, total_reviews FROM products")}
            st.close()
            check("2 products scraped from the fake Flipkart", summ.products_ok == 2 and summ.products_failed == 0,
                  "ok %d, failed %d" % (summ.products_ok, summ.products_failed))
            check("the lifetime rating, total ratings and total reviews are stored", rows.get("AAA") == (4.23, 1355, 119) and
                  rows.get("BBB") == (3.33, 60, 2), str(rows))

            out = export_excel(s.db_path, tmp, None, 0, path=Path(tmp) / "x.xlsx")
            wb = load_workbook(out)
            rev = list(wb["Reviews"].iter_rows(values_only=True))
            head = list(rev[0])
            need = ["Product lifetime rating", "Total ratings (product)", "Total reviews (product)"]
            check("the Reviews sheet has the three new columns right after Rating",
                  head[head.index("Rating") + 1:head.index("Rating") + 4] == need, str(head[:8]))
            first = dict(zip(head, rev[1]))
            check("every review row carries its product's numbers", (first["Product lifetime rating"], first["Total ratings (product)"],
                                                                     first["Total reviews (product)"]) in ((4.23, 1355, 119), (3.33, 60, 2)),
                  str((first["Product lifetime rating"], first["Total ratings (product)"], first["Total reviews (product)"])))
            prod = list(wb["Products"].iter_rows(values_only=True))
            check("the Products sheet has 'Product lifetime rating'", "Product lifetime rating" in prod[0], str(prod[0]))

        with tempfile.TemporaryDirectory() as tmp:                     # a database made by an earlier version
            db = Path(tmp) / "old.db"
            c = sqlite3.connect(db)
            c.execute("CREATE TABLE products(pid TEXT PRIMARY KEY, input_url TEXT, name TEXT, total_ratings INTEGER, "
                      "total_reviews INTEGER, last_scraped TEXT)")
            c.execute("INSERT INTO products VALUES('OLD','u','Old product',900,80,'2026-11-01')")
            c.commit()
            c.close()
            st = Storage(db)
            row = st.db.execute("SELECT name, total_ratings, avg_rating FROM products").fetchone()
            st.close()
            check("a database from before this update gets the new column and keeps its rows", row == ("Old product", 900, None), str(row))
    except Exception as e:
        check("the fake-Flipkart run completes", False, type(e).__name__ + ": " + str(e)[:200])

print()
bad = results.count(False)
print("RESULT: %d of %d checks passed" % (results.count(True), len(results)))
print("Everything is installed correctly." if not bad else "Fix the FAIL lines above, then run this again.")
sys.exit(1 if bad else 0)
