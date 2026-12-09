"""Lifetime rating, total ratings and total reviews for Flipkart (offline; a fake Flipkart, no browser).
Run from the project folder:
    python -m unittest discover -s tests -p "test_flipkart_rating.py" -v
"""
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from openpyxl import load_workbook

from flipkart_reviews import core
from flipkart_reviews.core import parse_star_breakdown, rating_from_summary
from flipkart_reviews.exporter import build_frames, export_excel
from flipkart_reviews.scraper import FlipkartScraper, Settings
from flipkart_reviews.storage import Storage

# The lines under "N ratings and M reviews" on the page you ran inspect_rating.py on (Dabur Dant Rakshak). Levels 1-3 and
# the counts for 1-5 are exactly what your printout showed; the levels "4" and "5" follow the same pattern as 1-3.
REAL = ["1,355 ratings and 119 reviews", "1", "\u2605", "101", "2", "\u2605", "35", "3", "\u2605", "122",
        "4", "\u2605", "294", "5", "\u2605", "803", "Most Recent", "Most Helpful", "Positive First", "Negative First"]
COMPLETE = ("https://www.flipkart.com/dabur-dant-rakshak-ayurvedic-paste-flouride-free-complete-family-toothpaste/"
            "product-reviews/itma8e44cddad033?pid=TPSGCRZBF4HTPXXJ&lid=LSTTPSGCRZBF4HTPXXJKFP0FL&aid=overall&certifiedBuyer=false&sortOrder=MOST_RECENT")


def summary_for(counts, total=None):
    """The three-lines-per-level layout of the real page for the given {level: count}."""
    total = total if total is not None else sum(counts.values())
    out = ["{:,} ratings and 90 reviews".format(total)]
    for level in sorted(counts):
        out += [str(level), "\u2605", "{:,}".format(counts[level])]
    return out


class Parsing(unittest.TestCase):
    def test_your_real_page(self):
        b = parse_star_breakdown(REAL)
        self.assertEqual(b, {1: 101, 2: 35, 3: 122, 4: 294, 5: 803})
        self.assertEqual(sum(b.values()), 1355)                                   # adds up to the page's own total
        self.assertEqual(rating_from_summary(REAL, 1355), 4.23)                  # 5728 / 1355
        self.assertEqual(rating_from_summary(REAL), 4.23)                        # also without a stated total

    def test_other_layouts_give_the_same_answer(self):
        want = {1: 101, 2: 35, 3: 122, 4: 294, 5: 803}
        same_line = ["1,355 ratings and 119 reviews", "5 \u2605 803", "4 \u2605 294", "3 \u2605 122", "2 \u2605 35", "1 \u2605 101"]
        no_space = ["x", "5\u2605 803", "4\u2605 294", "3\u2605 122", "2\u2605 35", "1\u2605 101"]
        count_next = ["x", "5 \u2605", "803", "4 \u2605", "294", "3 \u2605", "122", "2 \u2605", "35", "1 \u2605", "101"]
        brackets = ["x", "5", "\u2605", "(803)", "4", "\u2605", "(294)", "3", "\u2605", "(122)", "2", "\u2605", "(35)", "1", "\u2605", "(101)"]
        emoji = ["x", "5", "\u2B50", "803", "4", "\u2B50", "294", "3", "\u2B50", "122", "2", "\u2B50", "35", "1", "\u2B50", "101"]
        for name, lines in (("same line", same_line), ("no space", no_space), ("count on next line", count_next),
                            ("brackets", brackets), ("emoji star", emoji)):
            self.assertEqual(parse_star_breakdown(lines), want, name)
            self.assertEqual(rating_from_summary(lines, 1355), 4.23, name)

    def test_everything_must_be_there_or_the_cell_stays_blank(self):
        self.assertIsNone(rating_from_summary(["1,355 ratings", "1", "\u2605", "101", "2", "\u2605", "35"], 1355))      # levels 3-5 missing
        self.assertIsNone(rating_from_summary(None))
        self.assertIsNone(rating_from_summary([]))
        self.assertIsNone(rating_from_summary(["no stars on this page", "5.0", "Good product"]))
        self.assertIsNone(rating_from_summary(summary_for({1: 0, 2: 0, 3: 0, 4: 0, 5: 0})))                        # no ratings at all
        self.assertEqual(parse_star_breakdown(["1", "\u2605"]), {})                                                  # a count is missing

    def test_a_breakdown_that_does_not_match_the_stated_total_is_not_trusted(self):
        lines = summary_for({1: 101, 2: 35, 3: 122, 4: 294, 5: 803})
        self.assertEqual(rating_from_summary(lines, 1355), 4.23)
        self.assertEqual(rating_from_summary(lines, 1357), 4.23)                   # a difference of 2 is allowed
        self.assertIsNone(rating_from_summary(lines, 1500))                        # a page showing other totals
        self.assertEqual(rating_from_summary(lines, None), 4.23)
        big = summary_for({1: 1000, 2: 1000, 3: 1000, 4: 1000, 5: 1000})
        self.assertEqual(rating_from_summary(big, 5050), 3.0)                      # 1% of a big total is allowed
        self.assertIsNone(rating_from_summary(big, 5200))

    def test_the_arithmetic(self):
        self.assertEqual(rating_from_summary(summary_for({1: 0, 2: 0, 3: 0, 4: 0, 5: 10})), 5.0)
        self.assertEqual(rating_from_summary(summary_for({1: 10, 2: 0, 3: 0, 4: 0, 5: 0})), 1.0)
        self.assertEqual(rating_from_summary(summary_for({1: 1, 2: 1, 3: 1, 4: 1, 5: 1})), 3.0)
        self.assertEqual(rating_from_summary(summary_for({1: 7, 2: 3, 3: 5, 4: 20, 5: 65})),
                         round((7 + 6 + 15 + 80 + 325) / 100, 2))

    def test_review_cards_below_the_summary_do_not_disturb_it(self):
        lines = REAL + ["5.0", "\u2022", "Great", "Review for: Color Blue", "Nice", "Asha", ", Pune", "Helpful", "4 \u2605 in the body"]
        self.assertEqual(parse_star_breakdown(lines), {1: 101, 2: 35, 3: 122, 4: 294, 5: 803})                       # first count per level wins


class PageScript(unittest.TestCase):
    """JS_PAGE run in Node against a stub page (skipped if Node is not installed)."""

    def run_js(self, body_text):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        js = ("const document = {body: {innerText: %s}, title: 'T', querySelectorAll: () => []};\n"
              "const f = %s;\nconsole.log(JSON.stringify(f()));" % (json.dumps(body_text), core.JS_PAGE))
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "a.js"
            p.write_text(js, encoding="utf-8")
            r = subprocess.run([node, str(p)], capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr[:300])
        return json.loads(r.stdout)

    def test_the_lines_under_the_count_line_are_returned(self):
        text = "Ratings & Reviews\nOverall\nRefreshing\n" + "\n".join(REAL) + "\n5.0\n\u2022\nGood"
        out = self.run_js(text)
        self.assertEqual(out["count_line"], "1,355 ratings and 119 reviews")
        self.assertEqual(out["summary_lines"][0], "1,355 ratings and 119 reviews")
        self.assertEqual(len(out["summary_lines"]), 23)                                          # every line from the count line on (23 here)
        self.assertEqual(rating_from_summary(out["summary_lines"], 1355), 4.23)                 # the whole path, JS to Python

    def test_at_most_24_lines_are_returned(self):
        out = self.run_js("1,355 ratings and 119 reviews\n" + "\n".join("line %d" % i for i in range(100)))
        self.assertEqual(len(out["summary_lines"]), 24)

    def test_a_page_without_the_count_line(self):
        out = self.run_js("Something else\nentirely")
        self.assertEqual((out["count_line"], out["summary_lines"], out["cards"]), ("", [], []))

    def test_blank_lines_and_spaces_are_ignored(self):
        out = self.run_js("A\n\n  27,195 ratings and 2,681 reviews  \n  1 \n\u2605\n\n 5 \n")
        self.assertEqual(out["summary_lines"], ["27,195 ratings and 2,681 reviews", "1", "\u2605", "5"])


class FakeFlipkart:
    """Review pages. products[pid] = {"claimed": reviews, "ratings": total ratings, "stars": {level: count} or None,
    "summary": explicit summary_lines (overrides), "title": ...}."""

    def __init__(self, products, no_summary=False, short=None):
        self.products, self.no_summary, self.short = products, no_summary, short or {}
        self.reads = []

    def page_html(self):
        return "<html></html>"

    def resolve_link(self, url):
        pid = parse_qs(urlparse(url).query)["pid"][0].upper()
        kind = self.short.get(pid, "link")
        base = {"final_url": "https://www.flipkart.com/p/p/p?pid=" + pid, "canonical": [], "review_links": [],
                "title": "P Store Online - Buy P Online at Best Price in India | Flipkart.com", "text_len": 3000}
        if kind == "link":
            base["review_links"] = ["https://www.flipkart.com/real-name/product-reviews/itm2190554b82e02?pid=%s&lid&marketplace=FLIPKART" % pid]
        return base

    def read_page(self, url):
        q = parse_qs(urlparse(url).query)
        pid, page = q["pid"][0], int(q.get("page", ["1"])[0])
        self.reads.append((pid, page))
        spec = self.products[pid]
        n = spec["claimed"]
        cards = [self.card(pid, i) for i in range((page - 1) * 10, min(n, page * 10))]
        out = {"cards": cards, "count_line": "{:,} ratings and {:,} reviews".format(spec["ratings"], n),
               "title": spec.get("title", "Product %s Reviews: Latest" % pid)}
        if not self.no_summary:
            out["summary_lines"] = spec.get("summary") or (summary_for(spec["stars"], spec["ratings"]) if spec.get("stars") else [])
        return out

    @staticmethod
    def card(pid, i):
        return "\n".join(["4.0", "\u2022", "Title %s %d" % (pid, i), "Review for: Color Blue", "Body %s %d" % (pid, i),
                          "User %s %d" % (pid, i), ", Pune", "Helpful", "Verified Purchase", "\u00b7 3 days ago"])


def settings(tmp, **kw):
    s = Settings(db_path=str(Path(tmp) / "f.db"), output_dir=str(tmp), debug_dir=str(Path(tmp) / "dbg"),
                 page_delay_min=0, page_delay_max=0, sort_delay_min=0, sort_delay_max=0, resolve_delay_min=0, resolve_delay_max=0,
                 product_delay_min=0, product_delay_max=0, product_delay_per_page=0, max_pages_per_hour=0, products_per_batch=0,
                 batch_pause_minutes=0, batch_pause_full_pages=0, months=0, sorts=["MOST_RECENT", "NEGATIVE_FIRST"])
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def link(pid, n=1):
    return "https://www.flipkart.com/test-product/product-reviews/itm%013x?pid=%s&lid&marketplace=FLIPKART" % (n, pid)


P = {
    "AAA": {"claimed": 3, "ratings": 1355, "stars": {1: 101, 2: 35, 3: 122, 4: 294, 5: 803}},
    "BBB": {"claimed": 2, "ratings": 40, "stars": {1: 5, 2: 5, 3: 10, 4: 10, 5: 10}},
    "CCC": {"claimed": 0, "ratings": 0, "stars": {}},                                     # nothing rated yet
    "DDD": {"claimed": 2, "ratings": 99, "summary": ["99 ratings and 2 reviews", "1", "\u2605", "1"]},   # a summary cut short
    "EEE": {"claimed": 0, "ratings": 12, "stars": {1: 0, 2: 0, 3: 2, 4: 5, 5: 5}},        # ratings but no written reviews
}


class ScrapeAndExport(unittest.TestCase):
    def go(self, tmp, products=None, inputs=None, **kw):
        fake = FakeFlipkart(products or P, **kw)
        s = settings(tmp)
        st = Storage(s.db_path)
        summ = FlipkartScraper(s, st, fake, sleep=lambda x: None).run(inputs or [link(p, i + 1) for i, p in enumerate(P)])
        return summ, st, fake, s

    def test_the_rating_totals_and_reviews_are_stored_per_product(self):
        with tempfile.TemporaryDirectory() as t:
            summ, st, fake, s = self.go(t)
            rows = {r[0]: r[1:] for r in st.db.execute("SELECT pid, avg_rating, total_ratings, total_reviews FROM products")}
            self.assertEqual(rows["AAA"], (4.23, 1355, 3))
            self.assertEqual(rows["BBB"], (3.38, 40, 2))                               # (5+10+30+40+50)/40 = 3.375
            self.assertEqual(rows["CCC"], (None, 0, 0))                                # no ratings: blank, not 0
            self.assertEqual(rows["DDD"], (None, 99, 2))                               # cut-short summary: blank, totals still kept
            self.assertEqual(rows["EEE"][0], round((6 + 20 + 25) / 12, 2))             # a product with ratings but no written reviews
            self.assertEqual((summ.products_ok, summ.products_failed), (5, 0))
            st.close()

    def test_the_excel_files_have_the_three_columns_with_the_right_numbers(self):
        with tempfile.TemporaryDirectory() as t:
            summ, st, fake, s = self.go(t)
            st.close()
            path = export_excel(s.db_path, t, None, 0, path=Path(t) / "out.xlsx")
            wb = load_workbook(path)
            rows = list(wb["Reviews"].iter_rows(values_only=True))
            head = list(rows[0])
            self.assertEqual(head[head.index("Rating") + 1:head.index("Rating") + 4],
                             ["Product lifetime rating", "Total ratings (product)", "Total reviews (product)"])
            by = {}
            for r in rows[1:]:
                d = dict(zip(head, r))
                by.setdefault(d["Product code (PID)"], set()).add((d["Product lifetime rating"], d["Total ratings (product)"],
                                                                     d["Total reviews (product)"]))
            self.assertEqual(by["AAA"], {(4.23, 1355, 3)})                               # the same on every review row of a product
            self.assertEqual(by["BBB"], {(3.38, 40, 2)})
            self.assertEqual(by["DDD"], {(None, 99, 2)})
            self.assertNotIn("CCC", by)                                                  # no written reviews, so no review rows
            prods = list(wb["Products"].iter_rows(values_only=True))
            ph = list(prods[0])
            self.assertEqual(ph[ph.index("Total ratings"):ph.index("Total ratings") + 3],
                             ["Total ratings", "Product lifetime rating", "Reviews claimed by Flipkart"])
            pd_ = {r[ph.index("Product code (PID)")]: r for r in prods[1:]}
            self.assertEqual(pd_["AAA"][ph.index("Product lifetime rating")], 4.23)
            self.assertEqual(pd_["CCC"][ph.index("Product lifetime rating")], None)
            self.assertEqual(pd_["EEE"][ph.index("Total ratings")], 12)                  # a product with no review rows is still listed

    def test_a_review_rating_is_still_its_own_column(self):
        with tempfile.TemporaryDirectory() as t:
            summ, st, fake, s = self.go(t)
            st.close()
            r = build_frames(s.db_path, None, 0)["Reviews"]
            self.assertEqual(set(r["Rating"]), {4.0})                                    # the reviews' own stars
            self.assertEqual(set(r[r["Product code (PID)"] == "AAA"]["Product lifetime rating"]), {4.23})

    def test_pages_without_the_new_data_still_work_and_leave_the_rating_blank(self):
        with tempfile.TemporaryDirectory() as t:
            summ, st, fake, s = self.go(t, no_summary=True)                              # an older fake: no summary_lines at all
            rows = {r[0]: r[1:] for r in st.db.execute("SELECT pid, avg_rating, total_ratings FROM products")}
            self.assertEqual(rows["AAA"], (None, 1355))
            self.assertEqual((summ.products_ok, summ.new_reviews > 0), (5, True))
            st.close()

    def test_a_later_sort_cannot_erase_a_rating_that_was_found(self):
        with tempfile.TemporaryDirectory() as t:
            st = Storage(Path(t) / "x.db")
            st.upsert_product("A", "u", "Name", 100, 10, 4.2)
            st.upsert_product("A", "u2", "", None, None, None)                           # a read that found nothing
            self.assertEqual(st.db.execute("SELECT name, total_ratings, total_reviews, avg_rating, input_url FROM products").fetchone(),
                             ("Name", 100, 10, 4.2, "u2"))
            st.upsert_product("A", "u2", "", 120, 12, 4.4)                               # a newer value replaces it
            self.assertEqual(st.db.execute("SELECT total_ratings, avg_rating FROM products").fetchone(), (120, 4.4))
            st.upsert_product("B", "u", "Other", 5, 1)                                   # the old five-argument call still works
            self.assertEqual(st.db.execute("SELECT avg_rating FROM products WHERE pid='B'").fetchone(), (None,))
            st.close()

    def test_the_second_sort_fills_in_a_rating_the_first_page_could_not_give(self):
        with tempfile.TemporaryDirectory() as t:
            class Flaky(FakeFlipkart):
                def read_page(self, url):
                    out = super().read_page(url)
                    if "sortOrder=MOST_RECENT" in url:                                   # the first sort's summary has not drawn yet
                        out["summary_lines"] = out["summary_lines"][:4]
                    return out
            fake = Flaky({"AAA": P["AAA"]})
            s = settings(t)
            st = Storage(s.db_path)
            FlipkartScraper(s, st, fake, sleep=lambda x: None).run([link("AAA")])
            self.assertEqual(st.db.execute("SELECT avg_rating FROM products").fetchone(), (4.23,))
            st.close()

    def test_a_product_with_no_reviews_link_has_no_generic_name(self):
        with tempfile.TemporaryDirectory() as t:
            short = "https://www.flipkart.com/p/p/p?pid=NOL"
            fake = FakeFlipkart({"NOL": P["AAA"]}, short={"NOL": "nolink"})
            s = settings(t)
            st = Storage(s.db_path)
            summ = FlipkartScraper(s, st, fake, sleep=lambda x: None).run([short])
            self.assertEqual((summ.products_ok, summ.products_no_link, fake.reads), (1, 1, []))
            self.assertEqual(st.db.execute("SELECT name FROM products WHERE pid='NOL'").fetchone(), ("",))
            self.assertNotIn("P Store Online", json.dumps(st.db.execute("SELECT * FROM products").fetchall()))
            st.close()

    def test_short_links_found_by_the_collector_get_their_rating_like_any_other(self):
        with tempfile.TemporaryDirectory() as t:
            fake = FakeFlipkart({"TWN1": P["AAA"]}, short={"TWN1": "link"})
            s = settings(t)
            st = Storage(s.db_path)
            summ = FlipkartScraper(s, st, fake, sleep=lambda x: None).run(["https://www.flipkart.com/p/p/p?pid=TWN1"])
            self.assertEqual(st.db.execute("SELECT avg_rating, total_ratings, total_reviews FROM products").fetchone(), (4.23, 1355, 3))
            st.close()


class OlderDatabases(unittest.TestCase):
    def old_db(self, tmp):
        db = Path(tmp) / "old.db"
        c = sqlite3.connect(db)
        c.executescript("""
        CREATE TABLE reviews(pid TEXT NOT NULL, fp TEXT NOT NULL, rating REAL, title TEXT, variant TEXT, body TEXT, truncated INTEGER,
            name TEXT, city TEXT, verified INTEGER, helpful INTEGER, second_count INTEGER, date_text TEXT, age_days INTEGER, approx_date TEXT,
            sorts TEXT, first_sort TEXT, first_page INTEGER, first_seen TEXT, last_seen TEXT, PRIMARY KEY(pid, fp));
        CREATE TABLE hits(pid TEXT, fp TEXT, sort TEXT, page INTEGER, seen_at TEXT);
        CREATE TABLE products(pid TEXT PRIMARY KEY, input_url TEXT, name TEXT, total_ratings INTEGER, total_reviews INTEGER, last_scraped TEXT);
        CREATE TABLE runlog(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, input TEXT, pid TEXT, status TEXT, new_reviews INTEGER,
            sightings INTEGER, pages INTEGER, message TEXT);
        """)
        c.execute("INSERT INTO products VALUES('OLD1','u','Old product',900,80,'2026-11-01')")
        c.execute("INSERT INTO reviews VALUES('OLD1','f1',5.0,'t','v','b',0,'n','c',1,0,NULL,'3 days ago',3,'2026-11-28','Most Recent','Most Recent',1,'x','x')")
        c.execute("INSERT INTO hits VALUES('OLD1','f1','Most Recent',1,'x')")
        c.commit()
        c.close()
        return db

    def test_the_export_works_on_a_database_that_has_no_rating_column(self):
        with tempfile.TemporaryDirectory() as t:
            db = self.old_db(t)
            frames = build_frames(db, None, 0)                                           # not opened by the new Storage yet
            r = frames["Reviews"]
            self.assertEqual((len(r), r["Product lifetime rating"].isna().all(), int(r["Total ratings (product)"].iloc[0])), (1, True, 900))
            self.assertTrue(frames["Products"]["Product lifetime rating"].isna().all())

    def test_opening_it_adds_the_column_and_keeps_every_old_row(self):
        with tempfile.TemporaryDirectory() as t:
            db = self.old_db(t)
            st = Storage(db)
            cols = [r[1] for r in st.db.execute("PRAGMA table_info(products)")]
            self.assertEqual(cols[-1], "avg_rating")
            self.assertEqual(st.db.execute("SELECT pid, name, total_ratings, avg_rating FROM products").fetchall(), [("OLD1", "Old product", 900, None)])
            self.assertEqual(st.db.execute("SELECT COUNT(*) FROM reviews").fetchone(), (1,))
            st.close()
            st = Storage(db)                                                              # opening it again does nothing more
            self.assertEqual(len([r for r in st.db.execute("PRAGMA table_info(products)") if r[1] == "avg_rating"]), 1)
            st.upsert_product("OLD1", "u", "", None, None, 3.9)
            self.assertEqual(st.db.execute("SELECT avg_rating, name FROM products").fetchone(), (3.9, "Old product"))
            st.close()


if __name__ == "__main__":
    unittest.main(verbosity=1)
