"""Streamlit checks for the batch controls (offline, fake browser). Run from the project folder:
    python -m unittest discover -s tests -p "test_batch_ui.py" -v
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

import amazon_reviews.job as jobmod
from test_batches import FakeSession, Ctx, asins

CREATED = []
_orig_start = jobmod.Job.start


def _start(self):
    CREATED.append(self)
    return _orig_start(self)


jobmod.Job.start = _start

# The app reads config.toml (20-45 s between products). These tests only care about batches and the hold,
# so switch the ordinary per-page / per-product pacing off. The batch hold itself is NOT affected.
from amazon_reviews.pacing import Pacer
Pacer.product_pause = lambda self: None
Pacer.page_pause = lambda self, n: None
jobmod._default_session_factory = lambda cfg: Ctx(FakeSession())


def fresh():
    st.cache_resource.clear()
    CREATED.clear()


def load():
    return AppTest.from_file(str(ROOT / "app.py"), default_timeout=30).run()


def btn(at, text):
    return next((b for b in at.button if text.lower() in b.label.lower()), None)


def set_number(at, label, value):
    next(n for n in at.sidebar.number_input if n.label.startswith(label)).set_value(value)


class BatchUi(unittest.TestCase):
    def test_sidebar_has_batch_fields_and_old_label_is_gone(self):
        fresh()
        at = load()
        self.assertFalse(at.exception, [e.value for e in at.exception])
        labels = [n.label for n in at.sidebar.number_input]
        self.assertTrue(any(l.startswith("Products per batch") for l in labels), labels)
        self.assertIn("Pause between batches (minutes)", labels)
        self.assertNotIn("Max products per session", labels)
        pause = next(n for n in at.sidebar.number_input if n.label.startswith("Pause between"))
        batch = next(n for n in at.sidebar.number_input if n.label.startswith("Products per batch"))
        self.assertEqual((pause.value, batch.value), (10, 25))

    def test_batch_plan_message(self):
        fresh()
        at = load()
        set_number(at, "Products per batch", 30)
        at.text_area[0].set_value("\n".join(asins(90))).run()
        plan = [i.value for i in at.info if "batches" in i.value]
        self.assertTrue(plan and "90 products" in plan[0] and "3 batches" in plan[0] and "10 minute" in plan[0], plan)
        at.text_area[0].set_value("\n".join(asins(20))).run()
        self.assertFalse([i for i in at.info if "batches" in i.value])        # 20 <= 30: no plan line

    def test_finished_multi_batch_run_shows_backups_and_downloads(self):
        fresh()
        at = load()
        set_number(at, "Products per batch", 2)
        set_number(at, "Pause between batches", 0)
        at.text_area[0].set_value("\n".join(asins(5))).run()
        btn(at, "Start scraping").click().run()
        CREATED[-1].thread.join(30)
        at = load()
        self.assertFalse(at.exception, [e.value for e in at.exception])
        self.assertTrue(any("Automatic Excel backups" in m.value for m in at.markdown))
        names = [d for d in at.get("download_button")]
        labels = [getattr(d, "proto").label for d in names]
        for want in ("Amazon Batch 1_of_3.xlsx", "Amazon Batch 2_of_3.xlsx", "Amazon Batch 3_of_3.xlsx"):
            self.assertTrue(any(want in l for l in labels), (want, labels))
        self.assertTrue(any("Download Excel for this run" in l for l in labels))
        self.assertTrue(any("Run finished" in s.value for s in at.success))

    def test_countdown_is_shown_during_the_hold_and_stop_ends_it(self):
        fresh()
        at = load()
        set_number(at, "Products per batch", 2)
        set_number(at, "Pause between batches", 5)
        at.text_area[0].set_value("\n".join(asins(5))).run()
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
        self.assertIsNotNone(btn(at, "Stop"))
        btn(at, "Stop").click().run()
        job.thread.join(10)
        self.assertFalse(job.is_active())
        at = load()
        warn = [w.value for w in at.warning if "not finished" in w.value]
        self.assertTrue(warn and "3 product(s)" in warn[0], warn)
        code = "\n".join(c.value for c in at.code)
        for a in asins(5)[2:]:
            self.assertIn(a, code)
        self.assertNotIn(asins(5)[0], [l for l in code.splitlines() if l.startswith("B0")])
        labels = [d.proto.label for d in at.get("download_button")]
        self.assertTrue(any("Amazon All Batches (partial).xlsx" in l for l in labels), labels)


if __name__ == "__main__":
    unittest.main(verbosity=1)
