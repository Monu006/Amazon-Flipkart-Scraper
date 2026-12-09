import io
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pandas as pd

from amazon_reviews.config import Config
from amazon_reviews.inputs import dedupe_keep_order, inputs_from_upload, split_lines
from amazon_reviews.job import Job
from amazon_reviews.storage import Storage
from helpers import CAPTCHA, FakeSession, page_html, review_html


class Ctx:
    """Context-manager wrapper so FakeSession looks like AmazonSession."""

    def __init__(self, fake, greeting="Hello, Monu"):
        self.fake, self.greeting, self.opened = fake, greeting, False

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __getattr__(self, name):
        return getattr(self.fake, name)

    def open_home(self):
        self.opened = True

    def read_greeting(self):
        return self.greeting


def cfg_for(tmp, **kw):
    c = Config(db_path=str(Path(tmp) / "r.db"), output_dir=str(tmp), debug_dir=str(Path(tmp) / "dbg"),
               page_delay_min=0, page_delay_max=0, product_delay_min=0, product_delay_max=0,
               long_break_every_pages=0)
    for k, v in kw.items():
        setattr(c, k, v)
    return c


def three_pages():
    return {
        1: page_html([review_html(f"A{i}") for i in range(3)]),
        2: page_html([review_html(f"B{i}") for i in range(3)]),
        3: page_html([review_html(f"C{i}") for i in range(2)], has_next=False),
    }


def wait_done(job, timeout=20):
    job.thread.join(timeout)
    assert not job.is_active(), "job did not finish in time"


class InputTests(unittest.TestCase):
    def test_split_and_dedupe(self):
        self.assertEqual(split_lines("a\n\n# c\n b \n"), ["a", "b"])
        self.assertEqual(dedupe_keep_order(["a", "b", "a"]), ["a", "b"])

    def test_uploads(self):
        self.assertEqual(inputs_from_upload("x.txt", b"# hi\nB07ABC1234\nB07ABC9999\n"), ["B07ABC1234", "B07ABC9999"])
        self.assertEqual(inputs_from_upload("x.csv", b"name,URL\nfoo,https://www.amazon.in/dp/B07ABC1234\n"),
                         ["https://www.amazon.in/dp/B07ABC1234"])
        buf = io.BytesIO()
        pd.DataFrame({"asin": ["B07ABC1234", None, "B07ABC9999"]}).to_excel(buf, index=False)
        self.assertEqual(inputs_from_upload("x.xlsx", buf.getvalue()), ["B07ABC1234", "B07ABC9999"])


class JobTests(unittest.TestCase):
    def test_scrape_job_completes_and_exports(self):
        with tempfile.TemporaryDirectory() as tmp:
            job = Job(cfg_for(tmp), ["https://www.amazon.in/dp/B07ABC1234", "bad link"],
                      session_factory=lambda c: Ctx(FakeSession(three_pages()))).start()
            wait_done(job)
            self.assertEqual(job.status, "finished", job.error)
            self.assertEqual((job.reviews_added, job.pages_fetched, job.product_total), (8, 3, 1))
            self.assertEqual(job.summary.products_failed, 1)
            self.assertEqual(job.current_asin_total, 8)
            self.assertEqual(job.total_ratings, 12345)
            self.assertTrue(job.excel_path and Path(job.excel_path).exists())
            self.assertTrue(any("page 1" in line for line in job.log))
            self.assertEqual(len(pd.read_excel(job.excel_path, sheet_name="Reviews")), 8)

    def test_job_with_date_range(self):
        with tempfile.TemporaryDirectory() as tmp:
            pages = {
                1: page_html([review_html("N1", date="Reviewed in India on 20 December 2025"),
                              review_html("N2", date="Reviewed in India on 10 November 2025")]),
                2: page_html([review_html("N3", date="Reviewed in India on 1 October 2025")], has_next=False),
            }
            job = Job(cfg_for(tmp, date_from="2025-11-01", date_to="2025-11-30"), ["B07ABC1234"],
                      session_factory=lambda c: Ctx(FakeSession(pages))).start()
            wait_done(job)
            self.assertEqual(job.status, "finished", job.error)
            df = pd.read_excel(job.excel_path, sheet_name="Reviews")
            self.assertEqual(list(df["Review ID"]), ["N2"])

    def test_invalid_range_reported_as_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            job = Job(cfg_for(tmp, date_from="2025-12-01", date_to="2025-01-01"), ["B07ABC1234"],
                      session_factory=lambda c: Ctx(FakeSession({}))).start()
            wait_done(job)
            self.assertEqual(job.status, "error")
            self.assertIn("after date_to", job.error)

    def test_stop_button_keeps_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = cfg_for(tmp)
            fake = FakeSession(three_pages())
            holder = {}
            orig = fake.fetch

            def fetch(url):
                out = orig(url)
                holder["job"].stop()
                return out

            fake.fetch = fetch
            job = Job(cfg, ["B07ABC1234"], session_factory=lambda c: Ctx(fake))
            holder["job"] = job
            job.start()
            wait_done(job)
            self.assertEqual(job.status, "finished")
            self.assertIn("Stopped by user", job.summary.stopped_early)
            st = Storage(cfg.db_path)
            self.assertEqual(st.count_reviews("B07ABC1234"), 3)
            self.assertFalse(st.get_progress("B07ABC1234").complete)
            st.close()

    def test_captcha_sets_waiting_status_then_resumes(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = page_html([review_html("Z1")], has_next=False)
            fake = FakeSession({}, script=[(CAPTCHA, "https://www.amazon.in/x"), (good, "https://www.amazon.in/y")])
            seen, holder = {}, {}

            def human(reason):
                seen["status"], seen["reason"] = holder["job"].status, holder["job"].waiting_reason
                return True

            fake.wait_for_human = human
            job = Job(cfg_for(tmp), ["B07ABC1234"], session_factory=lambda c: Ctx(fake))
            holder["job"] = job
            job.start()
            wait_done(job)
            self.assertEqual(seen, {"status": "waiting_human", "reason": "captcha"})
            self.assertEqual(job.reviews_added, 1)
            self.assertEqual(job.waiting_reason, "")

    def test_login_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = Ctx(FakeSession({}))
            job = Job(cfg_for(tmp), [], mode="login", session_factory=lambda c: ctx).start()
            for _ in range(100):
                if job.status == "login_wait":
                    break
                time.sleep(0.05)
            self.assertEqual(job.status, "login_wait")
            self.assertTrue(ctx.opened)
            job.confirm_login()
            wait_done(job)
            self.assertEqual((job.status, job.greeting), ("finished", "Hello, Monu"))

    def test_login_cancel_does_not_read_greeting(self):
        with tempfile.TemporaryDirectory() as tmp:
            job = Job(cfg_for(tmp), [], mode="login", session_factory=lambda c: Ctx(FakeSession({}))).start()
            time.sleep(0.2)
            job.stop()
            wait_done(job)
            self.assertEqual(job.greeting, "")

    def test_errors_are_reported_not_raised(self):
        with tempfile.TemporaryDirectory() as tmp:
            def boom(cfg):
                raise RuntimeError("browser missing")
            job = Job(cfg_for(tmp), ["B07ABC1234"], session_factory=boom).start()
            wait_done(job)
            self.assertEqual(job.status, "error")
            self.assertIn("browser missing", job.error)


class AppRenderTests(unittest.TestCase):
    def test_app_renders_and_validates_input(self):
        from streamlit.testing.v1 import AppTest

        at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=30).run()
        self.assertFalse(at.exception, [e.value for e in at.exception])
        start = next(b for b in at.button if "Start scraping" in b.label)
        self.assertTrue(start.disabled)
        at.text_area[0].set_value("https://www.amazon.in/dp/B07ABC1234\nhttps://www.amazon.com/dp/B07ABC9999").run()
        self.assertFalse(at.exception, [e.value for e in at.exception])
        start = next(b for b in at.button if "Start scraping" in b.label)
        self.assertFalse(start.disabled)

    def test_date_range_controls(self):
        from datetime import date
        from streamlit.testing.v1 import AppTest

        at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=30).run()
        self.assertEqual(len(at.sidebar.date_input), 0)                  # hidden until enabled
        next(c for c in at.sidebar.checkbox if "date range" in c.label).check().run()
        labels = [d.label for d in at.sidebar.date_input]
        self.assertEqual(labels, ["From (oldest)", "To (newest)"])
        at.text_area[0].set_value("B07ABC1234").run()
        self.assertFalse(next(b for b in at.button if "Start scraping" in b.label).disabled)

        at.sidebar.date_input[0].set_value(date(2025, 12, 31))
        at.sidebar.date_input[1].set_value(date(2025, 1, 1)).run()       # From after To
        self.assertTrue(any("after" in e.value for e in at.sidebar.error))
        self.assertTrue(next(b for b in at.button if "Start scraping" in b.label).disabled)

        at.sidebar.date_input[0].set_value(date(2025, 1, 1))
        at.sidebar.date_input[1].set_value(date(2025, 3, 31)).run()
        self.assertFalse(next(b for b in at.button if "Start scraping" in b.label).disabled)
        self.assertTrue(any("2025-01-01" in i.value and "2025-03-31" in i.value for i in at.info))

    def test_sidebar_settings_present(self):
        from streamlit.testing.v1 import AppTest

        at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=30).run()
        labels = [w.label for w in at.sidebar.number_input]
        for expected in ("Max reviews per product", "Max pages per hour", "Max pages per day"):
            self.assertIn(expected, labels)


if __name__ == "__main__":
    unittest.main()
