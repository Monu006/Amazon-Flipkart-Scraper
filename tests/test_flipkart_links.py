"""Links that carry only a pid (…/dl/p/p/p/p?pid=…): reading, resolving, remembering, failing safely.

Offline: a fake Flipkart and a fake browser. Run from the project folder:
    python -m unittest discover -s tests -p "test_flipkart_links.py" -v
"""
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from flipkart_reviews.core import SORTS, parse_counts
from flipkart_reviews.links import needs_resolve, parse_link, ref_from_urls
from flipkart_reviews.scraper import FlipkartScraper, Settings
from flipkart_reviews.storage import Storage

ALL4 = list(SORTS)
NORMAL = "https://www.flipkart.com/test-phone/p/itm{n:012x}?pid={pid}&param=1"
DL = "https://www.flipkart.com/dl/p/p/p/p?pid={pid}"


def dl(pid):
    return DL.format(pid=pid)


def normal(pid, n=7):
    return NORMAL.format(n=n, pid=pid)


def pids(n, prefix="AIR"):
    return [prefix + "%09d" % i for i in range(1, n + 1)]


def card(pid, i):
    return "\n".join(["4.0", "\u2022", "Title %s %d" % (pid, i), "Review for: Color Blue", "Body %s %d" % (pid, i),
                      "User %s %d" % (pid, i), ", Pune", "Helpful", "Verified Purchase", "\u00b7 3 days ago"])


class FakeBrowser:
    """A Flipkart whose pid-only links redirect (or not) and whose review pages serve 3 reviews per product.

    mode[pid] = "redirect"   final_url is the real product address              (the hoped-for behaviour)
                "canonical"  final_url stays on the dl link; <link rel=canonical> has the address, with no pid
                "stuck"      the link goes nowhere useful
                "error"      the browser raises
                "other_pid"  the redirect leads to a page of a different pid
    """

    def __init__(self, mode=None, default="redirect", claimed=3):
        self.mode, self.default, self.claimed = mode or {}, default, claimed
        self.resolve_calls, self.read_calls = [], []
        self.html = "<html>resolve page</html>"

    def page_html(self):
        return self.html

    def resolve_link(self, url):
        pid = parse_qs(urlparse(url).query)["pid"][0].upper()
        self.resolve_calls.append(pid)
        mode = self.mode.get(pid, self.default)
        real = "https://www.flipkart.com/real-product-name/p/itm%012x?pid=%s" % (abs(hash(pid)) % 10 ** 9, pid)
        if mode == "redirect":
            return {"final_url": real, "canonical": []}
        if mode == "canonical":
            return {"final_url": url, "canonical": ["https://www.flipkart.com/real-product-name/p/itm%012x" % (abs(hash(pid)) % 10 ** 9)]}
        if mode == "other_pid":
            return {"final_url": real.replace("pid=" + pid, "pid=OTHERPID000000X"), "canonical": []}
        if mode == "error":
            raise RuntimeError("Chrome closed")
        return {"final_url": "https://www.flipkart.com/dl/p/p/p/p?pid=" + pid, "canonical": []}

    def read_page(self, url):
        q = parse_qs(urlparse(url).query)
        pid, sort = q["pid"][0], q["sortOrder"][0]
        page = int(q.get("page", ["1"])[0])
        self.read_calls.append((pid, sort, page, urlparse(url).path))
        n = self.claimed
        cards = [card(pid, i) for i in range((page - 1) * 10, min(n, page * 10))]
        return {"cards": cards, "count_line": "%d ratings and %d reviews" % (n * 9, n), "title": "Phone %s Reviews: x" % pid}


def settings(tmp, **kw):
    s = Settings(db_path=str(Path(tmp) / "f.db"), output_dir=str(tmp), debug_dir=str(Path(tmp) / "dbg"),
                 page_delay_min=0, page_delay_max=0, sort_delay_min=0, sort_delay_max=0, resolve_delay_min=2, resolve_delay_max=2,
                 product_delay_min=0, product_delay_max=0, product_delay_per_page=0, max_pages_per_hour=0, max_pages_per_day=0,
                 products_per_batch=0, batch_pause_minutes=0, batch_pause_full_pages=0, months=0)
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def run(s, fake, inputs):
    st = Storage(s.db_path)
    sleeps = []
    summ = FlipkartScraper(s, st, fake, sleep=sleeps.append).run(inputs)
    return summ, st, sleeps


class ReadingLinks(unittest.TestCase):
    def test_pid_only_links_are_accepted_and_uppercased(self):
        for raw in ("https://www.flipkart.com/dl/p/p/p/p?pid=twnhphp8hct8hsze", "flipkart.com/dl/p/p/p/p?pid=TWNHPHP8HCT8HSZE",
                    "https://dl.flipkart.com/dl/p/p/p/p?pid=TWNHPHP8HCT8HSZE"):
            r = parse_link(raw)
            self.assertEqual((r.ok, r.pid, r.item_id, needs_resolve(r)), (True, "TWNHPHP8HCT8HSZE", "", True), raw)

    def test_normal_links_are_unchanged(self):
        r = parse_link(normal("MOBHN973UHXUTABD"))
        self.assertEqual((r.ok, r.pid, r.item_id, needs_resolve(r), r.slug), (True, "MOBHN973UHXUTABD", "itm000000000007", False, "test-phone"))

    def test_bad_links_keep_their_error(self):
        self.assertIn("not a Flipkart", parse_link("https://www.amazon.in/dp/B09BL1CLYF?pid=X").error)
        self.assertIn("no /p/itm", parse_link("https://www.flipkart.com/dl/p/p/p/p").error)         # no pid: nothing to go on
        self.assertIn("no /p/itm", parse_link("https://www.flipkart.com/dl/p/p/p/p?pid=").error)
        self.assertEqual(parse_link("").error, "empty line")
        self.assertEqual(parse_link("   ").error, "empty line")
        self.assertFalse(needs_resolve(parse_link("https://www.amazon.in/dp/X")))

    def test_ref_from_urls(self):
        good = "https://www.flipkart.com/some-name/p/itm0123abcd?pid=mob123"
        self.assertEqual(ref_from_urls(["", good]), ("some-name", "itm0123abcd", "MOB123"))
        self.assertEqual(ref_from_urls(["https://www.flipkart.com/some-name/p/itm0123abcd"]), ("some-name", "itm0123abcd", ""))
        self.assertEqual(ref_from_urls(["https://www.flipkart.com/some-name/product-reviews/itmABC123?pid=X"])[:2], ("some-name", "itmabc123"))
        self.assertIsNone(ref_from_urls(["https://www.flipkart.com/dl/p/p/p/p?pid=X", "", None]))
        self.assertIsNone(ref_from_urls(["https://evil.example.com/a/p/itm123?pid=X", "https://dl.flipkart.com/a/p/itm123"]))
        self.assertIsNone(ref_from_urls([]))
        self.assertIsNone(ref_from_urls(None))


class Resolving(unittest.TestCase):
    def test_a_pid_only_link_is_resolved_then_scraped(self):
        with tempfile.TemporaryDirectory() as t:
            fake = FakeBrowser()
            summ, st, sl = run(settings(t), fake, [dl("AIR1")])
            self.assertEqual((summ.products_ok, summ.products_failed, summ.new_reviews), (1, 0, 3))
            self.assertEqual(fake.resolve_calls, ["AIR1"])
            self.assertEqual(len(fake.read_calls), 4)                              # 3-review product: page 1 of each sort
            self.assertTrue(all("/real-product-name/product-reviews/itm" in c[3] for c in fake.read_calls))
            self.assertEqual(summ.pages, 5)                                       # 1 to find the page + 4 review pages
            self.assertEqual(st.db.execute("SELECT COUNT(*) FROM page_log").fetchone()[0], 5)
            self.assertIn(2, sl)                                                   # the short pause after resolving
            self.assertEqual(st.get_link("AIR1")[0], "real-product-name")
            st.close()

    def test_the_address_is_remembered_so_a_rerun_does_not_resolve_again(self):
        with tempfile.TemporaryDirectory() as t:
            run(settings(t), FakeBrowser(), [dl("AIR1"), dl("AIR2")])
            fake2 = FakeBrowser()
            summ, st, sl = run(settings(t), fake2, [dl("AIR1"), dl("AIR2")])
            self.assertEqual(fake2.resolve_calls, [])
            self.assertEqual((summ.products_ok, summ.pages), (2, 8))               # review pages only
            st.close()

    def test_canonical_address_without_a_pid_is_enough(self):
        with tempfile.TemporaryDirectory() as t:
            fake = FakeBrowser(mode={"AIR1": "canonical"})
            summ, st, sl = run(settings(t), fake, [dl("AIR1")])
            self.assertEqual((summ.products_ok, summ.new_reviews), (1, 3))
            self.assertTrue(all("/real-product-name/" in c[3] and c[0] == "AIR1" for c in fake.read_calls))
            st.close()

    def test_normal_links_never_open_the_resolver(self):
        with tempfile.TemporaryDirectory() as t:
            fake = FakeBrowser()
            summ, st, sl = run(settings(t), fake, [normal("MOB1"), dl("AIR1"), normal("MOB2", n=9)])
            self.assertEqual(fake.resolve_calls, ["AIR1"])
            self.assertEqual((summ.products_ok, summ.pages), (3, 4 + 5 + 4))
            st.close()

    def test_the_pid_from_your_list_is_kept_when_the_page_shows_another(self):
        with tempfile.TemporaryDirectory() as t:
            fake = FakeBrowser(mode={"AIR1": "other_pid"})
            summ, st, sl = run(settings(t), fake, [dl("AIR1")])
            self.assertEqual(summ.pids, ["AIR1"])
            self.assertEqual({c[0] for c in fake.read_calls}, {"AIR1"})
            self.assertEqual(st.db.execute("SELECT DISTINCT pid FROM reviews").fetchall(), [("AIR1",)])
            st.close()

    def test_the_same_product_given_twice_is_scraped_once(self):
        with tempfile.TemporaryDirectory() as t:
            fake = FakeBrowser()
            summ, st, sl = run(settings(t), fake, [dl("AIR1"), normal("AIR1"), dl("air1")])
            self.assertEqual((summ.products_ok, len(fake.resolve_calls)), (1, 1))
            st.close()


class WhenResolvingFails(unittest.TestCase):
    def test_a_link_that_goes_nowhere_fails_that_product_only(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(3)
            fake = FakeBrowser(mode={ids[1]: "stuck"})
            summ, st, sl = run(settings(t), fake, [dl(p) for p in ids])
            self.assertEqual((summ.products_ok, summ.products_failed, summ.stopped_early), (2, 1, ""))
            self.assertEqual(summ.failed_inputs, [dl(ids[1])])
            self.assertTrue(any("could not find the product page" in d and "page saved to" in d for d in summ.details))
            self.assertTrue(list(Path(t, "dbg").glob("*_RESOLVE_page1.html")))
            self.assertEqual(st.get_link(ids[1]), None)                            # nothing is remembered for a failure
            self.assertEqual(st.db.execute("SELECT status FROM runlog WHERE pid=?", (ids[1],)).fetchone()[0], "failed")
            self.assertEqual(summ.retry_list(), [dl(ids[1])])
            st.close()

    def test_a_failed_link_still_counts_as_a_page(self):
        with tempfile.TemporaryDirectory() as t:
            fake = FakeBrowser(default="stuck")
            summ, st, sl = run(settings(t, resolve_streak_stop=99), fake, [dl("AIR1")])
            self.assertEqual((summ.pages, st.db.execute("SELECT COUNT(*) FROM page_log").fetchone()[0]), (1, 1))
            st.close()

    def test_five_in_a_row_stop_the_run_and_list_what_is_left(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(8)
            fake = FakeBrowser(default="stuck")
            summ, st, sl = run(settings(t), fake, [dl(p) for p in ids])
            self.assertIn("5 links in a row", summ.stopped_early)
            self.assertEqual(len(fake.resolve_calls), 5)                           # it did not keep hammering
            self.assertEqual(summ.products_failed, 5)
            self.assertEqual(len(summ.retry_list()), 8)                            # all 8 are worth retrying later
            st.close()

    def test_a_success_in_between_resets_the_count(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(9)
            mode = {ids[i]: "stuck" for i in (0, 1, 2, 3, 5, 6, 7, 8)}             # 4 bad, 1 good, 4 bad: never 5 in a row
            fake = FakeBrowser(mode=mode)
            summ, st, sl = run(settings(t), fake, [dl(p) for p in ids])
            self.assertEqual((summ.stopped_early, summ.products_ok, summ.products_failed), ("", 1, 8))
            st.close()

    def test_the_streak_limit_is_a_setting(self):
        with tempfile.TemporaryDirectory() as t:
            fake = FakeBrowser(default="stuck")
            summ, st, sl = run(settings(t, resolve_streak_stop=2), fake, [dl(p) for p in pids(6)])
            self.assertIn("2 links in a row", summ.stopped_early)
            self.assertEqual(len(fake.resolve_calls), 2)
            st.close()

    def test_a_browser_error_while_resolving_is_reported_and_the_run_continues(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(3)
            fake = FakeBrowser(mode={ids[0]: "error"})
            summ, st, sl = run(settings(t), fake, [dl(p) for p in ids])
            self.assertEqual((summ.products_ok, summ.products_failed), (2, 1))
            self.assertTrue(any("Chrome closed" in d for d in summ.details))
            st.close()

    def test_resolving_counts_toward_the_daily_budget(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(4)
            fake = FakeBrowser()
            summ, st, sl = run(settings(t, max_pages_per_day=7), fake, [dl(p) for p in ids])   # 5 pages per product
            self.assertIn("Daily budget", summ.stopped_early)
            self.assertEqual(summ.products_ok, 1)
            self.assertEqual(len(fake.resolve_calls), 2)                           # the second product got as far as resolving
            st.close()


class OlderBehaviourUnchanged(unittest.TestCase):
    """A few of the earlier checks, so this update is known not to disturb them."""

    def test_three_review_product_costs_four_pages(self):
        with tempfile.TemporaryDirectory() as t:
            fake = FakeBrowser()
            summ, st, sl = run(settings(t), fake, [normal("MOB1")])
            self.assertEqual((len(fake.read_calls), summ.new_reviews, summ.pages), (4, 3, 4))
            st.close()

    def test_batches_and_backups(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(7, "MOB")
            fake = FakeBrowser()
            st = Storage(Path(t) / "b.db")
            backups = []
            sc = FlipkartScraper(settings(t, products_per_batch=3, db_path=str(Path(t) / "b.db")), st, fake, sleep=lambda x: None,
                                 on_batch_done=lambda b, n, p, partial: backups.append((b, n, len(p), partial)) or Path("x.xlsx"))
            summ = sc.run([normal(p, n=i + 1) for i, p in enumerate(ids)])
            self.assertEqual(backups, [(1, 3, 3, False), (2, 3, 3, False), (3, 3, 1, False)])
            self.assertEqual((summ.products_ok, summ.stopped_early), (7, ""))
            st.close()

    def test_resume_skips_finished_products_and_old_databases_gain_the_links_table(self):
        with tempfile.TemporaryDirectory() as t:
            import sqlite3
            old = sqlite3.connect(str(Path(t) / "f.db"))                           # a database from before this update
            old.execute("CREATE TABLE runlog(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, input TEXT, pid TEXT, status TEXT, "
                        "new_reviews INTEGER, sightings INTEGER, pages INTEGER, message TEXT)")
            old.commit(); old.close()
            run(settings(t), FakeBrowser(), [normal("MOB1"), dl("AIR1")])
            fake = FakeBrowser()
            summ, st, sl = run(settings(t, skip_done_within_hours=24), fake, [normal("MOB1"), dl("AIR1"), dl("AIR2")])
            self.assertEqual((summ.products_skipped, summ.products_ok), (2, 1))
            self.assertEqual(fake.resolve_calls, ["AIR2"])                         # skipped products are not even resolved
            st.close()


class CheckLinksScript(unittest.TestCase):
    """check_links.check_one() against the fake browser (no Chrome needed)."""

    def one(self, raw, fake=None):
        sys.path.insert(0, str(ROOT))
        import check_links
        return check_links.check_one(fake or FakeBrowser(), raw)

    def test_a_good_pid_only_link(self):
        r = self.one(dl("AIR1"))
        self.assertTrue(r["verdict"].startswith("OK: 3 review(s)"), r)
        self.assertEqual((r["product_page_found"], r["cards"], r["reviews_claimed"]), (True, 3, 3))
        self.assertIn("/real-product-name/p/itm", r["landed_on"])

    def test_a_link_that_goes_nowhere(self):
        r = self.one(dl("AIR1"), FakeBrowser(default="stuck"))
        self.assertTrue(r["verdict"].startswith("FAIL: the link did not lead"), r)
        self.assertEqual(r["product_page_found"], False)

    def test_a_normal_link_skips_the_resolver_and_bad_links_fail_cleanly(self):
        fake = FakeBrowser()
        r = self.one(normal("MOB1"), fake)
        self.assertTrue(r["verdict"].startswith("OK"), r)
        self.assertEqual(fake.resolve_calls, [])
        self.assertTrue(self.one("https://www.amazon.in/dp/B09BL1CLYF")["verdict"].startswith("FAIL: not a Flipkart"))

    def test_a_product_with_no_written_reviews_is_ok_and_an_empty_page_is_not(self):
        class Empty(FakeBrowser):
            def read_page(self, url):
                return {"cards": [], "count_line": "5 ratings and 0 reviews", "title": "t"}

        class Blank(FakeBrowser):
            def read_page(self, url):
                return {"cards": [], "count_line": "", "title": ""}

        class Short(FakeBrowser):
            def read_page(self, url):
                return {"cards": [], "count_line": "90 ratings and 40 reviews", "title": "t"}
        self.assertEqual(self.one(dl("AIR1"), Empty())["verdict"], "OK: the product has no written reviews")
        self.assertTrue(self.one(dl("AIR1"), Blank())["verdict"].startswith("FAIL: the reviews page showed neither"))
        self.assertTrue(self.one(dl("AIR1"), Short())["verdict"].startswith("CHECK: Flipkart lists 40"))

    def test_reading_links_from_a_file(self):
        import check_links
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "l.txt"
            f.write_text("# comment\n" + dl("A1") + "\n\n" + dl("A2") + "\n", encoding="utf-8")
            self.assertEqual(check_links.read_links([str(f)]), [dl("A1"), dl("A2")])
            self.assertEqual(check_links.read_links([dl("A3")]), [dl("A3")])


class AppPage(unittest.TestCase):
    def test_the_page_counts_pid_only_links_as_usable(self):
        from streamlit.testing.v1 import AppTest
        at = AppTest.from_file(str(ROOT / "app_flipkart.py"), default_timeout=30).run()
        self.assertFalse(at.exception, [e.value for e in at.exception])
        text = "\n".join([dl("TWN%013d" % i) for i in range(780)] + [normal("MOB%09d" % i, n=i + 1) for i in range(54)])
        at.text_area[0].set_value(text).run()
        self.assertFalse(at.exception, [e.value for e in at.exception])
        self.assertTrue(any("834" in m.value and "usable of" in m.value and "skipped" not in m.value for m in at.markdown),
                        [m.value for m in at.markdown])
        infos = [i.value for i in at.info]
        self.assertTrue(any("780" in i and "no product-page address" in i and "one extra page" in i for i in infos), infos)
        self.assertTrue(any("28 batches" in i for i in infos), infos)                  # 834 / 30
        self.assertFalse(next(b for b in at.button if "Start scraping" in b.label).disabled)
        at.text_area[0].set_value(dl("TWN1") + "\nhttps://www.amazon.in/dp/B09BL1CLYF").run()
        self.assertTrue(any("1" in m.value and "usable of" in m.value and "1 will be skipped" in m.value for m in at.markdown))


if __name__ == "__main__":
    unittest.main(verbosity=1)
