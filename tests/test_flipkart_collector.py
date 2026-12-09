"""collect_review_links.py: collect the complete reviews address of every link into Excel, then scrape from it.
Also: the run no longer stops by itself when several links in a row fail.

Offline: a fake Flipkart and a fake browser. Run from the project folder:
    python -m unittest discover -s tests -p "test_flipkart_collector.py" -v
"""
import os
import random
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from openpyxl import Workbook, load_workbook

from flipkart_reviews import collector as C
from flipkart_reviews.scraper import FlipkartScraper, Settings
from flipkart_reviews.storage import Storage

SHORT = "https://www.flipkart.com/p/p/p?pid={pid}"
PLACEHOLDER = "https://www.flipkart.com/product/p/itme?pid={pid}"
COMPLETE = ("https://www.flipkart.com/dabur-dant-rakshak-ayurvedic-paste-flouride-free-complete-family-toothpaste/"
            "product-reviews/itma8e44cddad033?pid=TPSGCRZBF4HTPXXJ&lid=LSTTPSGCRZBF4HTPXXJKFP0FL&aid=overall&certifiedBuyer=false&sortOrder=MOST_RECENT")
GOOD_TITLE = "Perfora Teeth Whitening Toothpaste Kit Price in India - Buy Perfora Online at Flipkart.com"


def short(pid):
    return SHORT.format(pid=pid)


def ph(pid):
    return PLACEHOLDER.format(pid=pid)


def pids(n, prefix="TWN"):
    return [prefix + "%013d" % i for i in range(1, n + 1)]


def real(pid, item="itm2190554b82e02", slug="real-product-name"):
    # exactly the shape of the address behind "See all reviews"
    return "https://www.flipkart.com/%s/product-reviews/%s?pid=%s&lid&marketplace=FLIPKART" % (slug, item, pid)


def card(pid, i):
    return "\n".join(["4.0", "\u2022", "Title %s %d" % (pid, i), "Review for: Color Blue", "Body %s %d" % (pid, i),
                      "User %s %d" % (pid, i), ", Pune", "Helpful", "Verified Purchase", "\u00b7 3 days ago"])


class FakeSession:
    """What a link shows when it is opened. mode[pid]:
        review_link  the page has its own 'See all reviews' link for this product code
        decoys       the page also has reviews links of other products, listed first
        pidless      the page has a reviews link without a product code
        redirect     the address bar ends on the real product page
        canonical    only <link rel=canonical> has the address (no product code in it)
        mismatch     the only reviews link on the page is for a different product code
        no_link      a normal page (real title, lots of text) with NO reviews link: a product with no reviews
        blocked      an 'Access Denied' page
        blank        an empty page
        error        the browser raises
        interrupt    the user presses Ctrl+C
    It also serves review pages (3 reviews per product), so the same fake can feed the scraper."""

    def __init__(self, mode=None, default="review_link", claimed=3, forbid_lookups=False):
        self.mode, self.default, self.claimed, self.forbid = mode or {}, default, claimed, forbid_lookups
        self.resolve_calls, self.read_calls = [], []

    def page_html(self):
        return "<html>page</html>"

    def resolve_link(self, url):
        assert not self.forbid, "a page was opened for a lookup although every link already has its address"
        pid = parse_qs(urlparse(url).query)["pid"][0].upper()
        self.resolve_calls.append(pid)
        mode = self.mode.get(pid, self.default)
        base = {"final_url": "https://www.flipkart.com/p/p/p?pid=" + pid, "canonical": ["https://www.flipkart.com/p/p/p"],
                "review_links": [], "title": GOOD_TITLE, "text_len": 3000}
        if mode == "review_link":
            return dict(base, review_links=[real(pid)])
        if mode == "decoys":
            return dict(base, review_links=[real("OTHER00000000001", "itm1111111111111"), real("OTHER00000000002", "itm2222222222222"), real(pid)])
        if mode == "pidless":
            return dict(base, review_links=["https://www.flipkart.com/real-product-name/product-reviews/itm2190554b82e02"])
        if mode == "redirect":
            return dict(base, final_url="https://www.flipkart.com/real-product-name/p/itm2190554b82e02?pid=%s&lid=LST&marketplace=FLIPKART" % pid)
        if mode == "canonical":
            return dict(base, canonical=["https://www.flipkart.com/real-product-name/p/itm2190554b82e02"])
        if mode == "mismatch":
            return dict(base, review_links=[real("SOMEOTHERPID0001", "itm1111111111111")])
        if mode == "no_link":
            return base
        if mode == "blocked":
            return dict(base, title="Access Denied", text_len=900)
        if mode == "blank":
            return dict(base, title="", text_len=0)
        if mode == "error":
            raise RuntimeError("Chrome closed")
        if mode == "interrupt":
            raise KeyboardInterrupt()
        raise AssertionError(mode)

    def read_page(self, url):
        q = parse_qs(urlparse(url).query)
        pid, sort = q["pid"][0], q["sortOrder"][0]
        page = int(q.get("page", ["1"])[0])
        self.read_calls.append((pid, sort, page, urlparse(url).path))
        n = self.claimed
        return {"cards": [card(pid, i) for i in range((page - 1) * 10, min(n, page * 10))],
                "count_line": "%d ratings and %d reviews" % (n * 9, n), "title": "Phone %s Reviews: x" % pid}


class Sleeps:
    def __init__(self):
        self.calls = []

    def __call__(self, s):
        self.calls.append(s)


def do_collect(tmp, inputs, session, name="links.xlsx", **kw):
    kw.setdefault("sleep", Sleeps())
    kw.setdefault("rng", random.Random(5))
    out = Path(tmp) / name
    return C.collect(inputs, session, out, **kw), out


def rows_of(path):
    ws = load_workbook(path).worksheets[0]
    rows = list(ws.iter_rows(values_only=True))
    return rows[0], [dict(zip(rows[0], r)) for r in rows[1:]]


class PickingTheAddress(unittest.TestCase):
    def test_the_pages_reviews_link_is_kept_exactly_as_given(self):
        p = C.pick_reviews_url({"review_links": [real("TWN0000000000001")]}, "TWN0000000000001")
        self.assertEqual((p.url, p.source), (real("TWN0000000000001"), "reviews link on the page"))
        self.assertTrue(p.url.endswith("&lid&marketplace=FLIPKART"))

    def test_the_right_product_is_chosen_among_several_links(self):
        data = {"review_links": [real("OTHER00000000001", "itm1111111111111"), real("twn0000000000001")]}
        self.assertEqual(C.pick_reviews_url(data, "TWN0000000000001").url, real("twn0000000000001"))

    def test_a_link_without_a_product_code_gets_it_added(self):
        p = C.pick_reviews_url({"review_links": ["https://www.flipkart.com/real-product-name/product-reviews/itm2190554b82e02"]}, "TWN0000000000001")
        self.assertEqual((p.url, p.source), (real("TWN0000000000001"), "reviews link on the page (product code added)"))

    def test_address_bar_and_canonical_are_turned_into_the_same_shape(self):
        bar = {"final_url": "https://www.flipkart.com/real-product-name/p/itm2190554b82e02?pid=TWN0000000000001&lid=LST", "review_links": []}
        p = C.pick_reviews_url(bar, "TWN0000000000001")
        self.assertEqual((p.url, p.source), (real("TWN0000000000001"), "address bar"))
        can = {"final_url": "https://www.flipkart.com/p/p/p?pid=X", "canonical": ["https://www.flipkart.com/real-product-name/p/itm2190554b82e02"]}
        p = C.pick_reviews_url(can, "TWN0000000000001")
        self.assertEqual((p.url, p.source), (real("TWN0000000000001"), "canonical address"))

    def test_the_reviews_link_wins_over_the_address_bar(self):
        data = {"final_url": "https://www.flipkart.com/other-name/p/itm9999999999999?pid=TWN0000000000001",
                "review_links": [real("TWN0000000000001")]}
        self.assertEqual(C.pick_reviews_url(data, "TWN0000000000001").source, "reviews link on the page")

    def test_another_products_link_is_reported_never_used(self):
        p = C.pick_reviews_url({"review_links": [real("SOMEOTHERPID0001", "itm1111111111111")]}, "TWN0000000000001")
        self.assertEqual((p.url, p.mismatch_pid), ("", "SOMEOTHERPID0001"))
        p = C.pick_reviews_url({"final_url": "https://www.flipkart.com/x/p/itm1111111111111?pid=OTHER"}, "TWN0000000000001")
        self.assertEqual((p.url, p.mismatch_pid), ("", "OTHER"))

    def test_nothing_usable(self):
        for data in (None, {}, {"final_url": "https://www.flipkart.com/p/p/p?pid=X"},
                     {"review_links": ["https://www.flipkart.com/product/product-reviews/itme?pid=X"]},       # placeholder id
                     {"review_links": ["https://evil.example.com/a/product-reviews/itm0123456789ab?pid=X"]},   # other site
                     {"review_links": ["https://dl.flipkart.com/a/product-reviews/itm0123456789ab?pid=X"]},    # deeplink host
                     {"review_links": ["https://www.flipkart.com/a/p/itm0123456789ab?pid=X"]}):                # /p/ is not a reviews link here
            p = C.pick_reviews_url(data, "X")
            self.assertEqual((p.url, p.mismatch_pid), ("", ""), data)

    def test_clean_link(self):
        for raw in ('"%s"' % COMPLETE, "  %s,  " % COMPLETE, "\u201c%s\u201d" % COMPLETE, "'%s';" % COMPLETE):
            self.assertEqual(C.clean_link(raw), COMPLETE)
        self.assertEqual((C.clean_link(None), C.clean_link("")), ("", ""))


class OneLink(unittest.TestCase):
    def one(self, mode, link=None, pid="TWN0000000000001"):
        return C.collect_one(FakeSession(mode={pid: mode}), link or short(pid), when="T")

    def test_each_outcome(self):
        pid = "TWN0000000000001"
        r = self.one("review_link")
        self.assertEqual((r["Status"], r["Reviews URL"], r["Note"]), (C.FOUND, real(pid), "reviews link on the page"))
        self.assertEqual((r["Product code (PID)"], r["Input link"], r["Page title"], r["Collected at"]), (pid, short(pid), GOOD_TITLE, "T"))
        self.assertEqual(self.one("decoys")["Reviews URL"], real(pid))
        self.assertEqual(self.one("pidless")["Reviews URL"], real(pid))
        self.assertEqual((self.one("redirect")["Status"], self.one("redirect")["Note"]), (C.FOUND, "address bar"))
        self.assertEqual(self.one("canonical")["Note"], "canonical address")
        r = self.one("mismatch")
        self.assertEqual((r["Status"], r["Reviews URL"]), (C.NEEDS_CHECK, ""))
        self.assertIn("SOMEOTHERPID0001", r["Note"])
        r = self.one("no_link")
        self.assertEqual((r["Status"], r["Reviews URL"]), (C.NO_LINK, ""))
        self.assertIn("no 'See all reviews' link", r["Note"])

    def test_pages_that_did_not_load_are_failures_with_the_reason(self):
        for mode in ("blocked", "blank"):
            r = self.one(mode)
            self.assertEqual((r["Status"], r["Reviews URL"]), (C.FAILED, ""), mode)
            self.assertIn("did not load properly", r["Note"])
        r = self.one("error")
        self.assertEqual(r["Status"], C.FAILED)
        self.assertIn("browser error: RuntimeError: Chrome closed", r["Note"])

    def test_complete_and_placeholder_and_invalid_links(self):
        s = FakeSession()
        r = C.collect_one(s, COMPLETE)
        self.assertEqual((r["Status"], r["Reviews URL"], r["Product code (PID)"], s.resolve_calls), (C.COMPLETE, COMPLETE, "TPSGCRZBF4HTPXXJ", []))
        r = self.one("review_link", link=ph("HNYH7NYUSNYMY6TA"), pid="HNYH7NYUSNYMY6TA")
        self.assertEqual((r["Status"], r["Reviews URL"]), (C.FOUND, real("HNYH7NYUSNYMY6TA")))
        for bad, why in (("https://www.amazon.in/dp/B09BL1CLYF", "not a Flipkart"), ("https://www.flipkart.com/p/p/p", "no /p/itm")):
            r = C.collect_one(s, bad)
            self.assertEqual((r["Status"], r["Reviews URL"], r["Product code (PID)"]), (C.INVALID, "", ""))
            self.assertIn(why, r["Note"])


class TheWholeList(unittest.TestCase):
    def test_a_mixed_list_becomes_an_excel_file_and_a_txt(self):
        with tempfile.TemporaryDirectory() as t:
            a, b, c, d, e, f = pids(6)
            s = FakeSession(mode={c: "no_link", d: "blank", e: "mismatch"})
            inputs = [COMPLETE, short(a), short(b), short(c), short(d), "https://www.amazon.in/dp/B09BL1CLYF", short(e), ph(f), short(a)]
            summ, out = do_collect(t, inputs, s)
            header, rows = rows_of(out)
            self.assertEqual(list(header), C.COLUMNS)
            self.assertEqual(load_workbook(out).sheetnames, ["Review links"])
            self.assertEqual([r["Status"] for r in rows],
                             [C.COMPLETE, C.FOUND, C.FOUND, C.NO_LINK, C.FAILED, C.INVALID, C.NEEDS_CHECK, C.FOUND])    # input order; the duplicate dropped
            self.assertEqual(rows[0]["Reviews URL"], COMPLETE)
            self.assertEqual((rows[1]["Reviews URL"], rows[7]["Reviews URL"]), (real(a), real(f)))                     # untouched, full length
            self.assertEqual(summ.counts, {C.COMPLETE: 1, C.FOUND: 3, C.NO_LINK: 1, C.FAILED: 1, C.INVALID: 1, C.NEEDS_CHECK: 1})
            self.assertEqual((summ.total_links, summ.looked_up, summ.processed, summ.interrupted), (8, 6, 8, False))
            self.assertEqual(s.resolve_calls, [a, b, c, d, e, f])                                                       # the complete link opened no page
            txt = Path(summ.txt_path).read_text(encoding="utf-8").splitlines()
            self.assertEqual(txt, [COMPLETE, real(a), real(b), real(f)])
            self.assertEqual(summ.txt_path, str(out.with_suffix(".txt")))

    def test_pauses_are_taken_between_pages_and_never_for_complete_links(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(5)
            sl = Sleeps()
            inputs = [short(ids[0]), COMPLETE, short(ids[1]), short(ids[2]), short(ids[3]), short(ids[4])]
            do_collect(t, inputs, FakeSession(), sleep=sl, break_every=2, pause=(3, 6), break_secs=(20, 40))
            self.assertEqual(len(sl.calls), 6)                       # 4 pauses between 5 lookups + 2 breaks (after the 2nd and 4th)
            pauses = [x for x in sl.calls if x < 10]
            breaks = [x for x in sl.calls if x >= 10]
            self.assertEqual((len(pauses), len(breaks)), (4, 2))
            self.assertTrue(all(3 <= x <= 6 for x in pauses) and all(20 <= x <= 40 for x in breaks))
        with tempfile.TemporaryDirectory() as t:
            sl = Sleeps()
            do_collect(t, [short(p) for p in pids(3)], FakeSession(), sleep=sl, break_every=0)
            self.assertEqual(len(sl.calls), 2)                       # none before the first page, none after the last

    def test_failures_in_a_row_never_stop_it(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(15)
            summ, out = do_collect(t, [short(p) for p in ids], FakeSession(default="blank"))
            self.assertEqual((summ.processed, summ.counts, summ.interrupted), (15, {C.FAILED: 15}, False))
            self.assertEqual(len(rows_of(out)[1]), 15)

    def test_the_file_is_saved_every_few_links_and_at_the_end(self):
        with tempfile.TemporaryDirectory() as t:
            calls = []
            real_write = C.write_records

            def spy(path, rows):
                calls.append(len(rows))
                return real_write(path, rows)
            with mock.patch.object(C, "write_records", spy):
                do_collect(t, [short(p) for p in pids(10)], FakeSession(), save_every=3)
            self.assertEqual(calls, [3, 6, 9, 10])

    def test_ctrl_c_saves_everything_so_far_and_running_again_carries_on(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(8)
            inputs = [short(p) for p in ids]
            s1 = FakeSession(mode={ids[4]: "interrupt"})
            summ, out = do_collect(t, inputs, s1, save_every=3)
            self.assertTrue(summ.interrupted)
            self.assertEqual([r["Product code (PID)"] for r in rows_of(out)[1]], ids[:4])        # the 4 done before Ctrl+C are saved
            s2 = FakeSession()
            summ2, out = do_collect(t, inputs, s2)
            self.assertEqual((summ2.skipped_done, summ2.processed, s2.resolve_calls), (4, 4, ids[4:]))
            self.assertEqual(summ2.counts, {C.FOUND: 8})

    def test_a_second_run_retries_failed_rows_but_not_finished_ones(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(5)
            inputs = [short(p) for p in ids]
            do_collect(t, inputs, FakeSession(mode={ids[1]: "blank", ids[2]: "no_link", ids[3]: "mismatch"}))
            s2 = FakeSession()
            summ, out = do_collect(t, inputs, s2)
            self.assertEqual(sorted(s2.resolve_calls), sorted([ids[1], ids[3]]))                 # Failed and Needs check are retried
            self.assertEqual(summ.counts, {C.FOUND: 4, C.NO_LINK: 1})
            s3 = FakeSession(default="review_link")
            summ3, out = do_collect(t, inputs, s3, retry_no_link=True)
            self.assertEqual(s3.resolve_calls, [ids[2]])                                           # only with --retry-no-link
            self.assertEqual(summ3.counts, {C.FOUND: 5})

    def test_limit_is_for_a_quick_trial(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(10)
            s = FakeSession()
            summ, out = do_collect(t, [COMPLETE] + [short(p) for p in ids], s, limit=3)
            self.assertEqual((summ.processed, s.resolve_calls), (3, ids[:2]))                      # the complete link counts as one
            summ2, out = do_collect(t, [COMPLETE] + [short(p) for p in ids], FakeSession(), limit=3)
            self.assertEqual((summ2.skipped_done, summ2.processed), (3, 3))                        # the next run does the next 3

    def test_earlier_rows_are_never_dropped_when_the_new_list_is_smaller(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(6)
            do_collect(t, [short(p) for p in ids], FakeSession())
            summ, out = do_collect(t, [short(ids[0])], FakeSession())
            self.assertEqual([r["Product code (PID)"] for r in rows_of(out)[1]], ids)

    def test_quotes_and_duplicates_in_the_list(self):
        with tempfile.TemporaryDirectory() as t:
            a = "TWN0000000000001"
            summ, out = do_collect(t, ['"%s"' % short(a), short(a.lower()), "", "   ", "'%s'," % COMPLETE], FakeSession())
            rows = rows_of(out)[1]
            self.assertEqual([(r["Input link"], r["Status"]) for r in rows], [(short(a), C.FOUND), (COMPLETE, C.COMPLETE)])

    def test_a_locked_file_goes_to_a_backup_name_and_nothing_is_lost(self):
        with tempfile.TemporaryDirectory() as t:
            real_replace = os.replace

            def locked(src, dst):
                if not str(dst).endswith("(backup).xlsx"):
                    raise PermissionError("the file is open in Excel")
                return real_replace(src, dst)
            logs = []
            with mock.patch.object(C.os, "replace", locked):
                summ, out = do_collect(t, [short(p) for p in pids(4)], FakeSession(), save_every=2, log=logs.append)
            backup = Path(t) / "links (backup).xlsx"
            self.assertTrue(summ.used_backup and backup.exists() and not out.exists())
            self.assertEqual(len(rows_of(backup)[1]), 4)
            self.assertEqual(len(summ.warnings), 1)                                                # warned once, not at every save
            self.assertEqual(sum("WARNING" in x for x in logs), 1)
            self.assertIn("open in Excel", summ.warnings[0])
            self.assertEqual(summ.out_path, str(backup))

    def test_a_file_that_is_not_ours_is_refused_not_overwritten(self):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "links.xlsx"
            wb = Workbook()
            wb.active.append(["Name", "Phone"])
            wb.active.append(["Asha", "123"])
            wb.save(f)
            with self.assertRaises(ValueError) as ctx:
                C.collect([short("TWN0000000000001")], FakeSession(), f)
            self.assertIn("is not a file made by this program", str(ctx.exception))
            self.assertEqual(load_workbook(f).active["A2"].value, "Asha")

    def test_a_missing_output_folder_is_created(self):
        with tempfile.TemporaryDirectory() as t:
            out = Path(t) / "deeper" / "folder" / "links.xlsx"
            C.collect([short("TWN0000000000001")], FakeSession(), out, sleep=lambda s: None)
            self.assertTrue(out.exists())

    def test_progress_lines(self):
        with tempfile.TemporaryDirectory() as t:
            logs = []
            ids = pids(2)
            do_collect(t, [short(ids[0]), short(ids[1])], FakeSession(mode={ids[1]: "blank"}), log=logs.append)
            self.assertEqual(logs[0], "[1/2] %s -> Found" % ids[0])
            self.assertTrue(logs[1].startswith("[2/2] %s -> Failed  (" % ids[1]))


class ReadingFiles(unittest.TestCase):
    def collector_file(self, t):
        a, b, c = pids(3)
        s = FakeSession(mode={b: "no_link", c: "blank"})
        summ, out = do_collect(t, [COMPLETE, short(a), short(b), short(c)], s)
        return out, a

    def test_the_app_reads_only_the_rows_that_have_an_address(self):
        with tempfile.TemporaryDirectory() as t:
            out, a = self.collector_file(t)
            got = C.links_from_upload("links.xlsx", out.read_bytes())
            self.assertEqual(got, [COMPLETE, real(a)])

    def test_the_collector_reads_its_own_file_by_the_input_link_column(self):
        with tempfile.TemporaryDirectory() as t:
            out, a = self.collector_file(t)
            got = C.inputs_from_file(out)
            self.assertEqual(len(got), 4)                                                           # every row, failed ones included
            self.assertEqual(got[1], short(a))

    def test_plain_lists(self):
        with tempfile.TemporaryDirectory() as t:
            txt = Path(t) / "l.txt"
            txt.write_text('# note\n"%s"\n\n%s\n' % (COMPLETE, short("A1")), encoding="utf-8")
            self.assertEqual(C.inputs_from_file(txt), [COMPLETE, short("A1")])
            self.assertEqual(C.links_from_upload("l.txt", txt.read_bytes()), [COMPLETE, short("A1")])
            csv = Path(t) / "l.csv"
            csv.write_text("name,Link\nx,%s\ny,%s\n" % (COMPLETE, short("A2")), encoding="utf-8")
            self.assertEqual(C.links_from_upload("l.csv", csv.read_bytes()), [COMPLETE, short("A2")])
            xl = Path(t) / "l.xlsx"
            wb = Workbook()
            wb.active.append(["Brand", "Product URL"])
            wb.active.append(["Dabur", short("A3")])
            wb.active.append(["Dabur", None])
            wb.save(xl)
            self.assertEqual(C.links_from_upload("l.xlsx", xl.read_bytes()), [short("A3")])
            first = Path(t) / "f.xlsx"
            wb = Workbook()
            wb.active.append(["whatever"])
            wb.active.append([short("A4")])
            wb.save(first)
            self.assertEqual(C.links_from_upload("f.xlsx", first.read_bytes()), [short("A4")])         # first column when no name matches

    def test_empty_files(self):
        with tempfile.TemporaryDirectory() as t:
            e = Path(t) / "e.xlsx"
            wb = Workbook()
            wb.active.append(["Input link", "Reviews URL"])
            wb.save(e)
            self.assertEqual(C.links_from_upload("e.xlsx", e.read_bytes()), [])
            self.assertEqual(C.links_from_upload("e.txt", b""), [])

    def test_inputs_from_args_mixes_files_and_links(self):
        with tempfile.TemporaryDirectory() as t:
            txt = Path(t) / "l.txt"
            txt.write_text(short("A1") + "\n", encoding="utf-8")
            self.assertEqual(C.inputs_from_args([str(txt), '"%s"' % short("A2"), "  "]), [short("A1"), short("A2")])


class FromTheExcelToTheScraper(unittest.TestCase):
    def test_collect_first_then_scrape_without_looking_anything_up(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(6)
            browser = FakeSession(mode={ids[3]: "no_link", ids[4]: "blank"})
            inputs = [COMPLETE] + [short(p) for p in ids]
            summ, out = do_collect(t, inputs, browser)                       # step 1: the collector
            self.assertEqual(summ.counts, {C.COMPLETE: 1, C.FOUND: 4, C.NO_LINK: 1, C.FAILED: 1})
            links = C.links_from_upload("links.xlsx", out.read_bytes())        # step 2: the app reads the Excel file
            self.assertEqual(len(links), 5)

            scraper_browser = FakeSession(forbid_lookups=True)                 # step 3: the scraper; a lookup would fail the test
            s = Settings(db_path=str(Path(t) / "f.db"), output_dir=t, debug_dir=str(Path(t) / "dbg"), page_delay_min=0, page_delay_max=0,
                         sort_delay_min=0, sort_delay_max=0, product_delay_min=0, product_delay_max=0, product_delay_per_page=0,
                         max_pages_per_hour=0, products_per_batch=0, batch_pause_minutes=0, batch_pause_full_pages=0, months=0)
            st = Storage(s.db_path)
            result = FlipkartScraper(s, st, scraper_browser, sleep=lambda x: None).run(links)
            self.assertEqual((result.products_ok, result.products_failed, result.stopped_early), (5, 0, ""))
            self.assertEqual(scraper_browser.resolve_calls, [])
            self.assertEqual(result.new_reviews, 15)                             # 5 products x 3 reviews
            good = [i for i in ids if i not in (ids[3], ids[4])]
            for pid, sort, page, path in scraper_browser.read_calls:
                if pid in good:
                    self.assertEqual(path, "/real-product-name/product-reviews/itm2190554b82e02", pid)
            self.assertNotIn(ids[3], result.pids)                                  # the no-reviews and failed rows never reach the scraper
            self.assertNotIn(ids[4], result.pids)
            st.close()


class NoAutomaticStop(unittest.TestCase):
    def settings(self, tmp, **kw):
        s = Settings(db_path=str(Path(tmp) / "f.db"), output_dir=str(tmp), debug_dir=str(Path(tmp) / "dbg"), page_delay_min=0, page_delay_max=0,
                     sort_delay_min=0, sort_delay_max=0, resolve_delay_min=0, resolve_delay_max=0, product_delay_min=0, product_delay_max=0,
                     product_delay_per_page=0, max_pages_per_hour=0, max_pages_per_day=0, products_per_batch=0, batch_pause_minutes=0,
                     batch_pause_full_pages=0, months=0)
        for k, v in kw.items():
            setattr(s, k, v)
        return s

    def go(self, s, session, inputs):
        st = Storage(s.db_path)
        summ = FlipkartScraper(s, st, session, sleep=lambda x: None).run(inputs)
        st.close()
        return summ

    def test_the_defaults_never_stop_the_run(self):
        d = Settings()
        self.assertEqual((d.resolve_streak_stop, d.page_problem_streak_stop), (0, 0))

    def test_eight_short_links_in_a_row_that_do_not_open_are_all_tried(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(8)
            session = FakeSession(default="blank")
            summ = self.go(self.settings(t), session, [short(p) for p in ids])
            self.assertEqual((summ.products_failed, summ.stopped_early, len(session.resolve_calls)), (8, "", 8))
            self.assertEqual(summ.retry_list(), [short(p) for p in ids])
            self.assertFalse(any("blocking" in d for d in summ.details))

    def test_the_old_stop_can_still_be_switched_on(self):
        with tempfile.TemporaryDirectory() as t:
            session = FakeSession(default="blank")
            summ = self.go(self.settings(t, resolve_streak_stop=5), session, [short(p) for p in pids(8)])
            self.assertIn("5 links in a row", summ.stopped_early)
            self.assertIn("'resolve_streak_stop' is set to 5", summ.stopped_early)
            self.assertEqual(len(session.resolve_calls), 5)

    def test_products_with_no_reviews_page_are_all_tried_too(self):
        class NoPage(FakeSession):
            def read_page(self, url):
                self.read_calls.append(url)
                return {"cards": [], "count_line": "", "title": ""}
        with tempfile.TemporaryDirectory() as t:
            ids = pids(6)
            session = NoPage()
            summ = self.go(self.settings(t), session, [COMPLETE.replace("TPSGCRZBF4HTPXXJ", p) for p in ids])
            self.assertEqual((summ.products_failed, summ.stopped_early, len(session.read_calls)), (6, "", 6))
        with tempfile.TemporaryDirectory() as t:
            summ = self.go(self.settings(t, page_problem_streak_stop=2), NoPage(), [COMPLETE.replace("TPSGCRZBF4HTPXXJ", p) for p in pids(6)])
            self.assertIn("2 products in a row", summ.stopped_early)
            self.assertEqual(summ.products_failed, 2)

    def test_the_streak_resets_after_a_success(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(9)
            mode = {ids[i]: "blank" for i in (0, 1, 2, 3, 5, 6, 7, 8)}
            summ = self.go(self.settings(t, resolve_streak_stop=5), FakeSession(mode=mode), [short(p) for p in ids])
            self.assertEqual((summ.stopped_early, summ.products_failed, summ.products_ok), ("", 8, 1))


class CommandLine(unittest.TestCase):
    """collect_review_links.py main(): the messages you will see, with Chrome replaced by the fake."""

    def run_main(self, tmp, session_factory, *argv):
        import contextlib
        import io
        import collect_review_links as M
        buf = io.StringIO()

        class Ctx:
            def __init__(self, settings):
                self.settings = settings

            def __enter__(self):
                return session_factory(self.settings)

            def __exit__(self, *a):
                return False
        with mock.patch("flipkart_reviews.browser.FlipkartSession", Ctx), contextlib.redirect_stdout(buf):
            code = M.main(list(argv))
        return code, buf.getvalue()

    def links_file(self, t, ids):
        f = Path(t) / "links.txt"
        f.write_text("\n".join(short(p) for p in ids) + "\n", encoding="utf-8")
        return f

    def test_a_normal_run(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(4)
            out = Path(t) / "out.xlsx"
            code, text = self.run_main(t, lambda s: FakeSession(mode={ids[2]: "no_link"}), str(self.links_file(t, ids)),
                                       "--out", str(out), "--pause-min", "0", "--pause-max", "0")
            self.assertEqual(code, 0)
            self.assertTrue(out.exists() and out.with_suffix(".txt").exists())
            self.assertIn("4 link(s) to look at.", text)
            self.assertIn("[1/4] %s -> Found" % ids[0], text)
            self.assertIn("Found            3", text)
            self.assertIn("No reviews link  1", text)
            self.assertIn("Next: in the Flipkart app, upload out.xlsx and click Start scraping.", text)

    def test_a_quick_trial_and_a_second_run_that_carries_on(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(6)
            out = Path(t) / "out.xlsx"
            f = self.links_file(t, ids)
            code, text = self.run_main(t, lambda s: FakeSession(), str(f), "--out", str(out), "--limit", "2", "--pause-min", "0", "--pause-max", "0")
            self.assertIn("Looked up in this run: 2 pages", text)
            code, text = self.run_main(t, lambda s: FakeSession(), str(f), "--out", str(out), "--pause-min", "0", "--pause-max", "0")
            self.assertIn("Looked up in this run: 4 pages | already done earlier: 2", text)

    def test_ctrl_c_is_explained(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(4)
            code, text = self.run_main(t, lambda s: FakeSession(mode={ids[2]: "interrupt"}), str(self.links_file(t, ids)),
                                       "--out", str(Path(t) / "o.xlsx"), "--pause-min", "0", "--pause-max", "0")
            self.assertEqual(code, 0)
            self.assertIn("Stopped by you (Ctrl+C)", text)
            self.assertIn("Stopped early. Run the same command again to carry on.", text)
            self.assertNotIn("Next: in the Flipkart app", text)

    def test_many_failures_are_reported_but_the_run_finishes(self):
        with tempfile.TemporaryDirectory() as t:
            ids = pids(6)
            code, text = self.run_main(t, lambda s: FakeSession(default="blank"), str(self.links_file(t, ids)),
                                       "--out", str(Path(t) / "o.xlsx"), "--pause-min", "0", "--pause-max", "0")
            self.assertEqual(code, 0)
            self.assertIn("Failed           6", text)
            self.assertIn("6 link(s) are marked Failed or Needs check.", text)
            self.assertIn("More than half failed.", text)

    def test_chrome_not_running_gives_the_plain_message(self):
        with tempfile.TemporaryDirectory() as t:
            def no_chrome(settings):
                raise RuntimeError("Could not connect to Chrome at http://127.0.0.1:9222. Start it with start_chrome.bat and keep it open.")
            code, text = self.run_main(t, no_chrome, str(self.links_file(t, pids(2))), "--out", str(Path(t) / "o.xlsx"))
            self.assertEqual(code, 1)
            self.assertIn("Start it with start_chrome.bat", text)
            self.assertFalse((Path(t) / "o.xlsx").exists())

    def test_an_empty_list(self):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "empty.txt"
            f.write_text("\n# nothing\n", encoding="utf-8")
            code, text = self.run_main(t, lambda s: FakeSession(), str(f), "--out", str(Path(t) / "o.xlsx"))
            self.assertEqual(code, 2)
            self.assertIn("No links found in:", text)

    def test_a_locked_output_file_is_reported(self):
        with tempfile.TemporaryDirectory() as t:
            real_replace = os.replace

            def locked(src, dst):
                if not str(dst).endswith("(backup).xlsx"):
                    raise PermissionError("open in Excel")
                return real_replace(src, dst)
            with mock.patch.object(C.os, "replace", locked):
                code, text = self.run_main(t, lambda s: FakeSession(), str(self.links_file(t, pids(3))),
                                           "--out", str(Path(t) / "o.xlsx"), "--pause-min", "0", "--pause-max", "0")
            self.assertEqual(code, 0)
            self.assertIn("WARNING:", text)
            self.assertIn("o (backup).xlsx", text)


if __name__ == "__main__":
    unittest.main(verbosity=1)
