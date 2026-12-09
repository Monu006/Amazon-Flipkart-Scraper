"""Stopping, pausing, batching, backups and resume for the Flipkart scraper (offline, fake Flipkart)."""
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fk_fakes import (Clock, FakeFlipkart, Sleeps, card_text, holds, link, pids, run, settings)
from flipkart_reviews.core import SORTS
from flipkart_reviews.storage import Storage

ALL4 = list(SORTS)


def prod(claimed, count, sorts=ALL4, start=0, dates=None):
    spec = {"claimed": claimed, "reach": {s: (start, count) for s in sorts}}
    if dates:
        spec["dates"] = dates
    return spec


class SmartStopping(unittest.TestCase):
    def test_three_review_product_costs_four_pages_not_sixteen(self):
        with tempfile.TemporaryDirectory() as t:
            fake = FakeFlipkart({"P1": prod(3, 3)})
            s, st, sl, ev = run(settings(t), fake, [link("P1")])
            self.assertEqual(len(fake.calls), 4)                              # page 1 of each of the 4 sorts
            self.assertEqual({c[2] for c in fake.calls}, {1})
            self.assertEqual((s.products_ok, s.new_reviews, s.sightings, s.pages), (1, 3, 12, 4))
            row = st.db.execute("SELECT sorts FROM reviews LIMIT 1").fetchone()[0]
            self.assertEqual(row, "Most Recent, Most Helpful, Positive First, Negative First")   # every sort still recorded
            st.close()

    def test_skip_other_sorts_when_complete(self):
        with tempfile.TemporaryDirectory() as t:
            fake = FakeFlipkart({"P1": prod(3, 3)})
            s, st, sl, ev = run(settings(t, skip_sorts_when_complete=True), fake, [link("P1")])
            self.assertEqual(len(fake.calls), 1)
            self.assertEqual(s.new_reviews, 3)
            self.assertIn("other sorts skipped", st.db.execute("SELECT message FROM runlog WHERE status='ok'").fetchone()[0])
            st.close()

    def test_skip_does_not_trigger_when_the_first_sort_did_not_read_everything(self):
        with tempfile.TemporaryDirectory() as t:
            fake = FakeFlipkart({"P1": prod(500, 25)})                         # claims 500, only 25 reachable
            s, st, sl, ev = run(settings(t, skip_sorts_when_complete=True), fake, [link("P1")])
            self.assertEqual({c[1] for c in fake.calls}, set(ALL4))            # all four sorts were read
            st.close()

    def test_product_with_no_written_reviews_costs_one_page(self):
        with tempfile.TemporaryDirectory() as t:
            fake = FakeFlipkart({"P0": {"claimed": 0, "reach": {}}})
            s, st, sl, ev = run(settings(t), fake, [link("P0")])
            self.assertEqual(len(fake.calls), 1)                               # no retry, no other sorts
            self.assertEqual((s.products_ok, s.pages), (1, 1))
            self.assertIn("no written reviews", st.db.execute("SELECT message FROM runlog").fetchone()[0])
            st.close()

    def test_end_of_list_is_an_empty_page_after_one_re_read(self):
        with tempfile.TemporaryDirectory() as t:
            fake = FakeFlipkart({"P1": prod(500, 25, sorts=["MOST_RECENT"])})
            s, st, sl, ev = run(settings(t, sorts=["MOST_RECENT"]), fake, [link("P1")])
            pages = [c[2] for c in fake.calls]
            self.assertEqual(pages, [1, 2, 3, 4, 4])                           # 25 reviews = 3 pages; empty page 4 read twice
            self.assertEqual(s.new_reviews, 25)
            st.close()

    def test_a_slow_page_that_first_looks_empty_is_recovered(self):
        with tempfile.TemporaryDirectory() as t:
            fake = FakeFlipkart({"P1": prod(500, 25, sorts=["MOST_RECENT"])}, flaky_empty={("P1", "MOST_RECENT", 2): 1})
            s, st, sl, ev = run(settings(t, sorts=["MOST_RECENT"]), fake, [link("P1")])
            self.assertEqual(s.new_reviews, 25)                                # page 2 was re-read and kept
            self.assertIn(3, sl.calls)                                         # the short wait before the re-read
            st.close()

    def test_repeated_pages_end_a_sort_after_the_dry_limit(self):
        with tempfile.TemporaryDirectory() as t:
            class Repeat(FakeFlipkart):
                def read_page(self, url):
                    d = super().read_page(url.replace("page=", "p="))          # every page = page 1
                    return d
            fake = Repeat({"P1": prod(500, 10, sorts=["NEGATIVE_FIRST"])})
            s, st, sl, ev = run(settings(t, sorts=["NEGATIVE_FIRST"], stop_after_dry_pages=3), fake, [link("P1")])
            self.assertEqual(len(fake.calls), 4)                               # 1 with new cards + 3 repeats
            st.close()

    def test_page_cap(self):
        with tempfile.TemporaryDirectory() as t:
            fake = FakeFlipkart({"P1": prod(5000, 1000, sorts=["MOST_HELPFUL"])})
            s, st, sl, ev = run(settings(t, sorts=["MOST_HELPFUL"], max_pages_per_sort=6), fake, [link("P1")])
            self.assertEqual(len(fake.calls), 6)
            st.close()

    def test_most_recent_stops_at_reviews_older_than_the_months_limit(self):
        with tempfile.TemporaryDirectory() as t:
            ages = lambda i: "%d days ago" % (i * 4) if i < 60 else "%d months ago" % (2 + i // 10)   # ~3 per page of 12 days
            # 1 month limit (30 d) + 31 d margin = 61 d. Reviews 0-14 are <= 56 d, review 15+ is > 60 d.
            fake = FakeFlipkart({"P1": {"claimed": 900, "reach": {"MOST_RECENT": (0, 300)},
                                        "dates": lambda i: "%d days ago" % (i * 6)}})
            s, st, sl, ev = run(settings(t, sorts=["MOST_RECENT"], months=1), fake, [link("P1")])
            pages = [c[2] for c in fake.calls]
            self.assertEqual(max(pages), 3)                                    # page 3 = reviews 20-29 = 120+ days: stop
            self.assertIn("older than 1 months", st.db.execute("SELECT message FROM runlog").fetchone()[0])
            st.close()
            # the same product with the early stop switched off reads on
            with tempfile.TemporaryDirectory() as t2:
                fake2 = FakeFlipkart({"P1": {"claimed": 900, "reach": {"MOST_RECENT": (0, 300)},
                                             "dates": lambda i: "%d days ago" % (i * 6)}})
                run(settings(t2, sorts=["MOST_RECENT"], months=1, stop_recent_by_age=False, max_pages_per_sort=15), fake2, [link("P1")])
                self.assertEqual(max(c[2] for c in fake2.calls), 15)

    def test_age_stop_only_applies_to_most_recent_and_needs_a_months_limit(self):
        with tempfile.TemporaryDirectory() as t:
            old = lambda i: "2 years ago"
            fake = FakeFlipkart({"P1": {"claimed": 900, "reach": {"MOST_HELPFUL": (0, 300)}, "dates": old}})
            run(settings(t, sorts=["MOST_HELPFUL"], months=1, max_pages_per_sort=5), fake, [link("P1")])
            self.assertEqual(max(c[2] for c in fake.calls), 5)                 # other sorts are not ordered by date
        with tempfile.TemporaryDirectory() as t:
            old = lambda i: "2 years ago"
            fake = FakeFlipkart({"P1": {"claimed": 900, "reach": {"MOST_RECENT": (0, 300)}, "dates": old}})
            run(settings(t, sorts=["MOST_RECENT"], months=0, max_pages_per_sort=5), fake, [link("P1")])
            self.assertEqual(max(c[2] for c in fake.calls), 5)                 # months = 0: no early stop

    def test_blocked_page_fails_the_product_and_two_in_a_row_stop_the_run(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(4)
            fake = FakeFlipkart({ids[2]: prod(3, 3), ids[3]: prod(3, 3)}, blank_pids=[ids[0], ids[1]])
            s, st, sl, ev = run(settings(t), fake, [link(p) for p in ids])
            self.assertIn("Two products in a row", s.stopped_early)
            self.assertEqual(s.products_failed, 2)
            self.assertEqual(s.failed_inputs, [link(ids[0]), link(ids[1])])
            self.assertEqual(s.remaining, [link(p) for p in ids[1:]])          # product 2 was not finished, 3 and 4 not started
            self.assertEqual(s.retry_list(), [link(ids[0]), link(ids[1]), link(ids[2]), link(ids[3])])
            self.assertTrue(list(Path(t, "dbg").glob("*_page1.html")))
            st.close()

    def test_one_blocked_page_does_not_stop_the_run(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(3)
            fake = FakeFlipkart({ids[0]: prod(3, 3), ids[2]: prod(3, 3)}, blank_pids=[ids[1]])
            s, st, sl, ev = run(settings(t), fake, [link(p) for p in ids])
            self.assertEqual((s.products_ok, s.products_failed, s.stopped_early), (2, 1, ""))
            st.close()

    def test_browser_error_and_bad_links_are_reported_not_fatal(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(3)
            fake = FakeFlipkart({ids[0]: prod(3, 3), ids[2]: prod(3, 3)}, fail_pids=[ids[1]])
            inputs = [link(ids[0]), "https://www.amazon.in/dp/B0XXXXXXXX", link(ids[1]), link(ids[2]), link(ids[0])]
            s, st, sl, ev = run(settings(t), fake, inputs)
            self.assertEqual((s.products_ok, s.products_failed), (2, 2))       # the .in link and the browser error
            self.assertEqual(s.failed_inputs, [link(ids[1])])                  # only the retry-worthy one
            st.close()


class Pauses(unittest.TestCase):
    def test_pause_after_a_product_follows_its_pages(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(3)
            fake = FakeFlipkart({ids[0]: prod(3, 3), ids[1]: prod(500, 25, sorts=["MOST_RECENT"]), ids[2]: prod(3, 3)})
            s = settings(t, sorts=["MOST_RECENT"], product_delay_per_page=2, product_delay_cap=45, product_delay_min=6, product_delay_max=6)
            summ, st, sl, ev = run(s, fake, [link(p) for p in ids])
            # product 1: 1 page -> 6 s. product 2: pages 1,2,3 + empty page 4 read twice = 5 pages -> 6 + 2*4 = 14 s
            self.assertEqual(sl.calls[0], 6)
            self.assertIn(14, sl.calls)
            st.close()

    def test_the_cap_and_the_flat_default(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(2)
            fake = FakeFlipkart({ids[0]: prod(5000, 1000, sorts=["MOST_HELPFUL"]), ids[1]: prod(3, 3)})
            s = settings(t, sorts=["MOST_HELPFUL"], max_pages_per_sort=15, product_delay_per_page=2, product_delay_cap=20,
                         product_delay_min=6, product_delay_max=6)
            summ, st, sl, ev = run(s, fake, [link(p) for p in ids])
            self.assertIn(20, sl.calls)                                         # 6 + 2*14 = 34, capped at 20
            st.close()
        with tempfile.TemporaryDirectory() as t:
            fake = FakeFlipkart({ids[0]: prod(5000, 1000, sorts=["MOST_HELPFUL"]), ids[1]: prod(3, 3)})
            s = settings(t, sorts=["MOST_HELPFUL"], max_pages_per_sort=15)      # per_page = 0 -> flat 10 s
            summ, st, sl, ev = run(s, fake, [link(p) for p in ids])
            self.assertEqual(sl.calls[-1], 10)
            st.close()

    def test_page_and_sort_pauses_are_taken_between_pages_and_sorts(self):
        with tempfile.TemporaryDirectory() as t:
            fake = FakeFlipkart({"P1": prod(500, 25, sorts=["MOST_RECENT", "MOST_HELPFUL"])})
            s = settings(t, sorts=["MOST_RECENT", "MOST_HELPFUL"], page_delay_min=7, page_delay_max=7, sort_delay_min=9, sort_delay_max=9)
            summ, st, sl, ev = run(s, fake, [link("P1")])
            self.assertEqual(sl.calls.count(9), 1)                              # one gap between the two sorts
            self.assertGreaterEqual(sl.calls.count(7), 4)
            st.close()


class BatchesAndBackups(unittest.TestCase):
    def backups(self):
        got = []
        def cb(batch_no, total, p, partial):
            got.append((batch_no, total, list(p), partial))
            return Path("Flipkart Batch %d_of_%d%s.xlsx" % (batch_no, total, " (partial)" if partial else ""))
        return got, cb

    def test_seven_products_batch_of_three(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(7)
            fake = FakeFlipkart({p: prod(3, 3) for p in ids})
            got, cb = self.backups()
            s, st, sl, ev = run(settings(t, products_per_batch=3, batch_pause_minutes=5), fake, [link(p) for p in ids], on_batch_done=cb)
            self.assertEqual([(b[0], b[1], len(b[2]), b[3]) for b in got], [(1, 3, 3, False), (2, 3, 3, False), (3, 3, 1, False)])
            self.assertEqual(got[1][2], ids[3:6])
            self.assertEqual((s.products_ok, s.batches_done, s.stopped_early, s.remaining), (7, 3, "", []))
            self.assertEqual(holds(ev), [300, 300])                             # no hold after the last batch
            st.close()

    def test_hold_shrinks_for_light_batches_and_is_full_for_heavy_ones(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(6)
            fake = FakeFlipkart({p: prod(3, 3) for p in ids})                  # 4 pages per product = 12 per batch of 3
            s, st, sl, ev = run(settings(t, products_per_batch=3, batch_pause_minutes=10, batch_pause_full_pages=60),
                                fake, [link(p) for p in ids])
            self.assertEqual(holds(ev), [120])                                  # 600 * 12/60
            st.close()
        with tempfile.TemporaryDirectory() as t:
            ids = pids(6)
            fake = FakeFlipkart({p: prod(3, 3) for p in ids})
            s, st, sl, ev = run(settings(t, products_per_batch=3, batch_pause_minutes=10, batch_pause_full_pages=6),
                                fake, [link(p) for p in ids])
            self.assertEqual(holds(ev), [600])

    def test_random_hold_range(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(10)
            fake = FakeFlipkart({p: prod(3, 3) for p in ids})
            s, st, sl, ev = run(settings(t, products_per_batch=2, batch_pause_minutes=4, batch_pause_max_minutes=9),
                                fake, [link(p) for p in ids])
            h = holds(ev)
            self.assertEqual(len(h), 4)
            self.assertTrue(all(240 <= x <= 540 for x in h), h)
            self.assertGreater(len(set(h)), 1)
            st.close()

    def test_stop_during_the_hold_keeps_batch_1_and_lists_the_rest(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(7)
            fake = FakeFlipkart({p: prod(3, 3) for p in ids})
            ev = threading.Event()
            sl = Sleeps()
            def sleep(sec):
                sl.calls.append(sec)
                if sl.total >= 40:
                    ev.set()
            got, cb = self.backups()
            s, st, _, events = run(settings(t, products_per_batch=3), fake, [link(p) for p in ids], stop_event=ev, on_batch_done=cb, sleep=sleep)
            self.assertIn("Stopped by user", s.stopped_early)
            self.assertEqual([(b[0], b[3]) for b in got], [(1, False)])         # batch 1 saved, no empty partial
            self.assertEqual(s.remaining, [link(p) for p in ids[3:]])
            st.close()

    def test_stop_in_the_middle_of_a_batch_saves_a_partial_backup(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(7)
            ev = threading.Event()
            class StopAt(FakeFlipkart):
                def read_page(self, url):
                    if ids[4] in url:
                        ev.set()
                    return super().read_page(url)
            fake = StopAt({p: prod(3, 3) for p in ids})
            got, cb = self.backups()
            s, st, sl, events = run(settings(t, products_per_batch=3), fake, [link(p) for p in ids], stop_event=ev, on_batch_done=cb)
            self.assertEqual([(b[0], b[3]) for b in got], [(1, False), (2, True)])
            self.assertEqual(got[1][2], ids[3:5])
            self.assertEqual(s.remaining, [link(p) for p in ids[4:]])          # the interrupted product is redone
            st.close()

    def test_daily_budget_stops_with_a_partial_backup(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(7)
            fake = FakeFlipkart({p: prod(3, 3) for p in ids})
            got, cb = self.backups()
            s, st, sl, events = run(settings(t, products_per_batch=3, max_pages_per_day=22), fake, [link(p) for p in ids], on_batch_done=cb)
            self.assertIn("Daily budget", s.stopped_early)
            self.assertEqual([(b[0], b[3]) for b in got], [(1, False), (2, True)])
            self.assertEqual(s.remaining, [link(p) for p in ids[5:]])
            st.close()

    def test_a_failing_backup_never_stops_the_run(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(6)
            fake = FakeFlipkart({p: prod(3, 3) for p in ids})
            def broken(*a):
                raise OSError("disk full")
            s, st, sl, ev = run(settings(t, products_per_batch=3), fake, [link(p) for p in ids], on_batch_done=broken)
            self.assertEqual((s.products_ok, s.batches_done, s.stopped_early), (6, 2, ""))
            self.assertEqual(sum("backup failed" in d for d in s.details), 2)
            self.assertEqual(st.db.execute("SELECT COUNT(*) FROM reviews").fetchone()[0], 18)
            st.close()


class BudgetsAndResume(unittest.TestCase):
    def test_hourly_budget_waits_on_a_virtual_clock(self):
        with tempfile.TemporaryDirectory() as t:
            clock = Clock()
            ids = pids(40)
            fake = FakeFlipkart({p: prod(3, 3) for p in ids}, clock=clock, load_s=2.0)
            s = settings(t, max_pages_per_hour=60, sorts=["MOST_RECENT"], product_delay_min=1, product_delay_max=1)
            summ, st, sl, ev = run(s, fake, [link(p) for p in ids], clock=clock, sleep=clock.sleep)
            self.assertEqual(summ.products_ok, 40)
            stamps = [r[0] for r in st.db.execute("SELECT ts FROM page_log ORDER BY ts")]
            self.assertEqual(len(stamps), 40)
            for i in range(60, len(stamps)):                                    # never more than 60 pages in any hour
                pass
            worst = max(sum(1 for x in stamps if a <= x < a + 3600) for a in stamps)
            self.assertLessEqual(worst, 60)
            st.close()
        with tempfile.TemporaryDirectory() as t:                                # the budget really bites at 25 pages/hour
            clock = Clock()
            fake = FakeFlipkart({p: prod(3, 3) for p in pids(40)}, clock=clock, load_s=2.0)
            s = settings(t, max_pages_per_hour=25, sorts=["MOST_RECENT"], product_delay_min=1, product_delay_max=1)
            summ, st, sl, ev = run(s, fake, [link(p) for p in pids(40)], clock=clock, sleep=clock.sleep)
            stamps = [r[0] for r in st.db.execute("SELECT ts FROM page_log ORDER BY ts")]
            self.assertLessEqual(max(sum(1 for x in stamps if a <= x < a + 3600) for a in stamps), 25)
            self.assertGreater(stamps[-1] - stamps[0], 3600)                    # 40 pages at 25/h needs over an hour
            st.close()

    def test_skip_products_finished_recently(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(5)
            fake = FakeFlipkart({p: prod(3, 3) for p in ids})
            run(settings(t), fake, [link(p) for p in ids[:3]])                  # first run: products 1-3 finish
            fake2 = FakeFlipkart({p: prod(3, 3) for p in ids})
            s, st, sl, ev = run(settings(t, skip_done_within_hours=24), fake2, [link(p) for p in ids])
            self.assertEqual((s.products_skipped, s.products_ok), (3, 2))
            self.assertEqual({c[0] for c in fake2.calls}, set(ids[3:]))
            self.assertEqual(s.pids, ids[3:])                                   # skipped ones are not re-exported
            # an old finish does not count
            st.db.execute("UPDATE runlog SET ts='2020-01-01 00:00:00'")
            st.db.commit()
            self.assertFalse(st.finished_recently(ids[0], 24))
            self.assertFalse(st.finished_recently(ids[0], 0))
            st.close()

    def test_only_products_that_finished_ok_are_skipped(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(2)
            run(settings(t), FakeFlipkart({ids[0]: prod(3, 3)}, blank_pids=[ids[1]]), [link(p) for p in ids])   # 2nd fails
            fake = FakeFlipkart({p: prod(3, 3) for p in ids})
            s, st, sl, ev = run(settings(t, skip_done_within_hours=24), fake, [link(p) for p in ids])
            self.assertEqual((s.products_skipped, s.products_ok), (1, 1))
            self.assertEqual({c[0] for c in fake.calls}, {ids[1]})
            st.close()

    def test_a_stopped_run_can_be_resumed_by_pasting_the_same_list(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(6)
            ev = threading.Event()
            class StopAt(FakeFlipkart):
                def read_page(self, url):
                    if ids[3] in url:
                        ev.set()
                    return super().read_page(url)
            first, st, sl, events = run(settings(t), StopAt({p: prod(3, 3) for p in ids}), [link(p) for p in ids], stop_event=ev)
            self.assertEqual(first.products_ok, 3)
            st.close()
            fake = FakeFlipkart({p: prod(3, 3) for p in ids})
            second, st, sl, events = run(settings(t, skip_done_within_hours=24), fake, [link(p) for p in ids])
            self.assertEqual((second.products_skipped, second.products_ok), (3, 3))
            self.assertEqual(st.db.execute("SELECT COUNT(*) FROM reviews").fetchone()[0], 18)    # nothing lost, nothing doubled
            st.close()

    def test_storage_indexes_and_clock_injection(self):
        with tempfile.TemporaryDirectory() as t:
            st = Storage(Path(t) / "x.db")
            names = {r[0] for r in st.db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
            self.assertIn("idx_hits_pid_fp", names)
            self.assertIn("idx_runlog_pid", names)
            st.record_page(1000.0)
            st.record_page(1500.0)
            self.assertEqual(st.pages_since(600, now=1700.0), 1)
            self.assertEqual(st.oldest_page_since(600, now=1700.0), 1500.0)
            st.db.execute("INSERT INTO page_log VALUES(1.0)")                    # an ancient row is pruned on the next open
            st.close()
            st = Storage(Path(t) / "x.db")
            self.assertEqual(st.db.execute("SELECT COUNT(*) FROM page_log WHERE ts=1.0").fetchone()[0], 0)
            st.close()


if __name__ == "__main__":
    unittest.main(verbosity=1)
