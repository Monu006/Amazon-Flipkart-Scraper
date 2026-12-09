"""Tests for pauses that follow the work done. Offline: a fake browser, no waiting (sleeps are recorded).
Run from the project folder:  python -m unittest discover -s tests -p "test_cost_pacing.py" -v
"""
import random
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from amazon_reviews.config import Config, load_config
from amazon_reviews.pacing import Pacer
from amazon_reviews.scraper import Scraper
from amazon_reviews.storage import Storage

HEADER = '<a data-hook="product-link">Test product</a>'


def asins(n):
    return ["B0%08d" % i for i in range(1, n + 1)]


def review_li(rid):
    return ('<li id="%s" data-hook="review"><span data-hook="review-date">Reviewed in India on 27 October 2026</span></li>' % rid)


class PagedSession:
    """loads[asin] = how many page loads the product costs (1 = a single page, n = n-1 'Show more' clicks).
    empty = products with no reviews; fail = products whose page raises an error."""

    def __init__(self, loads=None, empty=(), fail=()):
        self.loads, self.empty, self.fail = loads or {}, set(empty), set(fail)
        self.all, self.shown, self.last_html, self.url = [], 0, "", ""

    def fetch(self, url):
        asin = url.split("/customer-reviews/")[1].split("/")[0]
        if asin in self.fail:
            raise RuntimeError("simulated browser error")
        n = self.loads.get(asin, 1)
        total = 0 if asin in self.empty else (3 if n == 1 else 10 * n)
        self.all = [review_li(asin + "R" + str(i)) for i in range(total)]
        self.shown = min(10, total)
        self.last_html = HEADER + "<ul>" + "".join(self.all[:self.shown]) + "</ul>"
        self.url = "https://www.amazon.in/portal/customer-reviews/" + asin + "/"
        return self.last_html, self.url

    def reviews_html_from(self, start):
        return self.all[start:self.shown]

    def show_more(self):
        if self.shown >= len(self.all):
            return "no_button"
        self.shown = min(self.shown + 10, len(self.all))
        return "clicked"

    def snapshot(self):
        return self.last_html, self.url

    def wait_for_human(self, reason):
        return True

    def resolve_short(self, url):
        return "B0SHORT123"


class Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, seconds):
        self.calls.append(seconds)

    @property
    def total(self):
        return sum(self.calls)


def cfg_for(tmp, **kw):
    c = Config(db_path=str(Path(tmp) / "r.db"), output_dir=str(tmp), debug_dir=str(Path(tmp) / "dbg"),
               page_delay_min=0, page_delay_max=0, product_delay_min=10, product_delay_max=10,
               long_break_every_pages=0, max_pages_per_hour=0, max_pages_per_day=0,
               max_products_per_session=0, batch_pause_minutes=10)
    for k, v in kw.items():
        setattr(c, k, v)
    return c


def run(cfg, session, inputs, seed=None, stop_event=None):
    st = Storage(cfg.db_path)
    rec, events = Recorder(), []
    pacer = Pacer(cfg, st, sleep=rec, rng=random.Random(seed) if seed is not None else random)
    s = Scraper(cfg, st, session, pacer, on_event=events.append, stop_event=stop_event).run(inputs)
    st.close()
    return s, rec, events


def holds(events):
    """First countdown value of every hold = the length of that hold in seconds."""
    seen, out = set(), []
    for e in events:
        if e["kind"] == "batch_hold" and e["next_batch"] not in seen:
            seen.add(e["next_batch"])
            out.append(e["remaining"])
    return out


class PacerUnit(unittest.TestCase):
    def pacer(self, **kw):
        c = Config(product_delay_min=6, product_delay_max=12, product_delay_per_page=2, product_delay_cap=45, **kw)
        rec = Recorder()
        return Pacer(c, None, sleep=rec, rng=random.Random(5)), rec

    def test_light_products_get_the_short_pause(self):
        p, rec = self.pacer()
        for _ in range(300):
            p.product_pause(1)
        self.assertTrue(all(6 <= x <= 12 for x in rec.calls))
        self.assertGreater(len(set(round(x, 3) for x in rec.calls)), 250)       # random every time

    def test_each_extra_page_adds_and_the_cap_holds(self):
        p, rec = self.pacer()
        for pages in (1, 5, 11, 30, 500):
            p.product_pause(pages)
        r = rec.calls
        self.assertTrue(6 <= r[0] <= 12)
        self.assertTrue(6 + 8 <= r[1] <= 12 + 8)                                 # 4 extra pages = +8 s
        self.assertTrue(6 + 20 <= r[2] <= 12 + 20)
        self.assertEqual((r[3], r[4]), (45, 45))                                 # capped

    def test_old_behaviour_is_the_default(self):
        c = Config(product_delay_min=20, product_delay_max=45)                   # per_page = 0 by default
        rec = Recorder()
        p = Pacer(c, None, sleep=rec, rng=random.Random(1))
        for pages in (None, 1, 8, 100):
            p.product_pause(pages)
        self.assertTrue(all(20 <= x <= 45 for x in rec.calls))
        rec2 = Recorder()
        q = Pacer(c, None, sleep=rec2, rng=random.Random(1))
        q.product_pause()
        self.assertEqual(rec2.calls[0], rec.calls[0])                            # same draw: flat pause

    def test_batch_pause_scaling(self):
        def hold(pages, full=100, lo=10, hi=0, seed=1):
            return Pacer(Config(batch_pause_minutes=lo, batch_pause_max_minutes=hi, batch_pause_full_pages=full),
                         None, sleep=lambda s: None, rng=random.Random(seed)).batch_pause(pages)
        self.assertEqual(hold(0), 0)
        self.assertEqual(hold(30), 180)
        self.assertEqual(hold(100), 600)
        self.assertEqual(hold(400), 600)                                         # never more than the full hold
        self.assertEqual(hold(30, full=0), 600)                                  # scaling off = always full
        self.assertEqual(hold(None), 600)
        self.assertEqual(hold(5, lo=0), 0)                                       # 0 minutes = no hold
        v = [hold(100, lo=8, hi=15, seed=s) for s in range(300)]
        self.assertTrue(all(480 <= x <= 900 for x in v))
        self.assertGreater(len(set(v)), 150)
        self.assertEqual({hold(10, lo=10, hi=5, seed=s) for s in range(20)}, {60})   # max <= min: fixed, then scaled


class ScraperWiring(unittest.TestCase):
    def test_pause_after_each_product_follows_its_pages(self):
        with tempfile.TemporaryDirectory() as t:
            ids = asins(5)                       # light, heavy(4 loads), no reviews, browser error, light
            sess = PagedSession(loads={ids[1]: 4}, empty=[ids[2]], fail=[ids[3]])
            cfg = cfg_for(t, product_delay_per_page=2, product_delay_cap=45)
            s, rec, _ = run(cfg, sess, ids)
            # pause before products 2..5, each set by the PREVIOUS product's pages: 1, 4, 1, 1
            self.assertEqual(rec.calls, [10, 16, 10, 10])
            self.assertEqual((s.products_ok, s.products_failed), (4, 1))        # the no-reviews product is still "ok"
            self.assertEqual(s.pages, 1 + 4 + 1 + 1)                             # the failed one is not in the page total

    def test_cap_applies_to_a_very_heavy_product(self):
        with tempfile.TemporaryDirectory() as t:
            ids = asins(2)
            s, rec, _ = run(cfg_for(t, product_delay_per_page=2, product_delay_cap=45), PagedSession(loads={ids[0]: 30}), ids)
            self.assertEqual(rec.calls, [45])                                    # 10 + 2*29 = 68, capped at 45

    def test_default_settings_keep_the_flat_pause(self):
        with tempfile.TemporaryDirectory() as t:
            ids = asins(3)
            s, rec, _ = run(cfg_for(t), PagedSession(loads={ids[0]: 4}), ids)   # per_page = 0
            self.assertEqual(rec.calls, [10, 10])

    def test_hold_is_scaled_by_the_pages_the_batch_used(self):
        with tempfile.TemporaryDirectory() as t:
            ids = asins(6)                       # 2 batches of 3 light products = 3 pages each
            cfg = cfg_for(t, product_delay_min=0, product_delay_max=0, max_products_per_session=3, batch_pause_full_pages=100)
            s, rec, ev = run(cfg, PagedSession(), ids)
            self.assertEqual(holds(ev), [18])                                    # 600 * 3/100
            self.assertEqual(rec.total, 18)
            self.assertEqual((s.batches_done, s.products_ok), (2, 6))

    def test_a_heavy_batch_earns_the_full_hold(self):
        with tempfile.TemporaryDirectory() as t:
            ids = asins(6)
            loads = {a: 4 for a in ids[:3]}                                      # batch 1 = 12 pages
            cfg = cfg_for(t, product_delay_min=0, product_delay_max=0, max_products_per_session=3, batch_pause_full_pages=10)
            s, rec, ev = run(cfg, PagedSession(loads=loads), ids)
            self.assertEqual(holds(ev), [600])

    def test_failed_and_empty_products_count_as_one_page_toward_the_hold(self):
        with tempfile.TemporaryDirectory() as t:
            ids = asins(6)
            cfg = cfg_for(t, product_delay_min=0, product_delay_max=0, max_products_per_session=3, batch_pause_full_pages=10)
            s, rec, ev = run(cfg, PagedSession(empty=[ids[0]], fail=[ids[1]]), ids)
            self.assertEqual(holds(ev), [600 * 3 // 10])                         # 1 + 1 + 1 page = 3 of 10

    def test_hold_default_is_still_the_full_ten_minutes(self):
        with tempfile.TemporaryDirectory() as t:
            ids = asins(6)
            cfg = cfg_for(t, product_delay_min=0, product_delay_max=0, max_products_per_session=3)   # full_pages = 0
            s, rec, ev = run(cfg, PagedSession(), ids)
            self.assertEqual(holds(ev), [600])

    def test_random_hold_range_is_fresh_for_every_gap(self):
        with tempfile.TemporaryDirectory() as t:
            ids = asins(10)
            cfg = cfg_for(t, product_delay_min=0, product_delay_max=0, max_products_per_session=2,
                          batch_pause_minutes=8, batch_pause_max_minutes=15)
            s, rec, ev = run(cfg, PagedSession(), ids, seed=4)
            h = holds(ev)
            self.assertEqual(len(h), 4)                                          # 5 batches -> 4 gaps
            self.assertTrue(all(480 <= x <= 900 for x in h), h)
            self.assertGreater(len(set(h)), 1)

    def test_stop_during_a_short_scaled_hold_still_works(self):
        with tempfile.TemporaryDirectory() as t:
            ev = threading.Event()
            ids = asins(6)
            cfg = cfg_for(t, product_delay_min=0, product_delay_max=0, max_products_per_session=3,
                          batch_pause_full_pages=100, batch_pause_minutes=20)    # 3 pages -> 36 s hold
            st = Storage(cfg.db_path)
            calls = []

            def sleep(sec):
                calls.append(sec)
                if sum(calls) >= 5:
                    ev.set()
            s = Scraper(cfg, st, PagedSession(), Pacer(cfg, st, sleep=sleep), stop_event=ev).run(ids)
            st.close()
            self.assertIn("Stopped by user", s.stopped_early)
            self.assertEqual(s.remaining, ids[3:])
            self.assertEqual(sum(calls), 5)


class ConfigFile(unittest.TestCase):
    def test_new_keys_load_and_defaults_are_the_old_behaviour(self):
        d = Config()
        self.assertEqual((d.product_delay_per_page, d.product_delay_cap, d.batch_pause_full_pages, d.batch_pause_max_minutes), (0, 0, 0, 0))
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "c.toml"
            p.write_text("[settings]\nproduct_delay_min = 6\nproduct_delay_max = 12\nproduct_delay_per_page = 2\n"
                         "product_delay_cap = 45\nbatch_pause_full_pages = 100\nbatch_pause_max_minutes = 15\n", encoding="utf-8")
            c = load_config(p)
            self.assertEqual((c.product_delay_min, c.product_delay_max, c.product_delay_per_page, c.product_delay_cap,
                              c.batch_pause_full_pages, c.batch_pause_max_minutes), (6, 12, 2.0, 45.0, 100, 15))


if __name__ == "__main__":
    unittest.main(verbosity=1)
