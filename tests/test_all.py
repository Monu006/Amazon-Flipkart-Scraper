import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from openpyxl import load_workbook

from amazon_reviews.config import Config, load_config
from amazon_reviews.exporter import export_excel
from amazon_reviews.pacing import DailyLimitReached, Pacer
from amazon_reviews.parser import detect_state, parse_review_date, parse_review_page
from amazon_reviews.scraper import Scraper
from amazon_reviews.storage import Storage
from amazon_reviews.urls import parse_input, review_page_url
from helpers import CAPTCHA, SIGNIN, FakeSession, page_html, review_html


def make_cfg(tmp, **kw):
    cfg = Config(db_path=str(Path(tmp) / "r.db"), output_dir=str(tmp), debug_dir=str(Path(tmp) / "dbg"),
                 page_delay_min=0, page_delay_max=0, product_delay_min=0, product_delay_max=0,
                 long_break_every_pages=0)
    for k, v in kw.items():
        setattr(cfg, k, v)
    return cfg


def make_scraper(cfg, session):
    st = Storage(cfg.db_path)
    return Scraper(cfg, st, session, Pacer(cfg, st, sleep=lambda s: None)), st


class UrlTests(unittest.TestCase):
    def test_variants(self):
        for raw in ["https://www.amazon.in/Dabur-Honey/dp/B07ABC1234/ref=sr_1_1?crid=1",
                    "https://www.amazon.in/gp/product/b07abc1234",
                    "amazon.in/product-reviews/B07ABC1234/?pageNumber=2",
                    "B07ABC1234"]:
            p = parse_input(raw)
            self.assertEqual((p.kind, p.asin), ("asin", "B07ABC1234"), raw)

    def test_short_and_errors(self):
        self.assertEqual(parse_input("https://amzn.in/d/abc123x").kind, "short")
        self.assertEqual(parse_input("https://www.amazon.com/dp/B07ABC1234").kind, "error")
        self.assertEqual(parse_input("https://www.amazon.in/").kind, "error")
        self.assertEqual(parse_input("").kind, "error")

    def test_review_url(self):
        u = review_page_url(Config(), "B07ABC1234", 3)
        self.assertIn("/product-reviews/B07ABC1234/", u)
        self.assertIn("pageNumber=3", u)
        self.assertIn("sortBy=recent", u)


class ParserTests(unittest.TestCase):
    def setUp(self):
        self.html = page_html([
            review_html("R1", stars="5.0", title="Great", user="Asha"),
            review_html("R2", stars="1.0", title="Leaked", date="Reviewed in the United States on March 5, 2025",
                        verified=False, helpful="One person found this helpful", user="Bob"),
            review_html("R3", stars="3.0", date="Reviewed in India 🇮🇳 on 1 Jan 2025", helpful=""),
        ])
        self.page = parse_review_page(self.html)

    def test_reviews(self):
        r1, r2, r3 = self.page.reviews
        self.assertEqual((r1.review_id, r1.username, r1.rating, r1.title), ("R1", "Asha", 5.0, "Great"))
        self.assertEqual(r1.review_date, date(2025, 3, 12))
        self.assertEqual(r1.country_flag, "India")
        self.assertTrue(r1.verified)
        self.assertEqual(r1.helpful_votes, 12)
        self.assertEqual(r1.variant, "Colour: Blue")
        self.assertEqual(r1.body, "Nice product\nsecond line")
        self.assertTrue(r1.review_url.endswith("/gp/customer-reviews/R1"))
        self.assertEqual((r2.country_flag, r2.review_country, r2.review_date), ("Other", "United States", date(2025, 3, 5)))
        self.assertFalse(r2.verified)
        self.assertEqual(r2.helpful_votes, 1)
        self.assertEqual((r3.country_flag, r3.review_date, r3.helpful_votes), ("India", date(2025, 1, 1), 0))

    def test_product_and_paging(self):
        p = self.page.product
        self.assertEqual((p.name, p.avg_rating, p.total_ratings, p.total_reviews), ("Dabur Honey 500g", 4.3, 12345, 2345))
        self.assertTrue(self.page.has_next)
        self.assertFalse(parse_review_page(page_html([review_html("R9")], has_next=False)).has_next)

    def test_state_detection(self):
        self.assertEqual(detect_state(CAPTCHA, "https://www.amazon.in/x"), "captcha")
        self.assertEqual(detect_state(SIGNIN, "https://www.amazon.in/ap/signin?x=1"), "signin")
        self.assertEqual(detect_state("", "https://www.amazon.in/ap/cvf/request"), "verify")
        self.assertEqual(detect_state(self.html, "https://www.amazon.in/product-reviews/X"), "ok")
        self.assertEqual(detect_state("To discuss automated access to Amazon data", "u"), "blocked")

    def test_date_parser(self):
        self.assertEqual(parse_review_date("garbage"), (None, "", ""))


class StorageTests(unittest.TestCase):
    def test_dedupe(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = Storage(Path(tmp) / "a.db")
            revs = parse_review_page(page_html([review_html("R1"), review_html("R2")])).reviews
            self.assertEqual(st.insert_reviews("A", revs), (2, 0))
            self.assertEqual(st.insert_reviews("A", revs), (0, 2))
            self.assertEqual(st.count_reviews("A"), 2)
            st.close()


class PacerTests(unittest.TestCase):
    def test_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp, max_pages_per_hour=2, max_pages_per_day=3)
            st = Storage(cfg.db_path)
            slept = []
            pacer = Pacer(cfg, st, sleep=slept.append)
            st.record_page(); st.record_page()
            pacer.wait_for_budget()
            self.assertTrue(slept and slept[0] > 3000)
            st.record_page()
            with self.assertRaises(DailyLimitReached):
                pacer.wait_for_budget()
            st.close()


class ScraperTests(unittest.TestCase):
    def pages(self):
        return {
            1: page_html([review_html(f"A{i}") for i in range(3)]),
            2: page_html([review_html(f"B{i}") for i in range(3)]),
            3: page_html([review_html(f"C{i}") for i in range(2)], has_next=False),
        }

    def test_full_run_then_incremental_rerun(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            sc, st = make_scraper(cfg, FakeSession(self.pages()))
            s = sc.run(["https://www.amazon.in/dp/B07ABC1234"])
            self.assertEqual((s.products_ok, s.reviews_added, s.pages), (1, 8, 3))
            self.assertEqual(st.get_progress("B07ABC1234").complete, True)
            s2 = Scraper(cfg, st, FakeSession(self.pages()), Pacer(cfg, st, sleep=lambda x: None)).run(["B07ABC1234"])
            self.assertEqual((s2.reviews_added, s2.pages), (0, 1))
            st.close()

    def test_resume_and_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp, max_pages_per_product=1)
            sc, st = make_scraper(cfg, FakeSession(self.pages()))
            sc.run(["B07ABC1234"])
            self.assertEqual(st.get_progress("B07ABC1234").last_page, 1)
            self.assertFalse(st.get_progress("B07ABC1234").complete)
            cfg.max_pages_per_product = 0
            sess = FakeSession(self.pages())
            s = Scraper(cfg, st, sess, Pacer(cfg, st, sleep=lambda x: None)).run(["B07ABC1234"])
            self.assertIn("pageNumber=2", sess.calls[0])
            self.assertEqual(s.reviews_added, 5)
            self.assertEqual(st.count_reviews("B07ABC1234"), 8)
            st.close()

    def test_max_reviews(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp, max_reviews_per_product=4)
            sc, st = make_scraper(cfg, FakeSession(self.pages()))
            sc.run(["B07ABC1234"])
            self.assertEqual(st.count_reviews("B07ABC1234"), 6)
            st.close()

    def test_captcha_pause_then_continue(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            good = page_html([review_html("Z1")], has_next=False)
            sess = FakeSession({}, script=[(CAPTCHA, "https://www.amazon.in/x"), (good, "https://www.amazon.in/y")])
            sc, st = make_scraper(cfg, sess)
            s = sc.run(["B07ABC1234"])
            self.assertEqual(sess.human_calls, 1)
            self.assertEqual(s.reviews_added, 1)
            st.close()

    def test_signin_unresolved_stops_batch_and_keeps_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            sess = FakeSession({}, script=[(SIGNIN, "https://www.amazon.in/ap/signin")] * 10)
            sess.wait_for_human = lambda r: False
            sc, st = make_scraper(cfg, sess)
            s = sc.run(["B07ABC1234", "B07ABC9999"])
            self.assertTrue(s.stopped_early)
            self.assertEqual(len(sess.calls), 1)
            st.close()

    def test_bad_input_and_empty_product_do_not_stop_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            sess = FakeSession({1: page_html([review_html("Q1")], has_next=False)})
            orig = sess.fetch
            sess.fetch = lambda url: (page_html([], has_next=False), url) if "B0EMPTY000" in url else orig(url)
            sc, st = make_scraper(cfg, sess)
            s = sc.run(["not a link", "B0EMPTY000", "https://amzn.in/d/xyz", "B07ABC1234"])
            self.assertEqual(s.products_failed, 1)
            self.assertEqual(s.products_ok, 3)
            self.assertEqual(st.count_reviews("B07ABC1234"), 1)
            self.assertTrue(any(Path(cfg.debug_dir).glob("B0EMPTY000_page1.html")))
            st.close()


def dated(rid, d):
    return review_html(rid, date=f"Reviewed in India on {d}")


class DateRangeTests(unittest.TestCase):
    """Newest-first pages: p1 = Dec 2025, p2 = Nov 2025, p3 = Oct 2025, p4 = Sep 2025."""

    def pages(self):
        return {
            1: page_html([dated("D1", "20 December 2025"), dated("D2", "10 December 2025")]),
            2: page_html([dated("N1", "28 November 2025"), dated("N2", "5 November 2025")]),
            3: page_html([dated("O1", "25 October 2025"), dated("O2", "2 October 2025")]),
            4: page_html([dated("S1", "20 September 2025"), dated("S2", "1 September 2025")], has_next=False),
        }

    def run_range(self, tmp, **kw):
        cfg = make_cfg(tmp, **kw)
        sess = FakeSession(self.pages())
        sc, st = make_scraper(cfg, sess)
        s = sc.run(["B07ABC1234"])
        ids = {r[0] for r in st.db.execute("SELECT review_id FROM reviews")}
        return cfg, sess, s, st, ids

    def test_from_and_to(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, sess, s, st, ids = self.run_range(tmp, date_from="2025-10-01", date_to="2025-11-30")
            self.assertEqual(ids, {"N1", "N2", "O1", "O2"})          # D* too new, S* too old
            self.assertEqual(s.pages, 4)                              # page 4 (Sep) is needed to see the range has ended
            self.assertEqual(len(sess.calls), 4)
            st.close()

    def test_stops_when_older_than_from(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, sess, s, st, ids = self.run_range(tmp, date_from="2025-11-01", date_to="2025-11-30")
            self.assertEqual(ids, {"N1", "N2"})
            self.assertEqual(len(sess.calls), 3)                      # page 3 holds the first review older than the range
            self.assertIn("date_from", s.stopped_early + st.db.execute("SELECT message FROM runlog").fetchone()[0])
            st.close()

    def test_to_only_and_from_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, _, _, st, ids = self.run_range(tmp, date_to="2025-11-15")
            self.assertEqual(ids, {"N2", "O1", "O2", "S1", "S2"})
            st.close()
        with tempfile.TemporaryDirectory() as tmp:
            _, _, _, st, ids = self.run_range(tmp, date_from="2025-11-15")
            self.assertEqual(ids, {"D1", "D2", "N1"})
            st.close()

    def test_boundaries_inclusive(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, _, _, st, ids = self.run_range(tmp, date_from="2025-11-05", date_to="2025-11-28")
            self.assertEqual(ids, {"N1", "N2"})
            st.close()

    def test_range_before_all_data_and_after_all_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, sess, _, st, ids = self.run_range(tmp, date_from="2026-01-01", date_to="2026-01-31")
            self.assertEqual(ids, set())
            self.assertEqual(len(sess.calls), 1)                      # page 1 already older than range -> stop
            st.close()
        with tempfile.TemporaryDirectory() as tmp:
            _, sess, _, st, ids = self.run_range(tmp, date_from="2020-01-01", date_to="2020-12-31")
            self.assertEqual(ids, set())
            self.assertEqual(len(sess.calls), 4)                      # nothing that old: pages to the end
            st.close()

    def test_range_does_not_touch_resume_checkpoint_and_forces_recent(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, sess, _, st, _ = self.run_range(tmp, date_from="2025-10-01", date_to="2025-11-30", sort_by="helpful")
            self.assertIsNone(st.get_progress("B07ABC1234"))
            self.assertTrue(all("sortBy=recent" in c for c in sess.calls))
            self.assertEqual(cfg.sort_by, "recent")
            st.close()

    def test_rerun_of_range_is_idempotent_and_full_run_after_works(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, _, _, st, _ = self.run_range(tmp, date_from="2025-10-01", date_to="2025-11-30")
            s2 = Scraper(cfg, st, FakeSession(self.pages()), Pacer(cfg, st, sleep=lambda x: None)).run(["B07ABC1234"])
            self.assertEqual(s2.reviews_added, 0)
            cfg.date_from = cfg.date_to = ""
            s3 = Scraper(cfg, st, FakeSession(self.pages()), Pacer(cfg, st, sleep=lambda x: None)).run(["B07ABC1234"])
            self.assertEqual(st.count_reviews("B07ABC1234"), 8)       # full history now complete
            self.assertEqual(s3.reviews_added, 4)
            # and now that full history is complete, a further run stops after one page
            s4 = Scraper(cfg, st, FakeSession(self.pages()), Pacer(cfg, st, sleep=lambda x: None)).run(["B07ABC1234"])
            self.assertEqual((s4.reviews_added, s4.pages), (0, 1))
            st.close()

    def test_invalid_range_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp, date_from="2025-12-01", date_to="2025-01-01")
            with self.assertRaises(ValueError):
                make_scraper(cfg, FakeSession({}))

    def test_unreadable_date_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp, date_from="2025-10-01", date_to="2025-11-30")
            pages = {1: page_html([review_html("X1", date="weird text"), dated("N1", "28 November 2025")], has_next=False)}
            sc, st = make_scraper(cfg, FakeSession(pages))
            sc.run(["B07ABC1234"])
            self.assertEqual(st.count_reviews("B07ABC1234"), 2)
            st.close()


class ExportTests(unittest.TestCase):
    def test_workbook(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            sess = FakeSession({1: page_html([review_html("R1", body="bad\x07char"), review_html("R2")], has_next=False)})
            sc, st = make_scraper(cfg, sess)
            sc.run(["https://www.amazon.in/dp/B07ABC1234"])
            st.close()
            path = export_excel(cfg)
            wb = load_workbook(path)
            self.assertEqual(wb.sheetnames, ["Reviews", "Products", "Run log"])
            ws = wb["Reviews"]
            headers = [c.value for c in ws[1]]
            self.assertIn("Product code (ASIN)", headers)
            self.assertNotIn("Total ratings (product)", headers)
            self.assertEqual(ws.max_row, 3)
            d = ws.cell(2, headers.index("Review date") + 1)
            self.assertEqual(d.number_format, "dd-mmm-yyyy")
            prod = [[c.value for c in r] for r in wb["Products"].iter_rows()]
            self.assertEqual(prod[1][prod[0].index("Total ratings")], 12345)
            self.assertEqual(prod[1][prod[0].index("Reviews collected")], 2)
            cfg.include_totals_in_reviews = True
            wb2 = load_workbook(export_excel(cfg, path=Path(tmp) / "b.xlsx"))
            self.assertIn("Total ratings (product)", [c.value for c in wb2["Reviews"][1]])


class ConfigTests(unittest.TestCase):
    def test_load(self):
        cfg = load_config(Path(__file__).resolve().parent.parent / "config.toml")
        self.assertEqual(cfg.sort_by, "recent")
        self.assertFalse(cfg.headless)
        self.assertEqual((cfg.max_reviews_per_product, cfg.date_from, cfg.date_to), (0, "", ""))


if __name__ == "__main__":
    unittest.main()
