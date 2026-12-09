"""time_links.py with a fake Chrome and a fake clock (nothing really waits). Run from the project folder:
    python -m unittest discover -s tests -p "test_time_links.py" -v
"""
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import time_links as T

SHORT = "https://www.flipkart.com/p/p/p?pid={pid}"
COMPLETE = "https://www.flipkart.com/dabur-meswak-toothpaste/product-reviews/itmez3fufzgxzxqu?pid=TPSFNDWZGKYGJFFH&lid=X"
PRODUCT_PAGE = "https://www.flipkart.com/himalaya-sensitive-toothpaste/p/itmez3ftghgyqbts?pid=TPSEUHEQYMRDX8ZZ"


def short(pid):
    return SHORT.format(pid=pid)


class Clk:
    def __init__(self):
        self.t = 100.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


class Page:
    """goto takes goto_s; the reviews link shows link_after seconds after that (None = never)."""

    def __init__(self, clk, goto_s=3.0, link_after=2.0, text_len=3000, fail_goto=False, fail_eval=False):
        self.clk, self.goto_s, self.link_after = clk, goto_s, link_after
        self.text_len, self.fail_goto, self.fail_eval = text_len, fail_goto, fail_eval
        self.t_goto, self.closed, self.urls = None, False, []

    def goto(self, url, **kw):
        if self.fail_goto:
            raise RuntimeError("net::ERR_CONNECTION_RESET")
        self.urls.append((url, kw))
        self.clk.t += self.goto_s
        self.t_goto = self.clk.t

    def evaluate(self, js):
        if self.fail_eval:
            raise RuntimeError("page navigated")
        if js == T.JS_LINKS:
            return 1 if (self.link_after is not None and self.clk.t - self.t_goto >= self.link_after) else 0
        if js == T.JS_INFO:
            return {"title": "A product page", "text_len": self.text_len}
        raise AssertionError(js)

    def close(self):
        self.closed = True


class Context:
    def __init__(self, clk, make_page, new_page_s=0.5):
        self.clk, self.make_page, self.new_page_s = clk, make_page, new_page_s
        self.routes, self.closed, self.pages = [], False, []

    def route(self, pattern, handler):
        self.routes.append((pattern, handler))

    def new_page(self):
        self.clk.t += self.new_page_s
        p = self.make_page()
        self.pages.append(p)
        return p

    def close(self):
        self.closed = True


class Browser:
    """make_page(mode) -> a Page for that mode; new_context takes ctx_s seconds."""

    def __init__(self, clk, make_page, ctx_s=1.0, have_window=True):
        self.clk, self.make_page, self.ctx_s = clk, make_page, ctx_s
        self.own = []
        self.existing = Context(clk, lambda: make_page("signed-in"))
        self.contexts = [self.existing] if have_window else []
        self._next = None

    def new_context(self):
        self.clk.t += self.ctx_s
        mode = "fresh-noimg" if len(self.own) % 2 else "fresh"
        c = Context(self.clk, lambda: self.make_page(self._mode_of(c)))
        c.mode = None
        self.own.append(c)
        return c

    def _mode_of(self, ctx):
        # the context that had route() called is the no-image one
        return "fresh-noimg" if ctx.routes else "fresh"


def build(clk, per_mode, **kw):
    """per_mode: {mode: dict of Page kwargs}."""
    return Browser(clk, lambda mode: Page(clk, **per_mode.get(mode, {})), **kw)


class Links(unittest.TestCase):
    def test_short_links_only_by_default(self):
        self.assertTrue(T.is_short_link(short("A")))
        self.assertTrue(T.is_short_link("https://www.flipkart.com/dl/p/p/p?pid=A"))
        self.assertFalse(T.is_short_link(COMPLETE))
        self.assertFalse(T.is_short_link(PRODUCT_PAGE))
        self.assertFalse(T.is_short_link("https://www.amazon.in/dp/B09BL1CLYF"))

    def test_reading_a_file_and_arguments(self):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "l.txt"
            f.write_text('# note\n"%s"\n%s\n\n%s,\n' % (short("A1"), COMPLETE, short("A2")), encoding="utf-8")
            self.assertEqual(T.read_links([str(f)]), [short("A1"), short("A2")])
            self.assertEqual(T.read_links([str(f)], any_link=True), [short("A1"), COMPLETE, short("A2")])
            self.assertEqual(T.read_links([short("A3")]), [short("A3")])
            self.assertEqual(T.read_links([COMPLETE]), [])

    def test_modes(self):
        self.assertEqual(T.parse_modes("fresh, signed-in,fresh"), ["fresh", "signed-in"])
        for bad in ("fresh,fast", "", " , "):
            with self.assertRaises(ValueError):
                T.parse_modes(bad)


class OneLink(unittest.TestCase):
    def test_the_three_times(self):
        clk = Clk()
        r = T.time_one(Page(clk, goto_s=4.0, link_after=2.0), short("A"), clk.now, clk.sleep)
        self.assertAlmostEqual(r["goto_s"], 4.0)
        self.assertAlmostEqual(r["link_s"], 2.0, delta=T.POLL_S)
        self.assertAlmostEqual(r["total_s"], r["goto_s"] + r["link_s"], places=6)
        self.assertEqual((r["text_len"], r["title"]), (3000, "A product page"))

    def test_the_link_that_is_there_at_once_and_the_one_that_never_comes(self):
        clk = Clk()
        self.assertEqual(T.time_one(Page(clk, link_after=0.0), short("A"), clk.now, clk.sleep)["link_s"], 0.0)
        clk = Clk()
        r = T.time_one(Page(clk, goto_s=3.0, link_after=None), short("A"), clk.now, clk.sleep)
        self.assertIsNone(r["link_s"])
        self.assertAlmostEqual(r["total_s"], 3.0 + T.MAX_WAIT_S, delta=T.POLL_S)             # waited the full limit, no more

    def test_script_errors_do_not_crash_it(self):
        clk = Clk()
        r = T.time_one(Page(clk, fail_eval=True), short("A"), clk.now, clk.sleep)
        self.assertEqual((r["link_s"], r["text_len"]), (None, 0))

    def test_the_page_is_opened_the_way_the_apps_open_it(self):
        clk = Clk()
        p = Page(clk)
        T.time_one(p, short("A"), clk.now, clk.sleep)
        self.assertEqual((p.urls[0][0], p.urls[0][1]["wait_until"], p.urls[0][1]["timeout"]), (short("A"), "domcontentloaded", 60000))


class MediaBlocker(unittest.TestCase):
    class Route:
        def __init__(self, kind, boom=False):
            self.request = mock.Mock(resource_type=kind)
            self.aborted, self.continued, self.boom = False, False, boom

        def abort(self):
            if self.boom:
                raise RuntimeError("already handled")
            self.aborted = True

        def continue_(self):
            self.continued = True

    def test_only_heavy_files_are_blocked(self):
        for kind in ("image", "media", "font"):
            r = self.Route(kind)
            T.media_blocker(r)
            self.assertEqual((r.aborted, r.continued), (True, False), kind)
        for kind in ("document", "script", "xhr", "fetch", "stylesheet", "other"):
            r = self.Route(kind)
            T.media_blocker(r)
            self.assertEqual((r.aborted, r.continued), (False, True), kind)

    def test_a_route_that_was_already_handled_does_not_raise(self):
        T.media_blocker(self.Route("image", boom=True))


class Windows(unittest.TestCase):
    def test_each_mode_opens_the_right_window_and_times_it(self):
        clk = Clk()
        b = build(clk, {}, ctx_s=1.5)
        o = T.open_mode(b, "fresh", clk.now)
        self.assertEqual((o.own_ctx, b.own[0].routes, round(o.open_s, 2)), (True, [], 2.0))          # 1.5 context + 0.5 page
        o2 = T.open_mode(b, "fresh-noimg", clk.now)
        self.assertEqual(len(b.own[1].routes), 1)
        self.assertEqual(b.own[1].routes[0][0], "**/*")
        o3 = T.open_mode(b, "signed-in", clk.now)
        self.assertEqual((o3.own_ctx, o3.ctx is b.existing, round(o3.open_s, 2)), (False, True, 0.5))   # no new context

    def test_no_window_to_use_for_signed_in(self):
        clk = Clk()
        with self.assertRaises(RuntimeError):
            T.open_mode(build(clk, {}, have_window=False), "signed-in", clk.now)

    def test_closing_leaves_your_own_window_alone(self):
        clk = Clk()
        b = build(clk, {})
        mine, yours = T.open_mode(b, "fresh", clk.now), T.open_mode(b, "signed-in", clk.now)
        mine.close()
        yours.close()
        self.assertTrue(mine.page.closed and b.own[0].closed)
        self.assertTrue(yours.page.closed and not b.existing.closed)


class WholeRun(unittest.TestCase):
    def run_it(self, per_mode, modes, links, **kw):
        clk = Clk()
        b = build(clk, per_mode, ctx_s=1.0)
        logs = []
        samples, opens = T.run_timing(b, links, modes, pause=kw.pop("pause", 4.0), clock=clk.now, sleep=clk.sleep, log=logs.append, **kw)
        return samples, opens, logs, b, clk

    def test_every_mode_measures_every_link_and_the_order_rotates(self):
        links = [short("A"), short("B"), short("C")]
        samples, opens, logs, b, clk = self.run_it({}, ["fresh", "signed-in"], links)
        self.assertEqual({m: len(v) for m, v in samples.items()}, {"fresh": 3, "signed-in": 3})
        order = [l.split()[1] for l in logs if l.startswith("[")]
        self.assertEqual(order, ["fresh", "signed-in", "signed-in", "fresh", "fresh", "signed-in"])      # not always fresh first
        self.assertEqual(set(opens), {"fresh", "signed-in"})
        self.assertTrue(all(r["link"] in links for rows in samples.values() for r in rows))

    def test_it_waits_between_links_but_not_before_the_first(self):
        waits = []
        clk = Clk()
        b = build(clk, {"fresh": {"link_after": 0.0}}, ctx_s=0.0)
        T.run_timing(b, [short("A"), short("B"), short("C")], ["fresh"], pause=7.0, clock=clk.now,
                     sleep=lambda s: (waits.append(s), clk.sleep(s)), log=lambda t: None)
        self.assertEqual([w for w in waits if w == 7.0], [7.0, 7.0])

    def test_a_failing_link_is_recorded_and_the_rest_continue(self):
        clk = Clk()

        class FailsOnce(Page):
            first = True

            def goto(self, url, **kw):
                if FailsOnce.first:
                    FailsOnce.first = False
                    raise RuntimeError("net::ERR_CONNECTION_RESET")
                return super().goto(url, **kw)
        b = Browser(clk, lambda mode: FailsOnce(clk, link_after=0.0))
        samples, opens = T.run_timing(b, [short("A"), short("B")], ["fresh"], pause=0, clock=clk.now, sleep=clk.sleep)
        self.assertEqual(len(samples["fresh"]), 2)
        self.assertTrue(samples["fresh"][0]["error"].startswith("RuntimeError: net::ERR_CONNECTION_RESET"))
        self.assertNotIn("error", samples["fresh"][1])

    def test_a_mode_that_cannot_open_does_not_stop_the_others(self):
        clk = Clk()
        b = build(clk, {}, have_window=False)
        samples, opens, logs, _, _ = (lambda s, o, l: (s, o, l, None, None))(*T.run_timing(
            b, [short("A")], ["signed-in", "fresh"], pause=0, clock=clk.now, sleep=clk.sleep, log=[].append) + ([],))
        self.assertIsNone(opens["signed-in"])
        self.assertIn("could not open the window", samples["signed-in"][0]["error"])
        self.assertEqual(len(samples["fresh"]), 1)

    def test_ctrl_c_still_shows_what_was_measured_and_closes_the_windows(self):
        clk = Clk()
        calls = {"n": 0}

        def make(mode):
            return Page(clk, link_after=0.0)
        b = Browser(clk, make)
        real_sleep = clk.sleep

        def sleep(s):
            calls["n"] += 1
            if calls["n"] == 2:
                raise KeyboardInterrupt()
            real_sleep(s)
        logs = []
        samples, opens = T.run_timing(b, [short("A"), short("B"), short("C")], ["fresh"], pause=4.0, clock=clk.now, sleep=sleep, log=logs.append)
        self.assertEqual(len(samples["fresh"]), 2)
        self.assertTrue(any("Stopped by you" in l for l in logs))
        self.assertTrue(b.own[0].closed)


class Reading(unittest.TestCase):
    def summary(self, **kw):
        base = {"open_s": 2.0, "n": 5, "errors": 0, "goto": 4.0, "link": 2.0, "found": 5, "never": 0, "total": 6.0}
        return {m: dict(base, **v) for m, v in kw.items()}

    def text(self, summary):
        return "\n".join(T.verdicts(summary))

    def test_a_slow_page_is_called_out_as_the_cause(self):
        t = self.text(self.summary(fresh={"goto": 12.5, "total": 15.0}))
        self.assertIn("The page itself takes 12.5 s", t)
        self.assertIn("shorter pauses cannot fix it", t)
        self.assertIn("Opening the fresh window took only 2.0 s", t)

    def test_a_fast_page_points_at_the_waits(self):
        self.assertIn("The page opens in 4.0 s. If your links take much longer", self.text(self.summary(fresh={})))

    def test_links_that_never_appear_are_counted(self):
        t = self.text(self.summary(fresh={"never": 2, "found": 3}))
        self.assertIn("2 of 5 links never showed a 'See all reviews' link", t)

    def test_fresh_against_signed_in(self):
        fast = self.text(self.summary(fresh={"total": 20.0}, **{"signed-in": {"total": 9.0}}))
        self.assertIn("clearly faster (9.0 s against 20.0 s", fast)
        same = self.text(self.summary(fresh={"total": 12.0}, **{"signed-in": {"total": 11.0}}))
        self.assertIn("is not the cause", same)

    def test_images_blocked_or_not(self):
        helps = self.text(self.summary(fresh={"total": 20.0}, **{"fresh-noimg": {"total": 11.0}}))
        self.assertIn("makes each link faster (11.0 s against 20.0 s)", helps)
        no = self.text(self.summary(fresh={"total": 12.0}, **{"fresh-noimg": {"total": 11.5}}))
        self.assertIn("does not help much", no)

    def test_when_nothing_was_measured(self):
        s = T.summarize({"fresh": [{"error": "x"}]}, {"fresh": None})
        self.assertEqual((s["fresh"]["n"], s["fresh"]["errors"], s["fresh"]["total"]), (0, 1, None))
        self.assertIn("Nothing could be measured", self.text(s))

    def test_summary_numbers_and_report(self):
        samples = {"fresh": [{"goto_s": 4.0, "link_s": 2.0, "total_s": 6.0}, {"goto_s": 6.0, "link_s": None, "total_s": 21.0},
                             {"error": "boom"}]}
        s = T.summarize(samples, {"fresh": 1.2})["fresh"]
        self.assertEqual((s["n"], s["errors"], s["found"], s["never"]), (2, 1, 1, 1))
        self.assertEqual((s["goto"], s["link"], s["total"]), (5.0, 2.0, 13.5))
        out = []
        T.print_report({"fresh": s}, out.append)
        text = "\n".join(out)
        self.assertIn("fresh", text)
        self.assertIn("1 of 2", text)
        self.assertIn("13.5 s", text)
        self.assertIn("What this means:", text)


class CommandLine(unittest.TestCase):
    def run_main(self, argv, browser=None, connect_error=False):
        buf = io.StringIO()

        class PW:
            def __enter__(self_):
                class C:
                    def connect_over_cdp(self__, url):
                        if connect_error:
                            raise RuntimeError("ECONNREFUSED")
                        return browser
                return mock.Mock(chromium=C())

            def __exit__(self_, *a):
                return False
        fake_sync = mock.Mock(sync_playwright=lambda: PW())
        with mock.patch.dict(sys.modules, {"playwright": mock.Mock(), "playwright.sync_api": fake_sync}), redirect_stdout(buf):
            code = T.main(argv)
        return code, buf.getvalue()

    def test_no_short_links(self):
        code, text = self.run_main([COMPLETE])
        self.assertEqual(code, 2)
        self.assertIn("No short links found", text)

    def test_a_bad_mode(self):
        code, text = self.run_main([short("A"), "--modes", "turbo"])
        self.assertEqual(code, 2)
        self.assertIn("unknown mode turbo", text)

    def test_chrome_not_running(self):
        code, text = self.run_main([short("A")], connect_error=True)
        self.assertEqual(code, 1)
        self.assertIn("Start it with start_chrome.bat", text)

    def test_a_complete_run_prints_the_report(self):
        clk = Clk()
        b = build(clk, {"fresh": {"goto_s": 11.0, "link_after": 3.0}}, ctx_s=1.0)
        with mock.patch.object(T.time, "sleep", clk.sleep), mock.patch.object(T.time, "monotonic", clk.now):
            code, text = self.run_main([short("A"), short("B"), "--n", "2", "--pause", "0"], browser=b)
        self.assertEqual(code, 0)
        self.assertIn("[1/2] fresh", text)
        self.assertIn("What this means:", text)


if __name__ == "__main__":
    unittest.main(verbosity=1)
