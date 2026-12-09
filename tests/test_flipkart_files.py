"""Excel export on a big list, the job runner's files and countdown, and the page-reading logic (offline)."""
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from openpyxl import load_workbook

from fk_fakes import FakeFlipkart, link, pids
from flipkart_reviews.browser import settled_read
from flipkart_reviews.core import SORTS
from flipkart_reviews.exporter import build_frames, export_excel
from flipkart_reviews.job import FlipkartJob
from flipkart_reviews.storage import Storage
from fk_fakes import settings

ALL4 = list(SORTS)


def prod(claimed, count):
    return {"claimed": claimed, "reach": {s: (0, count) for s in ALL4}}


class Ctx:
    """Context-manager wrapper so FakeFlipkart looks like FlipkartSession."""

    def __init__(self, fake):
        self.fake = fake

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read_page(self, url):
        return self.fake.read_page(url)

    def page_html(self):
        return self.fake.page_html()


def fill_db(path, n_products, per_product, sightings=2):
    """A database shaped like a big run, built directly (fast)."""
    st = Storage(path)
    now = "2026-12-01 10:00:00"
    for i in range(n_products):
        pid = "P%05d" % i
        st.db.execute("INSERT INTO products VALUES(?,?,?,?,?,?)", (pid, "link", "Product " + str(i), 100, per_product, now))
        for j in range(per_product):
            fp = "%s-%d" % (pid, j)
            st.db.execute("INSERT INTO reviews VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (pid, fp, 4.0, "t", "v", "b", 0, "n", "c", 1, 0, None, "3 days ago", 3, "2026-11-28",
                           "Most Recent, Negative First", "Most Recent", 1, now, now))
            for _ in range(sightings):
                st.db.execute("INSERT INTO hits VALUES(?,?,?,?,?)", (pid, fp, "Most Recent", 1, now))
        st.db.execute("INSERT INTO runlog(ts,input,pid,status,new_reviews,sightings,pages,message) VALUES(?,?,?,?,?,?,?,?)",
                      (now, "link", pid, "ok", per_product, per_product * sightings, 4, "m"))
    st.db.execute("INSERT INTO runlog(ts,input,pid,status,new_reviews,sightings,pages,message) VALUES('2026-12-01 09:00:00','bad','','failed',0,0,0,'bad link')")
    st.db.commit()
    st.close()


class ExporterOnBigLists(unittest.TestCase):
    def test_export_of_more_than_999_products_uses_no_placeholders(self):
        with tempfile.TemporaryDirectory() as t:
            db = Path(t) / "big.db"
            fill_db(db, 1100, 3)
            ids = ["P%05d" % i for i in range(1100)]
            frames = build_frames(db, ids, 0)                                  # 1100 > the old 999-placeholder limit
            self.assertEqual((len(frames["Reviews"]), len(frames["Products"])), (3300, 1100))
            self.assertEqual(int(frames["Products"]["Unique reviews in this export"].sum()), 3300)
            self.assertEqual(int(frames["Reviews"]["Times seen"].min()), 2)

    def test_run_log_lists_only_the_products_in_the_file(self):
        with tempfile.TemporaryDirectory() as t:
            db = Path(t) / "b.db"
            fill_db(db, 10, 2)
            sub = build_frames(db, ["P00001", "P00002"], 0)
            self.assertEqual(sorted(sub["Run log"]["Product code (PID)"]), ["P00001", "P00002"])
            self.assertEqual(len(build_frames(db, None, 0)["Run log"]), 11)       # everything incl. the bad-link row

    def test_batch_file_and_months_filter(self):
        with tempfile.TemporaryDirectory() as t:
            db = Path(t) / "b.db"
            fill_db(db, 5, 4)
            path = export_excel(str(db), t, ["P00000", "P00003"], 0, path=Path(t) / "run" / "Flipkart Batch 1_of_2.xlsx")
            wb = load_workbook(path)
            self.assertEqual(wb.sheetnames, ["Reviews", "Products", "Run log"])
            self.assertEqual((wb["Reviews"].max_row - 1, wb["Products"].max_row - 1), (8, 2))
            st = sqlite3.connect(str(db))
            st.execute("UPDATE reviews SET approx_date='2020-01-01' WHERE pid='P00000'")
            st.commit(); st.close()
            self.assertEqual(len(build_frames(db, ["P00000", "P00003"], 12)["Reviews"]), 4)     # old ones dropped by months

    def test_the_index_makes_the_export_fast(self):
        with tempfile.TemporaryDirectory() as t:
            db = Path(t) / "perf.db"
            fill_db(db, 250, 40, sightings=3)                                   # 10,000 reviews, 30,000 sightings
            ids = ["P%05d" % i for i in range(250)]
            t0 = time.time(); build_frames(db, ids, 0); with_index = time.time() - t0
            con = sqlite3.connect(str(db)); con.execute("DROP INDEX idx_hits_pid_fp"); con.commit(); con.close()
            t0 = time.time(); build_frames(db, ids, 0); without = time.time() - t0
            print("\n   export of 10,000 reviews: %.2f s with the index, %.2f s without (x%.0f slower)" % (with_index, without, without / max(with_index, 0.001)))
            self.assertLess(with_index, 5.0)
            self.assertGreater(without, with_index * 5)


class JobFiles(unittest.TestCase):
    def job(self, t, n, **kw):
        ids = pids(n)
        fake = FakeFlipkart({p: prod(3, 3) for p in ids})
        kw.setdefault("product_delay_min", 0)                       # the job really waits, so no product pause here
        kw.setdefault("product_delay_max", 0)
        s = settings(t, **kw)
        return FlipkartJob(s, [link(p) for p in ids], session_factory=lambda cfg: Ctx(fake)), s, ids

    def sheets(self, path):
        wb = load_workbook(path)
        return wb["Reviews"].max_row - 1, wb["Products"].max_row - 1

    def test_batch_files_have_the_requested_names_and_contents(self):
        with tempfile.TemporaryDirectory() as t:
            job, s, ids = self.job(t, 7, products_per_batch=3, batch_pause_minutes=0)
            job.start(); job.thread.join(40)
            self.assertEqual(job.status, "finished", job.error)
            self.assertEqual([p.name for p in job.batch_files],
                             ["Flipkart Batch 1_of_3.xlsx", "Flipkart Batch 2_of_3.xlsx", "Flipkart Batch 3_of_3.xlsx"])
            self.assertTrue(job.run_dir.name.startswith("Flipkart run "))
            self.assertTrue(all(p.parent == job.run_dir and p.stat().st_size > 0 for p in job.batch_files))
            self.assertEqual(self.sheets(job.batch_files[0]), (9, 3))
            self.assertEqual(self.sheets(job.batch_files[2]), (3, 1))
            self.assertEqual(job.excel_path.name, "Flipkart All Batches.xlsx")
            self.assertEqual(self.sheets(job.excel_path), (21, 7))
            self.assertEqual((job.batch_no, job.batches_total, job.retry), (3, 3, []))

    def test_single_batch_makes_one_file_and_no_combined_copy(self):
        with tempfile.TemporaryDirectory() as t:
            job, s, ids = self.job(t, 2)
            job.start(); job.thread.join(30)
            self.assertEqual([p.name for p in job.batch_files], ["Flipkart Batch 1_of_1.xlsx"])
            self.assertEqual(job.excel_path, job.batch_files[0])
            self.assertFalse((job.run_dir / "Flipkart All Batches.xlsx").exists())

    def test_countdown_then_stop_leaves_a_partial_combined_file_and_the_links_left(self):
        with tempfile.TemporaryDirectory() as t:
            job, s, ids = self.job(t, 6, products_per_batch=3, batch_pause_minutes=1)
            job.start()
            t0 = time.time()
            while job.status != "holding" and time.time() - t0 < 20:
                time.sleep(0.05)
            self.assertEqual(job.status, "holding")
            time.sleep(1.5)
            self.assertTrue(0 < job.hold_remaining < 60, job.hold_remaining)
            self.assertEqual((job.batch_no, job.hold_next, job.batches_total), (1, 2, 2))
            self.assertEqual([p.name for p in job.batch_files], ["Flipkart Batch 1_of_2.xlsx"])
            t1 = time.time()
            job.stop(); job.thread.join(10)
            self.assertFalse(job.is_active())
            self.assertLess(time.time() - t1, 5)
            self.assertIn("Stopped by user", job.summary.stopped_early)
            self.assertEqual(job.retry, [link(p) for p in ids[3:]])
            self.assertEqual(job.excel_path.name, "Flipkart All Batches (partial).xlsx")
            self.assertTrue(job.excel_path.exists())

    def test_everything_skipped_makes_no_excel(self):
        with tempfile.TemporaryDirectory() as t:
            job, s, ids = self.job(t, 2)
            job.start(); job.thread.join(30)
            job2, s2, _ = self.job(t, 2, skip_done_within_hours=24)
            job2.start(); job2.thread.join(30)
            self.assertEqual(job2.status, "finished", job2.error)
            self.assertEqual((job2.skipped, job2.excel_path, job2.batch_files), (2, None, []))

    def test_errors_are_reported_not_raised(self):
        with tempfile.TemporaryDirectory() as t:
            def boom(cfg):
                raise RuntimeError("chrome missing")
            job = FlipkartJob(settings(t), [link("P1")], session_factory=boom).start()
            job.thread.join(10)
            self.assertEqual(job.status, "error")
            self.assertIn("chrome missing", job.error)


class FakePage:
    """evaluate() returns the next scripted read; wait_for_timeout() records the time passed."""

    def __init__(self, reads):
        self.reads, self.i, self.waits = reads, 0, []

    def evaluate(self, js):
        r = self.reads[min(self.i, len(self.reads) - 1)]
        self.i += 1
        return r

    def wait_for_timeout(self, ms):
        self.waits.append(ms)


def read(n, line="27,195 ratings and 2,681 reviews"):
    return {"cards": ["c%d" % i for i in range(n)], "count_line": line if n or line else "", "title": "t"}


class SettledRead(unittest.TestCase):
    def test_a_populated_page_is_read_after_one_short_settle(self):
        p = FakePage([read(10), read(10)])
        data = settled_read(p, "js")
        self.assertEqual((len(data["cards"]), p.waits), (10, [700]))          # 0.7 s instead of the old fixed 4.5 s

    def test_a_list_that_is_still_growing_is_read_again(self):
        p = FakePage([read(6), read(10), read(10)])
        self.assertEqual((len(settled_read(p, "js")["cards"]), p.waits), (10, [700, 700]))

    def test_a_slow_page_is_polled_until_the_cards_appear(self):
        p = FakePage([read(0), read(0), read(0), read(0), read(10), read(10)])
        data = settled_read(p, "js")
        self.assertEqual(len(data["cards"]), 10)
        self.assertEqual(p.waits, [500, 500, 500, 500, 700])

    def test_an_empty_page_with_its_summary_returns_after_3_5_seconds(self):
        p = FakePage([read(0)])
        data = settled_read(p, "js")
        self.assertEqual((data["cards"], sum(p.waits)), ([], 3500))

    def test_a_blank_page_gives_up_after_ten_seconds(self):
        p = FakePage([read(0, line="")])
        data = settled_read(p, "js")
        self.assertEqual((data["cards"], sum(p.waits)), ([], 10000))

    def test_a_redrawing_list_never_returns_fewer_cards(self):
        p = FakePage([read(10), read(7)])
        self.assertEqual(len(settled_read(p, "js")["cards"]), 10)

    def test_it_always_terminates(self):
        p = FakePage([read(5 + k) for k in range(20)])
        self.assertEqual(len(settled_read(p, "js")["cards"]), 8)              # 5 -> 8 after the 3 allowed re-reads
        self.assertEqual(len(p.waits), 3)


if __name__ == "__main__":
    unittest.main(verbosity=1)
