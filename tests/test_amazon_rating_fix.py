"""Amazon rating fix: the parser fallback, the two-line patch, and the backfill program. Offline: invented page fragments
(modelled on what your inspect_amazon_rating.py printout showed, NOT copies of Amazon's pages) and a fake Chrome.
Run from the project folder:
    python -m unittest discover -s tests -p "test_amazon_rating_fix.py" -v
"""
import contextlib
import io
import random
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import apply_rating_patch as AP
import backfill_amazon_ratings as BF
from amazon_reviews.parser import parse_review_page


def unpatched_parser_text():
    """The project's parser.py with the two patch lines taken out (or as it is, if it is not patched yet)."""
    text = (ROOT / "amazon_reviews" / "parser.py").read_text(encoding="utf-8")
    return text.replace(AP.IMPORT_LINE + "\n", "").replace(AP.CALL_LINES, "")


def page_html(avg="4.2", ratings="3,483", reviews="784", before="", after_label="", with_label=True, review_block=True):
    label = ('<span class="aui-primitive __dChNmAmGoMXsw4" aria-label="%s out of 5 stars, %s ratings"><i></i></span>' % (avg, ratings)
             if with_label else "")
    review = ('<ul><li id="R1" data-hook="review"><span data-hook="review-star-rating"><span class="a-icon-alt">1.0 out of 5 stars</span></span>'
              '<a data-hook="review-title" href="/gp/customer-reviews/R1"><span>Bad!!!</span></a><span class="a-profile-name">Amazon Customer</span>'
              '<span data-hook="review-date">Reviewed in India on 19 November 2026</span>'
              '<span data-hook="review-body"><span>Bad product</span></span></li></ul>') if review_block else ""
    return ('<html><head><title>Amazon.in:Customer reviews: Storia Tender Coconut Water</title></head><body>' + before +
            '<a data-hook="product-link" href="/dp/B0H5RF2HHT">Storia Tender Coconut Water</a>'
            '<div data-hook="cr-filter-info-review-rating-count">%s customer reviews</div>' % reviews + label + after_label + review +
            '<a class="a-link-normal" aria-label="4.3 out of 5 stars, 15,103 ratings">recommended product</a></body></html>')


OLD = ('<html><body><span data-hook="rating-out-of-text">4.3 out of 5</span>'
       '<div data-hook="cr-filter-info-review-rating-count">1,590 total ratings, 100 with reviews</div></body></html>')
NOTHING = "<html><body><p>No ratings yet.</p></body></html>"


def prod(html):
    p = parse_review_page(html).product
    return (p.avg_rating, p.total_ratings, p.total_reviews)


class ParserFallback(unittest.TestCase):
    def test_the_new_layout_gives_all_three_numbers(self):
        self.assertEqual(prod(page_html()), (4.2, 3483, 784))

    def test_the_three_products_you_checked(self):
        self.assertEqual(prod(page_html("3.7", "12", "1").replace("1 customer reviews", "1 customer review")), (3.7, 12, 1))
        self.assertEqual(prod(page_html("4.2", "3,483", "784")), (4.2, 3483, 784))
        self.assertEqual(prod(page_html("4.1", "964", "212")), (4.1, 964, 212))

    def test_singular_forms(self):
        self.assertEqual(prod(page_html("5.0", "1", "1").replace("1 ratings", "1 rating").replace("1 customer reviews", "1 customer review")),
                         (5.0, 1, 1))

    def test_links_to_other_products_are_ignored_even_when_they_come_first(self):
        before = '<a class="a-link-normal" aria-label="4.9 out of 5 stars, 99,999 ratings">sponsored</a>'
        self.assertEqual(prod(page_html(before=before)), (4.2, 3483, 784))

    def test_a_label_inside_a_review_is_ignored(self):
        before = '<div data-hook="review" id="RX"><span aria-label="3.0 out of 5 stars, 50 ratings"></span></div>'
        self.assertEqual(prod(page_html(before=before)), (4.2, 3483, 784))

    def test_the_first_non_link_label_is_the_product(self):
        after = '<span class="aui-primitive" aria-label="2.0 out of 5 stars, 8 ratings"></span>'
        self.assertEqual(prod(page_html(after_label=after)), (4.2, 3483, 784))

    def test_ratings_fewer_than_reviews_is_not_trusted_and_stays_blank(self):
        self.assertEqual(prod(page_html("4.0", "10", "50")), (None, None, 50))                # reviews are still kept

    def test_an_impossible_rating_is_rejected(self):
        for bad in ("7.0", "0.0", "9.9"):
            self.assertEqual(prod(page_html(bad, "100", "5"))[0], None, bad)

    def test_the_old_layout_is_unchanged(self):
        self.assertEqual(prod(OLD), (4.3, 1590, 100))
        both = OLD.replace("</body>", '<span aria-label="2.0 out of 5 stars, 8 ratings"></span></body>')
        self.assertEqual(prod(both), (4.3, 1590, 100))                                        # the older markup wins, nothing is replaced

    def test_a_partly_old_page_gets_only_what_is_missing(self):
        half = ('<html><body><span data-hook="rating-out-of-text">4.3 out of 5</span>'
                '<span aria-label="4.3 out of 5 stars, 2,000 ratings"></span></body></html>')
        self.assertEqual(prod(half), (4.3, 2000, None))

    def test_no_rating_anywhere_stays_blank(self):
        self.assertEqual(prod(NOTHING), (None, None, None))
        self.assertEqual(prod(page_html(with_label=False, reviews="0")), (None, None, 0))

    def test_reviews_and_the_name_are_still_parsed(self):
        pg = parse_review_page(page_html())
        self.assertEqual(pg.product.name, "Storia Tender Coconut Water")
        self.assertEqual(len(pg.reviews), 1)
        r = pg.reviews[0]
        self.assertEqual((r.review_id, r.rating, r.title, r.review_country, r.body), ("R1", 1.0, "Bad!!!", "India", "Bad product"))
        self.assertEqual(str(r.review_date), "2026-11-19")


class PatchScript(unittest.TestCase):
    def project(self, tmp, fallback=True, parser_text=None):
        pkg = Path(tmp) / "amazon_reviews"
        pkg.mkdir()
        (pkg / "__init__.py").write_text('"""x"""', encoding="utf-8")
        (pkg / "parser.py").write_text(parser_text if parser_text is not None else unpatched_parser_text(),
                                       encoding="utf-8")
        if fallback:
            shutil.copy(ROOT / "amazon_reviews" / "rating_fallback.py", pkg / "rating_fallback.py")
        return pkg / "parser.py"

    def run_main(self, args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = AP.main(args)
        return code, buf.getvalue()

    def test_check_then_patch_then_nothing_more_to_do(self):
        with tempfile.TemporaryDirectory() as t:
            p = self.project(t)
            original = p.read_text(encoding="utf-8")
            code, out = self.run_main(["--check", "--parser", str(p)])
            self.assertEqual(code, 1)
            self.assertIn("NOT patched yet", out)
            self.assertEqual(p.read_text(encoding="utf-8"), original)                          # --check changes nothing
            code, out = self.run_main(["--parser", str(p)])
            self.assertEqual(code, 0)
            self.assertIn("Patched", out)
            self.assertEqual(p.with_name("parser.py.bak").read_text(encoding="utf-8"), original)
            text = p.read_text(encoding="utf-8")
            self.assertEqual((text.count(AP.IMPORT_LINE), text.count(AP.CALL_MARK)), (1, 1))
            self.assertLess(text.index(AP.CALL_MARK), text.index(AP.CALL_ANCHOR.strip()))
            compile(text, "parser.py", "exec")
            code, out = self.run_main(["--parser", str(p)])
            self.assertEqual((code, p.read_text(encoding="utf-8")), (0, text))                 # a second run adds nothing
            self.assertIn("already patched", out)
            self.assertEqual(self.run_main(["--check", "--parser", str(p)])[0], 0)

    def test_the_patched_parser_really_reads_the_new_page_in_a_fresh_process(self):
        with tempfile.TemporaryDirectory() as t:
            p = self.project(t)
            self.assertEqual(self.run_main(["--parser", str(p)])[0], 0)
            Path(t, "page.html").write_text(page_html(), encoding="utf-8")
            code = ("from amazon_reviews.parser import parse_review_page; "
                    "p = parse_review_page(open('page.html', encoding='utf-8').read()).product; "
                    "print(p.avg_rating, p.total_ratings, p.total_reviews, p.name)")
            r = subprocess.run([sys.executable, "-c", code], cwd=t, capture_output=True, text=True, timeout=30)
            self.assertEqual(r.stdout.strip(), "4.2 3483 784 Storia Tender Coconut Water", r.stderr[-200:])

    def test_a_changed_parser_is_refused_and_left_alone(self):
        with tempfile.TemporaryDirectory() as t:
            original = unpatched_parser_text()
            for name, text in (("import line gone", original.replace("from bs4 import BeautifulSoup", "import bs4")),
                               ("loop line changed", original.replace("for node in soup.select('[data-hook=\"review\"]'):", "for node in soup.select('li'):")),
                               ("loop line twice", original + "\n    for node in soup.select('[data-hook=\"review\"]'):\n        pass\n")):
                p = self.project(Path(tempfile.mkdtemp(dir=t)), parser_text=text)
                code, out = self.run_main(["--parser", str(p)])
                self.assertEqual(code, 1, name)
                self.assertIn("Do it by hand", out)
                self.assertEqual(p.read_text(encoding="utf-8"), text, name)
                self.assertFalse(p.with_name("parser.py.bak").exists(), name)

    def test_half_a_patch_is_refused(self):
        with tempfile.TemporaryDirectory() as t:
            text = unpatched_parser_text().replace("from bs4 import BeautifulSoup",
                                                                                   "from bs4 import BeautifulSoup\n" + AP.IMPORT_LINE)
            p = self.project(t, parser_text=text)
            code, out = self.run_main(["--parser", str(p)])
            self.assertEqual(code, 1)
            self.assertIn("only half of the edit", out)

    def test_missing_files(self):
        with tempfile.TemporaryDirectory() as t:
            code, out = self.run_main(["--parser", str(Path(t) / "nope" / "parser.py")])
            self.assertEqual(code, 2)
            self.assertIn("File not found", out)
            p = self.project(Path(tempfile.mkdtemp(dir=t)), fallback=False)
            code, out = self.run_main(["--parser", str(p)])
            self.assertEqual(code, 2)
            self.assertIn("rating_fallback.py is missing", out)


# ------------------------------------------------------------------ backfill
SCHEMA = """
CREATE TABLE products(asin TEXT PRIMARY KEY, input_url TEXT, name TEXT, avg_rating REAL, total_ratings INTEGER, total_reviews INTEGER, last_scraped_at TEXT);
CREATE TABLE reviews(asin TEXT, review_id TEXT, rating REAL, PRIMARY KEY(asin, review_id));
CREATE TABLE page_log(ts REAL);
"""


def make_db(tmp, products):
    db = Path(tmp) / "reviews.db"
    con = sqlite3.connect(str(db))
    con.executescript(SCHEMA)
    for asin, avg, tr, rv in products:
        con.execute("INSERT INTO products VALUES(?,?,?,?,?,?,?)", (asin, "u", "Name " + asin, avg, tr, rv, "2026-12-01"))
    con.execute("INSERT INTO reviews VALUES('A','R1',5.0)")
    con.commit()
    return db, con


class FakePage:
    """pages[asin] = (final_url or None, html) or an Exception / 'interrupt'."""

    def __init__(self, pages):
        self.pages, self.url, self._html, self.opened, self.waits = pages, "", "", [], []

    def goto(self, url, **kw):
        asin = url.split("/customer-reviews/")[1].split("/")[0]
        self.opened.append(asin)
        spec = self.pages[asin]
        if spec == "interrupt":
            raise KeyboardInterrupt()
        if isinstance(spec, Exception):
            raise spec
        self.url, self._html = spec[0] or url, spec[1]

    def wait_for_timeout(self, ms):
        self.waits.append(ms)

    def content(self):
        return self._html


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


def run_bf(con, pages, asins, **kw):
    clk = Clock()
    logs = []
    kw.setdefault("pause", (3.0, 6.0))
    kw.setdefault("hourly", 0)
    s = BF.run(con, FakePage(pages), asins, sleep=kw.pop("sleep", clk.sleep), clock=kw.pop("clock", clk.now), rng=random.Random(3),
               log=logs.append, **kw)
    return s, logs, clk


def row(con, asin):
    return con.execute("SELECT avg_rating, total_ratings, total_reviews FROM products WHERE asin=?", (asin,)).fetchone()


class Backfill(unittest.TestCase):
    def test_fills_only_empty_fields_and_never_replaces_stored_values(self):
        with tempfile.TemporaryDirectory() as t:
            db, con = make_db(t, [("A", 4.4, 3156, None), ("B", None, None, None), ("C", None, None, None)])
            pages = {"A": (None, page_html("3.9", "500", "90")), "B": (None, page_html("4.2", "3,483", "784")), "C": (None, NOTHING)}
            s, logs, _ = run_bf(con, pages, ["A", "B", "C"])
            self.assertEqual(row(con, "A"), (4.4, 3156, 90))                                    # the old 4.4 and 3,156 are kept
            self.assertEqual(row(con, "B"), (4.2, 3483, 784))
            self.assertEqual(row(con, "C"), (None, None, None))                                 # the page showed nothing
            self.assertEqual((s["processed"], s["with_rating"], s["without_rating"], s["filled_fields"]), (3, 2, 1, 4))
            self.assertIn("[filled: total_reviews]", logs[0])
            self.assertIn("rating 4.2, 3,483 ratings, 784 reviews  [filled: avg_rating, total_ratings, total_reviews]", logs[1])
            self.assertIn("no rating on the page", logs[2])
            self.assertEqual(con.execute("SELECT asin, found FROM rating_checked ORDER BY asin").fetchall(), [("A", 1), ("B", 1), ("C", 0)])

    def test_the_reviews_table_and_other_columns_are_never_touched(self):
        with tempfile.TemporaryDirectory() as t:
            db, con = make_db(t, [("A", None, None, None)])
            before = (con.execute("SELECT * FROM reviews").fetchall(), con.execute("SELECT name, input_url, last_scraped_at FROM products").fetchall())
            run_bf(con, {"A": (None, page_html())}, ["A"])
            after = (con.execute("SELECT * FROM reviews").fetchall(), con.execute("SELECT name, input_url, last_scraped_at FROM products").fetchall())
            self.assertEqual(before, after)

    def test_which_products_are_picked(self):
        with tempfile.TemporaryDirectory() as t:
            db, con = make_db(t, [("A", 4.0, 10, 5), ("B", None, 10, 5), ("C", 4.0, None, 5), ("D", 4.0, 10, None), ("E", None, None, None)])
            BF.ensure_tables(con)
            self.assertEqual(BF.select_asins(con), ["B", "C", "D", "E"])                         # A is complete
            self.assertEqual(BF.count_missing(con), 4)
            self.assertEqual(BF.select_asins(con, limit=2), ["B", "C"])
            BF.mark_checked(con, "B", False)
            self.assertEqual(BF.select_asins(con), ["C", "D", "E"])                              # checked ones are skipped ...
            self.assertEqual(BF.select_asins(con, again=True), ["B", "C", "D", "E"])             # ... unless --again

    def test_a_second_run_does_only_what_is_left(self):
        with tempfile.TemporaryDirectory() as t:
            db, con = make_db(t, [("A", None, None, None), ("B", None, None, None), ("C", None, None, None)])
            BF.ensure_tables(con)
            pages = {k: (None, page_html()) for k in "ABC"}
            pages["B"] = "interrupt"
            s, logs, _ = run_bf(con, pages, BF.select_asins(con))
            self.assertTrue(s["interrupted"])
            self.assertEqual((row(con, "A"), row(con, "B")), ((4.2, 3483, 784), (None, None, None)))
            pages["B"] = (None, page_html())
            again = BF.select_asins(con)
            self.assertEqual(again, ["B", "C"])
            s2, _, _ = run_bf(con, pages, again)
            self.assertEqual((s2["processed"], row(con, "C")), (2, (4.2, 3483, 784)))

    def test_a_sign_in_or_robot_page_stops_at_once_and_marks_nothing(self):
        cases = {"signin": ("https://www.amazon.in/ap/signin?x=1", "<html></html>"),
                 "verify": ("https://www.amazon.in/ap/cvf/request", "<html></html>"),
                 "captcha": (None, "<html>Enter the characters you see below</html>"),
                 "blocked": (None, "<html>To discuss automated access to Amazon data please contact</html>")}
        for state, spec in cases.items():
            with tempfile.TemporaryDirectory() as t:
                db, con = make_db(t, [("A", None, None, None), ("B", None, None, None), ("C", None, None, None)])
                BF.ensure_tables(con)
                fake = FakePage({"A": (None, page_html()), "B": spec, "C": (None, page_html())})
                clk = Clock()
                s = BF.run(con, fake, ["A", "B", "C"], pause=(0, 0), hourly=0, sleep=clk.sleep, clock=clk.now, rng=random.Random(1), log=lambda x: None)
                self.assertEqual(fake.opened, ["A", "B"], state)                              # C was never opened
                self.assertEqual(s["stopped"], BF.STOP_MESSAGES[state], state)
                self.assertEqual(row(con, "A"), (4.2, 3483, 784))
                self.assertEqual(con.execute("SELECT asin FROM rating_checked").fetchall(), [("A",)], state)      # B is not marked

    def test_not_found_pages_are_marked_and_errors_are_not(self):
        with tempfile.TemporaryDirectory() as t:
            db, con = make_db(t, [("A", None, None, None), ("B", None, None, None), ("C", None, None, None)])
            BF.ensure_tables(con)
            gone = "<html><head><title>Page Not Found</title></head><body>Looking for something?</body></html>"
            pages = {"A": (None, gone), "B": TimeoutError("page did not load"), "C": (None, page_html())}
            s, logs, _ = run_bf(con, pages, ["A", "B", "C"])
            self.assertEqual((s["not_found"], s["errors"], s["processed"]), (1, 1, 2))
            self.assertEqual(con.execute("SELECT asin FROM rating_checked ORDER BY asin").fetchall(), [("A",), ("C",)])
            self.assertTrue(any("could not open the page: TimeoutError" in l for l in logs))
            self.assertEqual(BF.select_asins(con), ["B"])                                          # the one that failed is tried next time

    def test_every_page_is_counted_in_the_apps_page_counter(self):
        with tempfile.TemporaryDirectory() as t:
            db, con = make_db(t, [("A", None, None, None), ("B", None, None, None)])
            BF.ensure_tables(con)
            run_bf(con, {"A": (None, page_html()), "B": TimeoutError("x")}, ["A", "B"])
            self.assertEqual(con.execute("SELECT COUNT(*) FROM page_log").fetchone()[0], 1)         # a page that never opened is not counted

    def test_the_hourly_budget_waits_for_the_oldest_page_to_age_out(self):
        with tempfile.TemporaryDirectory() as t:
            db, con = make_db(t, [("A", None, None, None)])
            BF.ensure_tables(con)
            clk = Clock()
            for i in range(150):                                                                    # 150 pages opened in the last 10 minutes
                con.execute("INSERT INTO page_log VALUES(?)", (clk.t - 600 + i,))
            con.commit()
            logs = []
            sleeps = []
            s = BF.run(con, FakePage({"A": (None, page_html())}), ["A"], hourly=150, pause=(0, 0),
                       sleep=lambda x: (sleeps.append(x), clk.sleep(x)), clock=clk.now, rng=random.Random(1), log=logs.append)
            waited = sum(sleeps)
            self.assertGreaterEqual(waited, 3000)                                                   # about 50 minutes until the oldest ages out
            self.assertLessEqual(max(sleeps), 30.0)                                                 # in short steps, so Ctrl+C works
            self.assertTrue(any("hourly page budget reached" in l for l in logs))
            self.assertEqual(s["processed"], 1)
            self.assertEqual(sum(1 for _ in logs if "hourly page budget" in _), 1)                  # said once, not at every step

    def test_no_wait_below_the_budget_and_none_when_switched_off(self):
        with tempfile.TemporaryDirectory() as t:
            db, con = make_db(t, [])
            BF.ensure_tables(con)
            clk = Clock()
            for i in range(149):
                con.execute("INSERT INTO page_log VALUES(?)", (clk.t - 100,))
            self.assertEqual(BF.wait_for_budget(con, 150, clk.now, clk.sleep), 0.0)
            con.execute("INSERT INTO page_log VALUES(?)", (clk.t - 100,))
            self.assertEqual(BF.wait_for_budget(con, 0, clk.now, clk.sleep), 0.0)

    def test_pauses_between_products_and_a_break_every_so_often(self):
        with tempfile.TemporaryDirectory() as t:
            ids = ["P%d" % i for i in range(7)]
            db, con = make_db(t, [(a, None, None, None) for a in ids])
            BF.ensure_tables(con)
            sleeps = []
            clk = Clock()
            BF.run(con, FakePage({a: (None, page_html()) for a in ids}), ids, pause=(3.0, 6.0), break_every=3, break_secs=(20.0, 40.0),
                   hourly=0, sleep=lambda x: (sleeps.append(x), clk.sleep(x)), clock=clk.now, rng=random.Random(2), log=lambda x: None)
            pauses = [x for x in sleeps if x < 10]
            breaks = [x for x in sleeps if x >= 10]
            self.assertEqual((len(pauses), len(breaks)), (6, 2))                                    # after pages 3 and 6
            self.assertTrue(all(3 <= x <= 6 for x in pauses) and all(20 <= x <= 40 for x in breaks))

    def test_describe(self):
        class P:
            avg_rating, total_ratings, total_reviews = 4.2, 3483, None
        self.assertEqual(BF.describe(P, ["avg_rating"]), "rating 4.2, 3,483 ratings  [filled: avg_rating]")
        self.assertEqual(BF.describe(P, []), "rating 4.2, 3,483 ratings  [nothing new to fill]")
        self.assertIn("not found", BF.describe(None, []))

    def test_the_installed_parser_is_recognised(self):
        self.assertTrue(BF.parser_is_patched())
        with mock.patch.dict(sys.modules, {"amazon_reviews.parser": mock.Mock(parse_review_page=lambda h: mock.Mock(
                product=mock.Mock(avg_rating=None, total_ratings=None, total_reviews=None)))}):
            self.assertFalse(BF.parser_is_patched())                                                 # an unpatched parser is detected


class MainProgram(unittest.TestCase):
    def go(self, argv, browser=None, connect_error=False, patched=True):
        buf = io.StringIO()

        class PW:
            def __enter__(self_):
                class C:
                    def connect_over_cdp(self__, url):
                        if connect_error:
                            raise RuntimeError("ECONNREFUSED")
                        return browser
                return mock.Mock(chromium=C())

            def __exit__(self_, *a):
                return False
        fake = mock.Mock(sync_playwright=lambda: PW())
        with mock.patch.dict(sys.modules, {"playwright": mock.Mock(), "playwright.sync_api": fake}), \
                mock.patch.object(BF, "parser_is_patched", lambda: patched), contextlib.redirect_stdout(buf):
            code = BF.main(argv)
        return code, buf.getvalue()

    def browser_for(self, pages):
        page = FakePage(pages)
        return mock.Mock(contexts=[mock.Mock(new_page=lambda: page)]), page

    def test_database_checks(self):
        with tempfile.TemporaryDirectory() as t:
            code, out = self.go(["--db", str(Path(t) / "none.db")])
            self.assertEqual(code, 2)
            self.assertIn("Database not found", out)
            db, con = make_db(t, [("A", None, None, None)])
            code, out = self.go(["--db", str(db)], patched=False)
            self.assertEqual(code, 2)
            self.assertIn("python apply_rating_patch.py", out)
            other = Path(t) / "other.db"
            c = sqlite3.connect(str(other))
            c.execute("CREATE TABLE products(pid TEXT, avg_rating REAL)")
            c.commit(); c.close()
            code, out = self.go(["--db", str(other)])
            self.assertEqual(code, 2)
            self.assertIn("not the Amazon database", out)

    def test_nothing_to_do(self):
        with tempfile.TemporaryDirectory() as t:
            db, con = make_db(t, [("A", 4.0, 10, 5)])
            code, out = self.go(["--db", str(db)])
            self.assertEqual(code, 0)
            self.assertIn("Nothing to do", out)

    def test_chrome_problems(self):
        with tempfile.TemporaryDirectory() as t:
            db, con = make_db(t, [("A", None, None, None)])
            code, out = self.go(["--db", str(db)], connect_error=True)
            self.assertEqual(code, 1)
            self.assertIn("Start it with start_chrome.bat", out)
            code, out = self.go(["--db", str(db)], browser=mock.Mock(contexts=[]))
            self.assertEqual(code, 1)
            self.assertIn("no open window", out)

    def test_a_full_run_prints_the_summary_and_the_next_step(self):
        with tempfile.TemporaryDirectory() as t:
            db, con = make_db(t, [("A", None, None, None), ("B", 4.0, 10, 5), ("C", None, None, None), ("D", None, None, None)])
            con.close()
            browser, page = self.browser_for({"A": (None, page_html()), "C": (None, NOTHING), "D": (None, page_html("3.7", "12", "1"))})
            code, out = self.go(["--db", str(db), "--pause-min", "0", "--pause-max", "0", "--hourly", "0"], browser=browser)
            self.assertEqual(code, 0)
            self.assertIn("3 product(s) are missing a rating or a total; this run will open 3 page(s).", out)
            self.assertIn("[1/3] A -> rating 4.2, 3,483 ratings, 784 reviews", out)
            self.assertIn("with a rating       : 2", out)
            self.assertIn("page showed no rating: 1", out)
            self.assertIn("Products still missing something: 1", out)                                # C stays blank
            self.assertIn("Next: export again from the Amazon app", out)
            self.assertEqual(page.opened, ["A", "C", "D"])                                           # B is complete and is not opened
            con = sqlite3.connect(str(db))
            self.assertEqual(row(con, "A"), (4.2, 3483, 784))
            code, out = self.go(["--db", str(db), "--pause-min", "0", "--pause-max", "0"], browser=browser)
            self.assertIn("Nothing to do", out)                                                      # C is remembered as checked
            code, out = self.go(["--db", str(db), "--again", "--limit", "5", "--pause-min", "0", "--pause-max", "0", "--hourly", "0"], browser=browser)
            self.assertIn("this run will open 1 page(s)", out)

    def test_a_blocked_page_ends_the_run_with_a_clear_message_and_exit_code_1(self):
        with tempfile.TemporaryDirectory() as t:
            db, con = make_db(t, [("A", None, None, None), ("B", None, None, None)])
            con.close()
            browser, page = self.browser_for({"A": ("https://www.amazon.in/ap/signin", "<html></html>"), "B": (None, page_html())})
            code, out = self.go(["--db", str(db), "--pause-min", "0", "--pause-max", "0", "--hourly", "0"], browser=browser)
            self.assertEqual(code, 1)
            self.assertIn("STOPPED: Amazon sent the page to a sign-in screen", out)
            self.assertIn("run the same command again to carry on", out)
            self.assertEqual(page.opened, ["A"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
