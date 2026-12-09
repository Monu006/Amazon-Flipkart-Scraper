"""Short links (…/p/p/p?pid=…) and placeholder links (…/product/p/itme?pid=…): reading, finding the real address
the way you do by hand ("See all reviews"), remembering it, and failing safely.

Offline: a fake Flipkart and a fake browser page. Run from the project folder:
    python -m unittest discover -s tests -p "test_flipkart_short_links.py" -v
"""
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from flipkart_reviews import browser as B
from flipkart_reviews.core import SORTS, parse_input
from flipkart_reviews.links import is_placeholder_item, needs_resolve, parse_link, ref_from_urls
from flipkart_reviews.scraper import FlipkartScraper, Settings
from flipkart_reviews.storage import Storage

SHORT = "https://www.flipkart.com/p/p/p?pid={pid}"
PLACEHOLDER = "https://www.flipkart.com/product/p/itme?pid={pid}"
COMPLETE = ("https://www.flipkart.com/dabur-dant-rakshak-ayurvedic-paste-flouride-free-complete-family-toothpaste/"
            "product-reviews/itma8e44cddad033?pid=TPSGCRZBF4HTPXXJ&lid=LSTTPSGCRZBF4HTPXXJKFP0FL&aid=overall&certifiedBuyer=false&sortOrder=MOST_RECENT")
PRODUCT_PAGE = ("https://www.flipkart.com/himalaya-sensitive-toothpaste/p/itmez3ftghgyqbts?pid=TPSEUHEQYMRDX8ZZ&lid=LSTTPSEUHEQYMRDX8ZZMLUFMM"
                "&marketplace=FLIPKART&q=himalaya+toothpaste&store=g9b%2Fcey%2F7ym&srno=s_1_16&fm=search-autosuggest")


def short(pid):
    return SHORT.format(pid=pid)


def ph(pid):
    return PLACEHOLDER.format(pid=pid)


def pids(n, prefix="TWN"):
    return [prefix + "%013d" % i for i in range(1, n + 1)]


def real_reviews(pid, item="itm2190554b82e02"):
    # the shape of the link you copy from "See all reviews"
    return "https://www.flipkart.com/real-product-name/product-reviews/%s?pid=%s&lid&marketplace=FLIPKART" % (item, pid)


def card(pid, i):
    return "\n".join(["4.0", "\u2022", "Title %s %d" % (pid, i), "Review for: Color Blue", "Body %s %d" % (pid, i),
                      "User %s %d" % (pid, i), ", Pune", "Helpful", "Verified Purchase", "\u00b7 3 days ago"])


class FakeBrowser:
    """What a short link shows. mode[pid]:
        "redirect"          the address bar ends on the real product page
        "review_link"       the address bar stays on the short link; the page has its own reviews link   <- your manual way
        "decoys"            the page has several reviews links; the one for this pid is not first
        "placeholder_link"  the address bar stays on /product/p/itme; the page has its own reviews link
        "canonical"         only <link rel=canonical> has the address (no pid in it)
        "stuck"             nothing useful
        "error"             the browser raises
    """

    def __init__(self, mode=None, default="review_link", claimed=3):
        self.mode, self.default, self.claimed = mode or {}, default, claimed
        self.resolve_calls, self.read_calls = [], []

    def page_html(self):
        return "<html>page</html>"

    def resolve_link(self, url):
        pid = parse_qs(urlparse(url).query)["pid"][0].upper()
        self.resolve_calls.append(pid)
        mode = self.mode.get(pid, self.default)
        if mode == "redirect":
            return {"final_url": "https://www.flipkart.com/real-product-name/p/itm0123456789ab?pid=" + pid, "canonical": [], "review_links": []}
        if mode == "review_link":
            return {"final_url": url, "canonical": [], "review_links": [real_reviews(pid)]}
        if mode == "decoys":
            return {"final_url": url, "canonical": [], "review_links": [real_reviews("OTHER00000000001", "itm1111111111111"), real_reviews(pid)]}
        if mode == "placeholder_link":
            return {"final_url": "https://www.flipkart.com/product/p/itme?pid=" + pid, "canonical": [], "review_links": [real_reviews(pid)]}
        if mode == "canonical":
            return {"final_url": url, "canonical": ["https://www.flipkart.com/real-product-name/p/itm0123456789ab"], "review_links": []}
        if mode == "error":
            raise RuntimeError("Chrome closed")
        return {"final_url": url, "canonical": [], "review_links": []}

    def read_page(self, url):
        q = parse_qs(urlparse(url).query)
        pid, sort = q["pid"][0], q["sortOrder"][0]
        page = int(q.get("page", ["1"])[0])
        self.read_calls.append((pid, sort, page, urlparse(url).path))
        n = self.claimed
        return {"cards": [card(pid, i) for i in range((page - 1) * 10, min(n, page * 10))],
                "count_line": "%d ratings and %d reviews" % (n * 9, n), "title": "Phone %s Reviews: x" % pid}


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
    def test_short_links_are_accepted(self):
        r = parse_link(short("twnhknS8a6zcgzsy"))
        self.assertEqual((r.ok, r.pid, r.item_id, needs_resolve(r)), (True, "TWNHKNS8A6ZCGZSY", "", True))

    def test_placeholder_links_now_need_a_lookup(self):
        old = parse_input(ph("HNYH7NYUSNYMY6TA"))                 # what the previous version trusted
        self.assertEqual((old.ok, old.slug, old.item_id), (True, "product", "itme"))
        r = parse_link(ph("HNYH7NYUSNYMY6TA"))
        self.assertEqual((r.ok, r.pid, r.item_id, r.slug, needs_resolve(r)), (True, "HNYH7NYUSNYMY6TA", "", "", True))

    def test_complete_links_are_untouched(self):
        for raw, pid in ((COMPLETE, "TPSGCRZBF4HTPXXJ"), (PRODUCT_PAGE, "TPSEUHEQYMRDX8ZZ")):
            r = parse_link(raw)
            self.assertEqual((r.ok, r.pid, needs_resolve(r)), (True, pid, False), raw[:60])
        self.assertEqual(parse_link(COMPLETE).item_id, "itma8e44cddad033")
        self.assertEqual(parse_link(PRODUCT_PAGE).slug, "himalaya-sensitive-toothpaste")

    def test_placeholder_threshold(self):
        self.assertTrue(is_placeholder_item("itme"))
        self.assertTrue(is_placeholder_item(""))
        self.assertFalse(is_placeholder_item("itm0123abcd"))
        self.assertFalse(is_placeholder_item("itma8e44cddad033"))

    def test_bad_links_keep_their_error(self):
        self.assertIn("not a Flipkart", parse_link("https://www.amazon.in/dp/B09BL1CLYF?pid=X").error)
        self.assertIn("no /p/itm", parse_link("https://www.flipkart.com/p/p/p").error)
        self.assertIn("no /p/itm", parse_link("https://www.flipkart.com/p/p/p?pid=").error)
        self.assertEqual(parse_link("").error, "empty line")

    def test_ref_from_urls_prefers_the_right_pid_and_skips_placeholders(self):
        a = real_reviews("OTHER00000000001", "itm1111111111111")
        b = real_reviews("TWN0000000000001")
        self.assertEqual(ref_from_urls([a, b], pid="TWN0000000000001"), ("real-product-name", "itm2190554b82e02", "TWN0000000000001"))
        self.assertEqual(ref_from_urls([a, b])[1], "itm1111111111111")                   # no pid given: first wins
        self.assertEqual(ref_from_urls([a], pid="TWN0000000000001")[1], "itm1111111111111")   # only a wrong one: still usable
        self.assertEqual(ref_from_urls(["https://www.flipkart.com/product/p/itme?pid=X", b], pid="X")[1], "itm2190554b82e02")
        self.assertIsNone(ref_from_urls(["https://www.flipkart.com/product/p/itme?pid=X", "https://www.flipkart.com/p/p/p?pid=X"]))
        self.assertIsNone(ref_from_urls(["https://evil.example.com/a/p/itm0123456789ab?pid=X", "https://dl.flipkart.com/a/p/itm0123456789ab", "", None]))
        self.assertEqual(ref_from_urls(["https://www.flipkart.com/n/p/itm0123456789ab"]), ("n", "itm0123456789ab", ""))     # canonical: no pid


class ResolvingLikeYouDoByHand(unittest.TestCase):
    def one(self, mode, link=None, pid="TWN0000000000001"):
        with tempfile.TemporaryDirectory() as t:
            fake = FakeBrowser(mode={pid: mode})
            summ, st, sl = run(settings(t), fake, [link or short(pid)])
            link_saved = st.get_link(pid)
            st.close()
        return summ, fake, link_saved

    def test_the_pages_own_see_all_reviews_link_is_used(self):
        summ, fake, saved = self.one("review_link")
        self.assertEqual((summ.products_ok, summ.products_failed, summ.new_reviews), (1, 0, 3))
        self.assertTrue(all(c[3] == "/real-product-name/product-reviews/itm2190554b82e02" for c in fake.read_calls), fake.read_calls[:1])
        self.assertEqual(saved, ("real-product-name", "itm2190554b82e02"))

    def test_the_right_link_is_picked_when_the_page_has_several(self):
        summ, fake, saved = self.one("decoys")
        self.assertEqual((summ.products_ok, saved), (1, ("real-product-name", "itm2190554b82e02")))

    def test_a_placeholder_link_is_resolved_the_same_way(self):
        pid = "HNYH7NYUSNYMY6TA"
        summ, fake, saved = self.one("placeholder_link", link=ph(pid), pid=pid)
        self.assertEqual((summ.products_ok, fake.resolve_calls), (1, [pid]))
        self.assertTrue(all("/product-reviews/itm2190554b82e02" in c[3] for c in fake.read_calls))      # never the made-up /itme address

    def test_redirect_and_canonical_still_work(self):
        for mode in ("redirect", "canonical"):
            summ, fake, saved = self.one(mode)
            self.assertEqual((summ.products_ok, saved), (1, ("real-product-name", saved[1])), mode)
            self.assertTrue(saved[1].startswith("itm0123456789ab"))

    def test_nothing_found_fails_that_product_with_a_saved_page(self):
        with tempfile.TemporaryDirectory() as t:
            fake = FakeBrowser(mode={"TWN0000000000002": "stuck"})
            summ, st, sl = run(settings(t), fake, [short("TWN0000000000001"), short("TWN0000000000002"), short("TWN0000000000003")])
            self.assertEqual((summ.products_ok, summ.products_failed, summ.stopped_early), (2, 1, ""))
            self.assertTrue(any("could not find the product page" in d for d in summ.details))
            self.assertTrue(list(Path(t, "dbg").glob("*_RESOLVE_page1.html")))
            self.assertEqual(summ.retry_list(), [short("TWN0000000000002")])
            st.close()

    def test_two_placeholder_links_in_a_row_no_longer_stop_the_run(self):
        # in your list EDSG9FGT4AV7KEVP and DAJGNDAHPHNUDFGQ sit next to each other
        with tempfile.TemporaryDirectory() as t:
            ids = ["HNYEW9U9ZYMEXW4P", "EDSG9FGT4AV7KEVP", "DAJGNDAHPHNUDFGQ", "DAJGND3DHARCSFGF"]
            fake = FakeBrowser()
            summ, st, sl = run(settings(t), fake, [COMPLETE.replace("TPSGCRZBF4HTPXXJ", ids[0]), ph(ids[1]), ph(ids[2]),
                                                   COMPLETE.replace("TPSGCRZBF4HTPXXJ", ids[3])])
            self.assertEqual((summ.products_ok, summ.stopped_early), (4, ""))
            self.assertEqual(fake.resolve_calls, [ids[1], ids[2]])
            st.close()

    def test_if_those_two_fail_the_run_stops_with_a_clear_message_only_after_the_limit(self):
        with tempfile.TemporaryDirectory() as t:
            fake = FakeBrowser(default="stuck")
            summ, st, sl = run(settings(t, resolve_streak_stop=5), fake, [short(p) for p in pids(8)])
            self.assertIn("5 links in a row", summ.stopped_early)
            self.assertEqual((len(fake.resolve_calls), len(summ.retry_list())), (5, 8))
            st.close()

    def test_complete_links_never_open_the_resolver_and_the_address_is_remembered(self):
        with tempfile.TemporaryDirectory() as t:
            fake = FakeBrowser()
            summ, st, sl = run(settings(t), fake, [COMPLETE, PRODUCT_PAGE, short("TWN0000000000001")])
            self.assertEqual((fake.resolve_calls, summ.products_ok), (["TWN0000000000001"], 3))
            fake2 = FakeBrowser()
            summ2, st2, _ = run(settings(t), fake2, [short("TWN0000000000001")])
            self.assertEqual((fake2.resolve_calls, summ2.pages), ([], 4))                  # remembered: no lookup page
            st.close(); st2.close()

    def test_a_browser_error_while_looking_up_fails_only_that_product(self):
        with tempfile.TemporaryDirectory() as t:
            fake = FakeBrowser(mode={"TWN0000000000001": "error"})
            summ, st, sl = run(settings(t), fake, [short("TWN0000000000001"), short("TWN0000000000002")])
            self.assertEqual((summ.products_ok, summ.products_failed), (1, 1))
            st.close()

    def test_the_lookup_page_counts_toward_the_budget(self):
        with tempfile.TemporaryDirectory() as t:
            fake = FakeBrowser()
            summ, st, sl = run(settings(t, max_pages_per_day=7), fake, [short(p) for p in pids(4)])     # 5 pages per product
            self.assertIn("Daily budget", summ.stopped_early)
            self.assertEqual(summ.products_ok, 1)
            st.close()


class FakePage:
    """The browser page behind resolve_link(): the address bar, the canonical tag and the reviews links can all
    change as polling goes on (every wait_for_timeout is one poll)."""

    def __init__(self, start, url_later=None, url_after=99, links_later=None, links_after=99, canonical=None,
                 links_error=False, canonical_error=False):
        self.url, self._url_later, self._url_after = start, url_later, url_after
        self._links, self._links_after, self.canonical = [], links_after, canonical or ["", ""]
        self._links_later = links_later or []
        self.links_error, self.canonical_error = links_error, canonical_error
        self.polls, self.gone = 0, []

    def is_closed(self):
        return False

    def goto(self, url, **kw):
        self.gone.append((url, kw))

    def wait_for_timeout(self, ms):
        self.polls += 1
        if self._url_later and self.polls >= self._url_after:
            self.url = self._url_later
        if self.polls >= self._links_after:
            self._links = self._links_later

    def evaluate(self, js):
        if js == B.JS_CANONICAL:
            if self.canonical_error:
                raise RuntimeError("page navigated")
            return self.canonical
        if js == B.JS_REVIEW_LINKS:
            if self.links_error:
                raise RuntimeError("page navigated")
            return list(self._links)
        raise AssertionError("unexpected script")


def session(page):
    s = B.FlipkartSession(Settings())
    s.page = page
    return s


class BrowserLookup(unittest.TestCase):
    def test_already_on_a_real_address_no_waiting(self):
        p = FakePage("https://www.flipkart.com/name/p/itm0123456789ab?pid=X")
        r = session(p).resolve_link(short("X"))
        self.assertEqual((r["final_url"].endswith("pid=X"), p.polls), (True, 0))

    def test_the_placeholder_address_does_not_count_as_real(self):
        p = FakePage("https://www.flipkart.com/product/p/itme?pid=X", links_later=[real_reviews("X")], links_after=3)
        r = session(p).resolve_link(ph("X"))
        self.assertEqual((p.polls, r["review_links"]), (3, [real_reviews("X")]))          # waited for the page's own link

    def test_the_reviews_link_appearing_ends_the_wait_early(self):
        p = FakePage(short("X"), links_later=[real_reviews("X")], links_after=4)
        r = session(p).resolve_link(short("X"))
        self.assertEqual((p.polls, len(r["review_links"])), (4, 1))

    def test_a_redirect_is_waited_for(self):
        p = FakePage(short("X"), url_later="https://www.flipkart.com/name/p/itm0123456789ab?pid=X", url_after=2)
        r = session(p).resolve_link(short("X"))
        self.assertEqual((p.polls, "itm0123456789ab" in r["final_url"]), (2, True))

    def test_nothing_happens_waits_six_seconds_and_still_returns(self):
        p = FakePage(short("X"))
        r = session(p).resolve_link(short("X"))
        self.assertEqual((p.polls, r["review_links"], r["canonical"]), (12, [], []))

    def test_script_errors_never_crash_it(self):
        p = FakePage(short("X"), links_error=True, canonical_error=True)
        r = session(p).resolve_link(short("X"))
        self.assertEqual((r["canonical"], r["review_links"]), ([], []))

    def test_the_page_is_opened_with_a_60_second_timeout(self):
        p = FakePage("https://www.flipkart.com/name/p/itm0123456789ab?pid=X")
        session(p).resolve_link(short("X"))
        self.assertEqual((p.gone[0][1]["timeout"], p.gone[0][1]["wait_until"]), (60000, "domcontentloaded"))


class CheckLinksScript(unittest.TestCase):
    def mod(self):
        sys.path.insert(0, str(ROOT))
        import check_links
        return check_links

    def test_resolve_mode(self):
        cl = self.mod()
        r = cl.check_one(FakeBrowser(), short("TWN0000000000001"))
        self.assertTrue(r["verdict"].startswith("OK: 3 review(s)"), r)
        self.assertEqual((r["product_page_found"], r["cards"], r["review_links"]), (True, 3, [real_reviews("TWN0000000000001")]))
        r = cl.check_one(FakeBrowser(default="stuck"), short("TWN0000000000001"))
        self.assertTrue(r["verdict"].startswith("FAIL: the link did not lead"), r)
        fake = FakeBrowser()
        self.assertTrue(cl.check_one(fake, COMPLETE)["verdict"].startswith("OK"))
        self.assertEqual(fake.resolve_calls, [])

    def test_direct_mode_builds_the_address_from_the_pid_alone(self):
        cl = self.mod()
        fake = FakeBrowser()
        r = cl.check_direct(fake, short("TWN0000000000001"))
        self.assertEqual(fake.read_calls[0][3], "/product/product-reviews/itme")
        self.assertEqual(fake.resolve_calls, [])
        self.assertTrue(r["verdict"].startswith("OK: 3 review(s)"), r)

        class Blank(FakeBrowser):
            def read_page(self, url):
                return {"cards": [], "count_line": "", "title": ""}
        self.assertTrue(cl.check_direct(Blank(), short("TWN0000000000001"))["verdict"].startswith("FAIL: the reviews page showed neither"))
        self.assertTrue(cl.check_direct(FakeBrowser(), "https://www.amazon.in/dp/X")["verdict"].startswith("FAIL: not a Flipkart"))

    def test_verdicts(self):
        cl = self.mod()
        self.assertEqual(cl._verdict(0, 0), "OK: the product has no written reviews")
        self.assertTrue(cl._verdict(0, 40).startswith("CHECK: Flipkart lists 40"))
        self.assertTrue(cl._verdict(0, None).startswith("FAIL"))

    def test_reading_links_from_a_file(self):
        cl = self.mod()
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "l.txt"
            f.write_text("# note\n" + short("A1") + "\n\n" + ph("A2") + "\n", encoding="utf-8")
            self.assertEqual(cl.read_links([str(f)]), [short("A1"), ph("A2")])


class EarlierBehaviourStillHolds(unittest.TestCase):
    def test_three_review_product_with_a_complete_link_costs_four_pages(self):
        with tempfile.TemporaryDirectory() as t:
            fake = FakeBrowser()
            summ, st, sl = run(settings(t), fake, [COMPLETE])
            self.assertEqual((len(fake.read_calls), summ.new_reviews, summ.pages, fake.resolve_calls), (4, 3, 4, []))
            st.close()

    def test_batches_and_backups(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(7)
            fake = FakeBrowser()
            st = Storage(Path(t) / "b.db")
            backups = []
            sc = FlipkartScraper(settings(t, products_per_batch=3), st, fake, sleep=lambda x: None,
                                 on_batch_done=lambda b, n, p, partial: backups.append((b, n, len(p), partial)) or Path("x.xlsx"))
            summ = sc.run([short(p) for p in ids])
            self.assertEqual(backups, [(1, 3, 3, False), (2, 3, 3, False), (3, 3, 1, False)])
            self.assertEqual((summ.products_ok, summ.stopped_early), (7, ""))
            st.close()

    def test_resume_skips_finished_products_before_looking_anything_up(self):
        with tempfile.TemporaryDirectory() as t:
            run(settings(t), FakeBrowser(), [short("TWN0000000000001")])
            fake = FakeBrowser()
            summ, st, sl = run(settings(t, skip_done_within_hours=24), fake, [short("TWN0000000000001"), short("TWN0000000000002")])
            self.assertEqual((summ.products_skipped, summ.products_ok, fake.resolve_calls), (1, 1, ["TWN0000000000002"]))
            st.close()


if __name__ == "__main__":
    unittest.main(verbosity=1)
