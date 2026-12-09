"""Tests for automatic batch continuation, the hold between batches, and per-batch Excel backups.

Offline: a fake browser serves 3 synthetic reviews per product. Nothing here touches Amazon.
Run:  python -m unittest discover -s tests -p "test_batches.py" -v
"""
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from openpyxl import load_workbook

from amazon_reviews.config import Config
from amazon_reviews.job import Job
from amazon_reviews.pacing import DailyLimitReached, Pacer
from amazon_reviews.scraper import Scraper
from amazon_reviews.storage import Storage

HEADER = ('<a data-hook="product-link">Test product</a>'
          '<span data-hook="rating-out-of-text">4.2 out of 5</span>')


def asins(n):
    return ["B0%08d" % i for i in range(1, n + 1)]


def review_li(rid):
    return ('<li id="%s" data-hook="review"><span class="a-profile-name">User</span>'
            '<a data-hook="review-title"><i data-hook="review-star-rating"><span class="a-icon-alt">5.0 out of 5 stars</span></i>'
            '<span>Title %s</span></a><span data-hook="review-date">Reviewed in India on 27 October 2026</span>'
            '<span data-hook="review-body"><span>Body %s</span></span></li>') % (rid, rid, rid)


class FakeSession:
    """Serves REVIEWS_PER_PRODUCT reviews per ASIN and no 'Show more' button."""

    def __init__(self, per_product=3, fail=(), on_fetch=None):
        self.per_product, self.fail, self.on_fetch = per_product, set(fail), on_fetch
        self.fetched, self.blocks, self.last_html, self.url = [], [], "", ""

    def fetch(self, url):
        asin = url.split("/customer-reviews/")[1].split("/")[0]
        self.fetched.append(asin)
        if self.on_fetch:
            self.on_fetch(asin)
        if asin in self.fail:
            raise RuntimeError("simulated browser error")
        self.blocks = [review_li(asin + "R" + str(i)) for i in range(self.per_product)]
        self.last_html = HEADER + "<ul>" + "".join(self.blocks) + "</ul>"
        self.url = "https://www.amazon.in/portal/customer-reviews/" + asin + "/"
        return self.last_html, self.url

    def reviews_html_from(self, start):
        return self.blocks[start:]

    def show_more(self):
        return "no_button"

    def snapshot(self):
        return self.last_html, self.url

    def wait_for_human(self, reason):
        return True

    def resolve_short(self, url):
        return "B0SHORT123"


class Ctx:
    """Context-manager wrapper so FakeSession looks like AmazonSession."""

    def __init__(self, fake):
        self.fake = fake

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __getattr__(self, name):
        return getattr(self.fake, name)


def make_cfg(tmp, **kw):
    cfg = Config(db_path=str(Path(tmp) / "r.db"), output_dir=str(tmp), debug_dir=str(Path(tmp) / "dbg"),
                 page_delay_min=0, page_delay_max=0, product_delay_min=0, product_delay_max=0,
                 long_break_every_pages=0, max_pages_per_hour=0, max_pages_per_day=0,
                 max_products_per_session=3, batch_pause_minutes=10)
    for k, v in kw.items():
        setattr(cfg, k, v)
    return cfg


class Recorder:
    """Pacer sleep that records every pause instead of waiting."""

    def __init__(self):
        self.calls = []

    def __call__(self, seconds):
        self.calls.append(seconds)

    @property
    def total(self):
        return sum(self.calls)


def run_scraper(cfg, session, inputs, stop_event=None, rec=None, on_batch_done=None, events=None):
    st = Storage(cfg.db_path)
    rec = rec if rec is not None else Recorder()
    backups = []

    def default_cb(batch_no, total, a, partial):
        backups.append((batch_no, total, list(a), partial))
        return Path(cfg.output_dir) / ("Amazon Batch %d_of_%d%s.xlsx" % (batch_no, total, " (partial)" if partial else ""))

    sc = Scraper(cfg, st, session, Pacer(cfg, st, sleep=rec), stop_event=stop_event,
                 on_batch_done=on_batch_done or default_cb,
                 on_event=(events.append if events is not None else None))
    summary = sc.run(inputs)
    return summary, st, rec, backups


class BatchContinuation(unittest.TestCase):
    def test_seven_products_batch_of_three_runs_all_three_batches(self):
        with tempfile.TemporaryDirectory() as t:
            cfg = make_cfg(t)
            ids = asins(7)
            sess = FakeSession()
            s, st, rec, backups = run_scraper(cfg, sess, ids)
            self.assertEqual(sess.fetched, ids)                              # every product, in input order
            self.assertEqual((s.products_ok, s.products_failed, s.batches_total, s.batches_done), (7, 0, 3, 3))
            self.assertEqual([(b[0], b[1], len(b[2]), b[3]) for b in backups],
                             [(1, 3, 3, False), (2, 3, 3, False), (3, 3, 1, False)])
            self.assertEqual(backups[1][2], ids[3:6])                        # batch 2 starts at the 4th input
            self.assertEqual(rec.total, 2 * 600)                             # two 10-minute holds, none after the last batch
            self.assertEqual(sum(st.count_reviews(a) for a in ids), 21)
            self.assertEqual((s.stopped_early, s.remaining), ("", []))
            st.close()

    def test_ninety_products_batch_of_thirty(self):
        with tempfile.TemporaryDirectory() as t:
            cfg = make_cfg(t, max_products_per_session=30)
            ids = asins(90)
            s, st, rec, backups = run_scraper(cfg, FakeSession(per_product=1), ids)
            self.assertEqual([(b[0], b[1], len(b[2])) for b in backups], [(1, 3, 30), (2, 3, 30), (3, 3, 30)])
            self.assertEqual((s.products_ok, rec.total), (90, 2 * 600))
            st.close()

    def test_hold_length_follows_the_setting_and_zero_means_no_hold(self):
        with tempfile.TemporaryDirectory() as t:
            s, st, rec, _ = run_scraper(make_cfg(t, batch_pause_minutes=3), FakeSession(), asins(6))
            self.assertEqual(rec.total, 180)
            st.close()
        with tempfile.TemporaryDirectory() as t:
            s, st, rec, backups = run_scraper(make_cfg(t, batch_pause_minutes=0), FakeSession(), asins(6))
            self.assertEqual((rec.total, len(backups), s.products_ok), (0, 2, 6))
            st.close()

    def test_zero_or_large_batch_size_means_one_batch_and_no_hold(self):
        for size in (0, 7, 50):
            with tempfile.TemporaryDirectory() as t:
                s, st, rec, backups = run_scraper(make_cfg(t, max_products_per_session=size), FakeSession(), asins(7))
                self.assertEqual((s.batches_total, len(backups), rec.total, s.products_ok), (1, 1, 0, 7), size)
                self.assertEqual(backups[0][1], 1)                           # named "1_of_1"
                st.close()

    def test_duplicates_and_bad_inputs_do_not_become_batch_slots(self):
        with tempfile.TemporaryDirectory() as t:
            ids = asins(4)
            inputs = [ids[0], "https://www.amazon.com/dp/B0XXXXXXXX", ids[1], ids[0], "not a link", ids[2], ids[3]]
            s, st, rec, backups = run_scraper(make_cfg(t, max_products_per_session=2), FakeSession(), inputs)
            self.assertEqual(s.products_failed, 2)                           # the .com link and the junk line
            self.assertEqual([len(b[2]) for b in backups], [2, 2])           # 4 real products -> 2 batches of 2
            self.assertEqual(s.products_ok, 4)
            st.close()

    def test_a_failed_product_is_reported_but_its_batch_still_completes(self):
        with tempfile.TemporaryDirectory() as t:
            ids = asins(6)
            s, st, rec, backups = run_scraper(make_cfg(t), FakeSession(fail=[ids[1]]), ids)
            self.assertEqual((s.products_ok, s.products_failed, s.batches_done), (5, 1, 2))
            self.assertTrue(any(ids[1] in d for d in s.details))
            self.assertEqual(s.remaining, [])
            self.assertEqual(st.db.execute("SELECT COUNT(*) FROM runlog WHERE status='failed'").fetchone()[0], 1)
            st.close()


class Interruptions(unittest.TestCase):
    def test_stop_during_the_hold_keeps_batch_1_and_lists_the_rest(self):
        with tempfile.TemporaryDirectory() as t:
            ev = threading.Event()
            ids = asins(7)
            rec = Recorder()

            def sleep(seconds):                       # the user presses Stop 30 seconds into the hold
                rec.calls.append(seconds)
                if rec.total >= 30:
                    ev.set()
            rec_proxy = type("R", (), {"calls": rec.calls, "total": property(lambda self: rec.total), "__call__": lambda self, s: sleep(s)})()
            s, st, _, backups = run_scraper(make_cfg(t), FakeSession(), ids, stop_event=ev, rec=rec_proxy)
            self.assertIn("Stopped by user", s.stopped_early)
            self.assertEqual([(b[0], b[3]) for b in backups], [(1, False)])  # batch 1 saved; no empty partial file
            self.assertEqual(s.remaining, ids[3:])                           # products 4..7 are still to do
            self.assertEqual(s.batches_done, 1)
            self.assertEqual(rec.total, 30)
            st.close()

    def test_stop_in_the_middle_of_batch_2_saves_a_partial_backup(self):
        with tempfile.TemporaryDirectory() as t:
            ev = threading.Event()
            ids = asins(7)
            fake = FakeSession(on_fetch=lambda a: ev.set() if a == ids[4] else None)   # Stop while product 5 loads
            s, st, rec, backups = run_scraper(make_cfg(t), fake, ids, stop_event=ev)
            self.assertEqual([(b[0], b[3]) for b in backups], [(1, False), (2, True)])
            self.assertEqual(backups[1][2], ids[3:5])                        # products 4 and 5 were touched
            self.assertEqual(s.remaining, ids[4:])                           # 5 was interrupted, so it is redone
            self.assertEqual(s.products_ok, 4)
            st.close()

    def test_daily_budget_stops_with_a_partial_backup_and_remaining_links(self):
        with tempfile.TemporaryDirectory() as t:
            ids = asins(7)
            cfg = make_cfg(t, max_pages_per_day=5)                           # budget is spent while product 5 is finishing
            s, st, rec, backups = run_scraper(cfg, FakeSession(), ids)
            self.assertIn("Daily budget", s.stopped_early)
            self.assertEqual([(b[0], b[3]) for b in backups], [(1, False), (2, True)])
            self.assertEqual(backups[1][2], ids[3:5])
            self.assertEqual(s.remaining, ids[4:])                           # product 5 was cut short, so it is redone
            self.assertEqual(st.db.execute("SELECT status FROM runlog ORDER BY id DESC LIMIT 1").fetchone()[0], "stopped")
            st.close()

    def test_a_failing_backup_never_stops_the_run(self):
        with tempfile.TemporaryDirectory() as t:
            def broken(batch_no, total, a, partial):
                raise OSError("disk full")
            ids = asins(6)
            s, st, rec, _ = run_scraper(make_cfg(t), FakeSession(), ids, on_batch_done=broken)
            self.assertEqual((s.products_ok, s.batches_done, s.stopped_early), (6, 2, ""))
            self.assertEqual(sum("backup failed" in d for d in s.details), 2)
            self.assertEqual(sum(st.count_reviews(a) for a in ids), 18)      # data safe in SQLite
            st.close()


class JobWritesFiles(unittest.TestCase):
    def job(self, t, n, **cfg_kw):
        cfg = make_cfg(t, **cfg_kw)
        return Job(cfg, asins(n), session_factory=lambda c: Ctx(FakeSession())), cfg

    def sheets(self, path):
        wb = load_workbook(path)
        return wb.sheetnames, wb["Reviews"].max_row - 1, wb["Products"].max_row - 1

    def test_batch_files_have_the_requested_names_and_correct_contents(self):
        with tempfile.TemporaryDirectory() as t:
            job, cfg = self.job(t, 7, batch_pause_minutes=0)
            job.start()
            job.thread.join(30)
            self.assertEqual(job.status, "finished", job.error)
            names = [p.name for p in job.batch_files]
            self.assertEqual(names, ["Amazon Batch 1_of_3.xlsx", "Amazon Batch 2_of_3.xlsx", "Amazon Batch 3_of_3.xlsx"])
            self.assertTrue(job.run_dir.name.startswith("Amazon run "))
            self.assertTrue(all(p.parent == job.run_dir and p.stat().st_size > 0 for p in job.batch_files))
            self.assertEqual(self.sheets(job.batch_files[0]), (["Reviews", "Products", "Run log"], 9, 3))   # 3 products x 3 reviews
            self.assertEqual(self.sheets(job.batch_files[2])[1:], (3, 1))
            self.assertEqual(job.excel_path.name, "Amazon All Batches.xlsx")
            self.assertEqual(self.sheets(job.excel_path)[1:], (21, 7))
            self.assertEqual((job.batch_no, job.batches_total, job.remaining), (3, 3, []))

    def test_a_single_batch_run_makes_one_file_and_no_combined_copy(self):
        with tempfile.TemporaryDirectory() as t:
            job, cfg = self.job(t, 2)
            job.start()
            job.thread.join(30)
            self.assertEqual([p.name for p in job.batch_files], ["Amazon Batch 1_of_1.xlsx"])
            self.assertEqual(job.excel_path, job.batch_files[0])
            self.assertFalse((job.run_dir / "Amazon All Batches.xlsx").exists())

    def test_two_runs_never_overwrite_each_others_backups(self):
        with tempfile.TemporaryDirectory() as t:
            dirs = []
            for _ in range(2):
                job, cfg = self.job(t, 2)
                job.start()
                job.thread.join(30)
                dirs.append(job.run_dir)
                time.sleep(1.1)                                              # run folders are named to the second
            self.assertNotEqual(dirs[0], dirs[1])
            self.assertTrue(all((d / "Amazon Batch 1_of_1.xlsx").exists() for d in dirs))

    def test_job_shows_the_hold_and_stop_leaves_a_partial_combined_file(self):
        with tempfile.TemporaryDirectory() as t:
            job, cfg = self.job(t, 6, batch_pause_minutes=1)
            job.start()
            deadline = time.time() + 20
            while job.status != "holding" and time.time() < deadline:
                time.sleep(0.05)
            self.assertEqual(job.status, "holding")
            time.sleep(1.5)
            self.assertTrue(0 < job.hold_remaining < 60, job.hold_remaining)
            self.assertEqual((job.batch_no, job.hold_next, job.batches_total), (1, 2, 2))
            self.assertEqual([p.name for p in job.batch_files], ["Amazon Batch 1_of_2.xlsx"])
            t0 = time.time()
            job.stop()
            job.thread.join(10)
            self.assertFalse(job.is_active())
            self.assertLess(time.time() - t0, 5)                              # Stop is not stuck waiting out the hold
            self.assertEqual(job.status, "finished")
            self.assertIn("Stopped by user", job.summary.stopped_early)
            self.assertEqual(job.remaining, asins(6)[3:])
            self.assertEqual(job.excel_path.name, "Amazon All Batches (partial).xlsx")
            self.assertTrue(job.excel_path.exists())

    def test_status_returns_to_running_when_the_next_batch_begins(self):
        with tempfile.TemporaryDirectory() as t:
            job, cfg = self.job(t, 2)
            job.status = "holding"
            job._on_event({"kind": "batch_begin", "batch": 2, "batches": 2, "size": 1})
            self.assertEqual((job.status, job.batch_no, job.hold_remaining), ("running", 2, 0))


if __name__ == "__main__":
    unittest.main(verbosity=1)
