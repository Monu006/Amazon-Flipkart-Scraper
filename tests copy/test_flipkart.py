import sys, tempfile, threading, unittest
from datetime import date
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from openpyxl import load_workbook
from flipkart_reviews.core import (parse_input, reviews_url, parse_card, age_days, is_date_line,
                                   parse_counts, product_name_from_title, SORTS)
from flipkart_reviews.storage import Storage, merge_sorts
from flipkart_reviews.scraper import FlipkartScraper, Settings
from flipkart_reviews.exporter import export_excel
from flipkart_reviews.job import FlipkartJob

REAL = ("5.0\n\u2022\nHighly recommended\nReview for: Color Pantone BLUE SURF \u2022 RAM 8 GB \u2022 Storage 128 GB\n"
        "Excellent.\nSugata Banerjee\n, Bolpur\nHelpful\nVerified Purchase\n\u00b7 1 day ago")
PROD = "https://www.flipkart.com/motorola-edge-70-fusion-snapdragon-pantone-blue-surf-128-gb/p/itmde3fff77e262b?pid=MOBHN973UHXUTABD&param=3463"
REV = "https://www.flipkart.com/motorola-edge-70-fusion-snapdragon-pantone-blue-surf-128-gb/product-reviews/itmde3fff77e262b?pid=MOBHN973UHXUTABD&sortOrder=MOST_RECENT"


def card(i, date_text="1 day ago", helpful="Helpful", body=None, city="Pune", second=None):
    lines = ["4.0", "\u2022", "Title %d" % i, "Review for: Color Blue", body if body is not None else "Body %d" % i,
             "User %d" % i, ", " + city, helpful]
    if second is not None:
        lines.append(str(second))
    lines += ["Verified Purchase", "\u00b7 " + date_text]
    return "\n".join(l for l in lines if l != "")


class Core(unittest.TestCase):
    def test_links(self):
        for u in (PROD, REV, PROD.replace("https://", "")):
            r = parse_input(u)
            self.assertEqual((r.ok, r.pid, r.item_id, r.slug[:12]), (True, "MOBHN973UHXUTABD", "itmde3fff77e262b", "motorola-edg"))
        self.assertIn("not a Flipkart", parse_input("https://www.amazon.in/dp/B09BL1CLYF").error)
        self.assertIn("pid", parse_input("https://www.flipkart.com/x/p/itmabc123").error)
        self.assertIn("short", parse_input("https://dl.flipkart.com/s/abc").error)
        r = parse_input(PROD)
        self.assertEqual(reviews_url(r, "NEGATIVE_FIRST", 1),
            "https://www.flipkart.com/motorola-edge-70-fusion-snapdragon-pantone-blue-surf-128-gb/product-reviews/itmde3fff77e262b?pid=MOBHN973UHXUTABD&lid=&aid=overall&certifiedBuyer=false&sortOrder=NEGATIVE_FIRST")
        self.assertTrue(reviews_url(r, "MOST_RECENT", 7).endswith("&sortOrder=MOST_RECENT&page=7"))

    def test_dates(self):
        cases = {"\u00b7 Today": 0, "Yesterday": 1, "\u00b7 1 day ago": 1, "12 days ago": 12, "30 days ago": 30,
                 "1 month ago": 30, "3 months ago": 90, "a year ago": 365, "Nov, 2025": None}
        for t, want in cases.items():
            if want is not None:
                self.assertEqual(age_days(t), want, t)
        self.assertTrue(is_date_line("\u00b7 Today"))
        self.assertFalse(is_date_line("Verified Purchase"))
        self.assertFalse(is_date_line("Helpful for 84"))

    def test_real_card(self):
        c = parse_card(REAL)
        self.assertEqual((c.rating, c.title, c.body, c.name, c.city, c.verified, c.helpful, c.date_text, c.age_days),
                         (5.0, "Highly recommended", "Excellent.", "Sugata Banerjee", "Bolpur", True, 0, "1 day ago", 1))
        self.assertEqual(c.variant, "Color Pantone BLUE SURF \u2022 RAM 8 GB \u2022 Storage 128 GB")

    def test_votes_truncation_today_titleonly(self):
        c = parse_card(card(1, "Today", "Helpful for 84", second=20))
        self.assertEqual((c.helpful, c.second_count, c.age_days), (84, 20, 0))
        c = parse_card(card(2, body="it's serious issue brand shoul... more"))
        self.assertTrue(c.truncated)
        self.assertEqual(c.body, "it's serious issue brand shoul \u2026")
        c = parse_card(card(3, body=""))                       # title-only review
        self.assertEqual((c.body, c.name, c.city), ("", "User 3", "Pune"))
        c = parse_card("5.0\n\u2022\nGood\nAsha\nHelpful\n\u00b7 2 days ago")   # no variant, no city
        self.assertEqual((c.title, c.name, c.body), ("Good", "Asha", ""))
        self.assertIsNone(parse_card("Ratings & Reviews\n\u00b7 Today"))         # not a review card

    def test_fingerprint_ignores_date_and_votes(self):
        a = parse_card(card(1, "1 day ago", "Helpful"))
        b = parse_card(card(1, "3 days ago", "Helpful for 12", second=4))
        self.assertEqual(a.fp, b.fp)
        self.assertNotEqual(a.fp, parse_card(card(2)).fp)

    def test_counts_title(self):
        self.assertEqual(parse_counts("27,195 ratings and 2,681 reviews"), (27195, 2681))
        self.assertEqual(product_name_from_title("Motorola Edge 70 Fusion Reviews: Latest Review of X"), "Motorola Edge 70 Fusion")

    def test_merge_sorts(self):
        self.assertEqual(merge_sorts("Negative First", "Most Recent"), "Most Recent, Negative First")
        self.assertEqual(merge_sorts("Most Recent, Negative First", "Most Recent"), "Most Recent, Negative First")


class FakeSession:
    """Serves pages per sort. pages[sort][page] = list of card texts."""
    def __init__(self, pages, count_line="27,195 ratings and 2,681 reviews"):
        self.pages, self.count_line, self.calls = pages, count_line, []
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def read_page(self, url):
        self.calls.append(url)
        sort = url.split("sortOrder=")[1].split("&")[0]
        page = int(url.split("page=")[1]) if "page=" in url else 1
        return {"cards": self.pages.get(sort, {}).get(page, []), "count_line": self.count_line,
                "title": "Motorola Edge 70 Fusion Reviews: Latest"}
    def page_html(self): return "<html>empty</html>"


def cfg(tmp, **kw):
    s = Settings(db_path=str(Path(tmp) / "f.db"), output_dir=str(tmp), debug_dir=str(Path(tmp) / "dbg"),
                 page_delay_min=0, page_delay_max=0, sort_delay_min=0, sort_delay_max=0,
                 product_delay_min=0, product_delay_max=0, max_pages_per_hour=0)
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def four_sorts():
    # Recent: cards 0-24 (3 pages); Helpful: 20-34 ; Positive: 30-34 (repeats Helpful) ; Negative: 0-4 + 40-49
    def pages_of(ids):
        out, n = {}, 1
        for k in range(0, len(ids), 10):
            out[n] = [card(i) for i in ids[k:k + 10]]; n += 1
        return out
    return {"MOST_RECENT": pages_of(list(range(0, 25))), "MOST_HELPFUL": pages_of(list(range(20, 35))),
            "POSITIVE_FIRST": pages_of(list(range(30, 35))), "NEGATIVE_FIRST": pages_of(list(range(0, 5)) + list(range(40, 50)))}


class ScraperTests(unittest.TestCase):
    def test_all_sorts_unique_kept_and_sorts_column(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = cfg(tmp, stop_after_dry_pages=2)
            st = Storage(s.db_path)
            sess = FakeSession(four_sorts())
            summ = FlipkartScraper(s, st, sess).run([PROD])
            self.assertEqual(summ.products_ok, 1)
            self.assertEqual(st.count_unique("MOBHN973UHXUTABD"), 45)          # 0-34 and 40-49
            self.assertEqual(summ.sightings, 25 + 15 + 5 + 15)                  # duplicates were scraped
            row = dict(st.db.execute("SELECT fp, sorts FROM reviews").fetchall())
            sorts = sorted(set(row.values()))
            self.assertIn("Most Recent, Negative First", sorts)
            self.assertIn("Most Recent, Most Helpful", sorts)
            self.assertIn("Most Helpful, Positive First", sorts)
            self.assertEqual(st.db.execute("SELECT COUNT(*) FROM hits").fetchone()[0], 60)
            st.close()

    def test_stops_after_dry_pages_and_page_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = cfg(tmp, sorts=["MOST_RECENT"], stop_after_dry_pages=2, max_pages_per_sort=50)
            st = Storage(s.db_path)
            sess = FakeSession(four_sorts())
            FlipkartScraper(s, st, sess).run([PROD])
            self.assertEqual(len(sess.calls), 5)                 # 3 pages with cards + 2 empty -> stop
            s2 = cfg(tmp, sorts=["MOST_RECENT"], max_pages_per_sort=2)
            sess2 = FakeSession(four_sorts())
            FlipkartScraper(s2, st, sess2).run([PROD])
            self.assertEqual(len(sess2.calls), 2)
            st.close()

    def test_repeat_pages_count_as_dry(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = cfg(tmp, sorts=["NEGATIVE_FIRST"], stop_after_dry_pages=3, max_pages_per_sort=30)
            st = Storage(s.db_path)
            same = [card(i) for i in range(10)]
            sess = FakeSession({"NEGATIVE_FIRST": {n: same for n in range(1, 31)}})
            FlipkartScraper(s, st, sess).run([PROD])
            self.assertEqual(len(sess.calls), 4)                 # page 1 new, pages 2-4 repeats -> stop
            st.close()

    def test_bad_input_and_blocked_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = cfg(tmp)
            st = Storage(s.db_path)
            sess = FakeSession({}, count_line="")
            summ = FlipkartScraper(s, st, sess).run(["https://www.amazon.in/dp/X", PROD])
            self.assertEqual(summ.products_failed, 2)
            self.assertTrue(list(Path(s.debug_dir).glob("*_page1.html")))
            st.close()

    def test_rerun_adds_only_new(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = cfg(tmp, stop_after_dry_pages=2)
            st = Storage(s.db_path)
            FlipkartScraper(s, st, FakeSession(four_sorts())).run([PROD])
            again = FlipkartScraper(s, st, FakeSession(four_sorts())).run([PROD])
            self.assertEqual((again.new_reviews, st.count_unique("MOBHN973UHXUTABD")), (0, 45))
            st.close()

    def test_export_months_filter_and_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = cfg(tmp, sorts=["MOST_RECENT"], stop_after_dry_pages=2)
            st = Storage(s.db_path)
            pages = {"MOST_RECENT": {1: [card(1, "Today"), card(2, "3 months ago"), card(3, "1 year ago"),
                                         card(4, "2 years ago"), card(5, body="")]}}
            FlipkartScraper(s, st, FakeSession(pages)).run([PROD])
            st.close()
            wb = load_workbook(export_excel(s.db_path, tmp, ["MOBHN973UHXUTABD"], months=12))
            ws = wb["Reviews"]
            head = [c.value for c in ws[1]]
            for col in ("Found in sorts", "Times seen", "Date as shown", "Text truncated", "Product code (PID)"):
                self.assertIn(col, head)
            titles = sorted(r[head.index("Review title")] for r in ws.iter_rows(min_row=2, values_only=True))
            self.assertEqual(titles, ["Title 1", "Title 2", "Title 3", "Title 5"])   # "1 year ago" sits on the 12-month edge and is kept; 2 years dropped
            p = [[c.value for c in r] for r in wb["Products"].iter_rows()]
            self.assertEqual(p[1][p[0].index("Unique reviews in this export")], 4)
            self.assertEqual(p[1][p[0].index("Reviews claimed by Flipkart")], 2681)
            all_rows = load_workbook(export_excel(s.db_path, tmp, None, months=0, path=Path(tmp) / "all.xlsx"))["Reviews"].max_row - 1
            self.assertEqual(all_rows, 5)


class JobTests(unittest.TestCase):
    def test_job_runs_and_exports(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = cfg(tmp, stop_after_dry_pages=2)
            j = FlipkartJob(s, [PROD], session_factory=lambda st: FakeSession(four_sorts())).start()
            j.thread.join(20)
            self.assertEqual(j.status, "finished", j.error)
            self.assertEqual((j.new_reviews, j.sightings), (45, 60))
            self.assertTrue(Path(j.excel_path).exists())

    def test_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = cfg(tmp, page_delay_min=0.3, page_delay_max=0.3, stop_after_dry_pages=50, max_pages_per_sort=50)
            pages = {"MOST_RECENT": {n: [card(n * 100 + i) for i in range(10)] for n in range(1, 51)}}
            j = FlipkartJob(s, [PROD], session_factory=lambda st: FakeSession(pages)).start()
            import time; time.sleep(1.0); j.stop(); j.thread.join(10)
            self.assertFalse(j.is_active())
            self.assertIn("Stopped by user", j.summary.stopped_early)


class AppTests(unittest.TestCase):
    def test_renders_and_validates(self):
        from streamlit.testing.v1 import AppTest
        at = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "app_flipkart.py"), default_timeout=30).run()
        self.assertFalse(at.exception, [e.value for e in at.exception])
        start = next(b for b in at.button if "Start scraping" in b.label)
        self.assertTrue(start.disabled)
        at.text_area[0].set_value(PROD + "\nhttps://www.amazon.in/dp/B09BL1CLYF").run()
        self.assertFalse(at.exception, [e.value for e in at.exception])
        start = next(b for b in at.button if "Start scraping" in b.label)
        self.assertFalse(start.disabled)
        self.assertEqual(len(at.sidebar.multiselect[0].value), 4)


if __name__ == "__main__":
    unittest.main()
