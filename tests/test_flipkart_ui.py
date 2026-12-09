"""Streamlit checks for the Flipkart page (offline, fake browser). Run from the project folder:
    python -m unittest discover -s tests -p "test_flipkart_ui.py" -v
"""
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import streamlit as st
from streamlit.testing.v1 import AppTest

import flipkart_reviews.job as jobmod
from flipkart_reviews.core import SORTS
from flipkart_reviews.scraper import FlipkartScraper
from fk_fakes import FakeFlipkart, link, pids
from test_flipkart_files import Ctx, prod

CREATED = []
_saved = {}


def setUpModule():
    """Patch only while these page tests run, so the other test files see the real scraper."""
    # The page reads its defaults (4-8 s between pages, 6-12 s between products ...). These tests only care about
    # batches, the countdown and the files, so switch the ordinary pauses off. The hold between batches is NOT affected.
    _saved["pause"], _saved["product_pause"] = FlipkartScraper._pause, FlipkartScraper._product_pause
    _saved["start"], _saved["session"] = jobmod.FlipkartJob.start, jobmod._default_session
    FlipkartScraper._pause = lambda self, lo, hi: None
    FlipkartScraper._product_pause = lambda self, pages: None

    def _start(self):
        CREATED.append(self)
        return _saved["start"](self)

    jobmod.FlipkartJob.start = _start
    jobmod._default_session = lambda s: Ctx(FakeFlipkart({p: prod(3, 3) for p in pids(12)}))


def tearDownModule():
    FlipkartScraper._pause, FlipkartScraper._product_pause = _saved["pause"], _saved["product_pause"]
    jobmod.FlipkartJob.start, jobmod._default_session = _saved["start"], _saved["session"]


def fresh():
    st.cache_resource.clear()
    CREATED.clear()


def load():
    return AppTest.from_file(str(ROOT / "app_flipkart.py"), default_timeout=30).run()


def btn(at, text):
    return next((b for b in at.button if text.lower() in b.label.lower()), None)


def num(at, label, value):
    next(n for n in at.sidebar.number_input if n.label.startswith(label)).set_value(value)


def links(n):
    return "\n".join(link(p) for p in pids(n))


class FlipkartUi(unittest.TestCase):
    def test_sidebar_fields_and_defaults(self):
        fresh()
        at = load()
        self.assertFalse(at.exception, [e.value for e in at.exception])
        labels = [n.label for n in at.sidebar.number_input]
        for want in ("Products per batch", "Hold between batches", "Longest hold", "Pages a batch needs", "Skip products finished",
                     "Max pages per hour", "Max pages per day", "Max pages per sort"):
            self.assertTrue(any(l.startswith(want) for l in labels), (want, labels))
        val = {n.label.split(" (")[0]: n.value for n in at.sidebar.number_input}
        self.assertEqual((val["Products per batch"], val["Hold between batches"], val["Max pages per sort"], val["Max pages per hour"]),
                         (30, 5, 15, 300))
        self.assertEqual(len(at.sidebar.multiselect[0].value), 4)
        self.assertTrue(btn(at, "Start scraping").disabled)

    def test_batch_plan_and_invalid_links(self):
        fresh()
        at = load()
        num(at, "Products per batch", 30)
        at.text_area[0].set_value(links(100) + "\nhttps://www.amazon.in/dp/B09BL1CLYF").run()
        self.assertFalse(at.exception, [e.value for e in at.exception])
        plan = [i.value for i in at.info if "batches" in i.value]
        self.assertTrue(plan and "100 products" in plan[0] and "4 batches" in plan[0], plan)
        self.assertTrue(any("100" in m.value and "usable of" in m.value and "1 will be skipped" in m.value for m in at.markdown))
        self.assertFalse(btn(at, "Start scraping").disabled)
        at.text_area[0].set_value(links(20)).run()
        self.assertFalse([i for i in at.info if "batches" in i.value])           # 20 <= 30: no plan line

    def test_finished_multi_batch_run_shows_backups_retry_and_downloads(self):
        fresh()
        at = load()
        num(at, "Products per batch", 2)
        num(at, "Hold between batches", 0)
        at.text_area[0].set_value(links(5)).run()
        btn(at, "Start scraping").click().run()
        CREATED[-1].thread.join(40)
        at = load()
        self.assertFalse(at.exception, [e.value for e in at.exception])
        self.assertTrue(any("Automatic Excel backups" in m.value and "(3)" in m.value for m in at.markdown))
        labels = [d.proto.label for d in at.get("download_button")]
        self.assertTrue(any("Flipkart Batch 3_of_3.xlsx" in l for l in labels), labels)      # the newest backup is preselected
        self.assertTrue(any("Flipkart All Batches.xlsx" in l for l in labels), labels)
        self.assertTrue(any("Run finished" in s.value for s in at.success))
        self.assertFalse([w for w in at.warning if "failed or were not finished" in w.value])
        sel = at.selectbox[0]
        self.assertEqual(len(sel.options), 3)

    def test_countdown_stop_and_the_retry_list(self):
        fresh()
        at = load()
        num(at, "Products per batch", 2)
        num(at, "Hold between batches", 5)
        num(at, "Pages a batch needs", 0)
        at.text_area[0].set_value(links(5)).run()
        btn(at, "Start scraping").click().run()
        job = CREATED[-1]
        t0 = time.time()
        while job.status != "holding" and time.time() - t0 < 20:
            time.sleep(0.05)
        self.assertEqual(job.status, "holding")
        time.sleep(1.2)
        at.run()
        self.assertFalse(at.exception, [e.value for e in at.exception])
        notes = [i.value for i in at.info if "starts in" in i.value]
        self.assertTrue(notes and "Batch 1 of 3 is finished" in notes[0] and "Batch 2 starts in" in notes[0], notes)
        self.assertTrue(any("Batch 1 of 3" in c.value and "backups saved: 1" in c.value for c in at.caption))
        self.assertTrue(btn(at, "Clear").disabled and btn(at, "Start scraping").disabled)
        btn(at, "Stop").click().run()
        job.thread.join(10)
        self.assertFalse(job.is_active())
        at = load()
        warn = [w.value for w in at.warning if "failed or were not finished" in w.value]
        self.assertTrue(warn and warn[0].startswith("3 link(s)"), warn)
        code = "\n".join(c.value for c in at.code)
        for p in pids(5)[2:]:
            self.assertIn("pid=" + p, code)
        self.assertNotIn("pid=" + pids(5)[0], code)
        labels = [d.proto.label for d in at.get("download_button")]
        self.assertTrue(any("Flipkart All Batches (partial).xlsx" in l for l in labels), labels)
        self.assertTrue(any("links (.txt)" in l for l in labels), labels)
        btn(at, "Clear").click().run()
        self.assertEqual(at.text_area[0].value, "")


if __name__ == "__main__":
    unittest.main(verbosity=1)
