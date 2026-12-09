"""diagnose_flipkart_link.py with INVENTED page fragments and a fake Chrome (nothing real is opened). Run from the project folder:
    python -m unittest discover -s tests -p "test_diagnose_flipkart_link.py" -v
"""
import contextlib, io, json, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import diagnose_flipkart_link as D

SHORT = "https://www.flipkart.com/p/p/p?pid=SOPH6YPYFQYV4FEQ"
FILLER = "Home Electronics Mobiles Fashion Deals " * 20                        # makes a page look like a real, full page
TITLE = "Some Soap Price in India - Buy Some Soap Online at Flipkart.com"
REVIEWS_URL = "https://www.flipkart.com/some-soap/product-reviews/itm0123456789ab?pid=SOPH6YPYFQYV4FEQ&lid&marketplace=FLIPKART"


def page(body_html, text, title=TITLE):
    return {"html": "<html><body>" + body_html + "</body></html>", "text": FILLER + text, "title": title}


WITH_LINK = page('<a href="%s"><span>All 119 reviews</span></a>' % REVIEWS_URL, "Product 4.2 star 1,355 ratings and 119 reviews")
WITH_BUTTON = page('<div class="x"><button><span>All 119 reviews</span></button></div>', "Product 1,355 ratings and 119 reviews 2 days ago")
INLINE = page("<div>Some reviews here</div>", "Reviews 2 days ago 10 days ago 15 days ago 1 month ago")
EMPTY = page("<div>nothing</div>", "Product details only")
REVIEWS_OK = page("<div>reviews</div>", "1,355 ratings and 119 reviews 2 days ago 10 days ago")
REVIEWS_BAD = page("<div>reviews</div>", "1,355 ratings and 119 reviews")
BLANK = {"html": "<html></html>", "text": "", "title": ""}
BLOCKED = page("<div>x</div>", "text", title="Access Denied")


class Page:
    """pages[url_part] = page dict. clicking runs on_click, which may change the current page."""

    def __init__(self, pages, click=None, new_tabs=0):
        self.pages, self.cur, self.url, self.visited, self.click_result, self.on_click, self.waits = pages, None, "", [], click, None, []

    def goto(self, url, **kw):
        self.visited.append(url)
        for key, p in self.pages.items():
            if key in url:
                self.cur, self.url = p, url
                return
        raise TimeoutError("page did not load")

    def wait_for_timeout(self, ms):
        self.waits.append(ms)

    def title(self):
        return self.cur["title"]

    def content(self):
        return self.cur["html"]

    def evaluate(self, js, arg=None):
        if js == D.JS_TEXT:
            return self.cur["text"]
        if js == D.JS_CLICK:
            if self.click_result and self.on_click:
                self.on_click(self)
            return self.click_result
        raise AssertionError(js)


class Facts(unittest.TestCase):
    def test_reading_a_page(self):
        p = Page({"pid=": WITH_LINK}); p.goto(SHORT)
        f = D.page_facts(p)
        self.assertEqual((f["dates"], f["count_line"], f["anchors"]), (0, "1,355 ratings and 119 reviews", [REVIEWS_URL]))
        self.assertEqual(f["clickables"][0][1:], ("All 119 reviews", REVIEWS_URL, "a link"))
        self.assertTrue(D.is_normal(f))

    def test_dates_are_counted(self):
        p = Page({"pid=": INLINE}); p.goto(SHORT)
        self.assertEqual(D.page_facts(p)["dates"], 4)
        self.assertEqual(len(D.DATE_RE.findall("a month ago, an hour ago, 3 weeks ago, 2 Days Ago, today, 5 years")), 4)

    def test_a_button_is_found_once_and_not_its_wrapper(self):
        p = Page({"pid=": WITH_BUTTON}); p.goto(SHORT)
        c = D.page_facts(p)["clickables"]
        self.assertEqual(len(c), 1)
        self.assertEqual((c[0][0], c[0][1], c[0][3]), ("button", "All 119 reviews", "a BUTTON"))

    def test_the_click_wording(self):
        for ok in ("All reviews", "See all reviews", "View all reviews", "All 119 reviews", "all 1,119 reviews", "See all", "Read all reviews",
                   "All ratings & reviews"):
            self.assertTrue(D.CLICK_RE.match(ok), ok)
        for no in ("Ratings & Reviews", "119 reviews", "Write a review", "Reviews", "All offers", "Report abuse"):
            self.assertFalse(D.CLICK_RE.match(no), no)

    def test_normal_pages(self):
        for bad in (BLANK, BLOCKED, page("x", "", title="Hi")):
            p = Page({"pid=": bad}); p.goto(SHORT)
            self.assertFalse(D.is_normal(D.page_facts(p)))
        p = Page({"pid=": dict(BLANK, text="short", title=TITLE)}); p.goto(SHORT)
        self.assertFalse(D.is_normal(D.page_facts(p)))

    def test_pid_and_links(self):
        self.assertEqual(D.pid_of(SHORT.lower()), "SOPH6YPYFQYV4FEQ")
        self.assertEqual(D.pid_of("https://www.flipkart.com/p/p/p"), "")
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "l.txt"
            f.write_text('# x\n"%s",\nhttps://www.flipkart.com/dl/p/p/p?pid=SOPHF6YYNGMDTBAQ\nnot a link\n' % SHORT, encoding="utf-8")
            self.assertEqual(len(D.read_links([str(f)])), 2)
            self.assertEqual(D.read_links([SHORT]), [SHORT])


class Cases(unittest.TestCase):
    def run_case(self, pages, **kw):
        p = Page(pages, **kw.pop("page_kw", {}))
        if "click" in kw:
            p.click_result = kw["click"]
            p.on_click = kw.get("on_click")
        return D.diagnose(p, SHORT, context_pages=kw.get("tabs", lambda: 1)), p

    def text(self, d):
        return "\n".join(D.render(d))

    def test_a_reviews_link_that_works(self):
        d, p = self.run_case({"p/p/p": WITH_LINK, "product-reviews/itm0123456789ab": REVIEWS_OK})
        self.assertEqual((d["anchor"]["dates"], d["clicked"], d["direct"]), (2, None, None))
        t = self.text(d)
        self.assertIn("SHOULD have found the address", t); self.assertIn("shows 2 review dates", t); self.assertIn("Run log line", t)

    def test_a_reviews_link_whose_page_shows_no_reviews(self):
        d, p = self.run_case({"p/p/p": WITH_LINK, "product-reviews/itm0123456789ab": REVIEWS_BAD})
        t = self.text(d)
        self.assertIn("shows NO review dates (the page says '1,355 ratings and 119 reviews')", t)
        self.assertIn("page 1 showed no reviews although Flipkart lists N", t)

    def test_a_button_instead_of_a_link_is_the_problem_and_clicking_shows_where_it_goes(self):
        def go_to_reviews(pg):
            pg.cur, pg.url = REVIEWS_OK, REVIEWS_URL
        d, p = self.run_case({"p/p/p": WITH_BUTTON, "product/product-reviews/itme": REVIEWS_OK}, click={"tag": "button", "text": "All 119 reviews", "href": ""},
                             on_click=go_to_reviews)
        self.assertEqual((d["clicked"]["reviews_address"], d["clicked"]["navigated"], d["clicked"]["dates"]), (True, True, 2))
        t = self.text(d)
        self.assertIn("not a normal link", t); self.assertIn("THIS IS THE PROBLEM", t); self.assertIn("leads to " + REVIEWS_URL[:60], t)
        self.assertIn("--- clicked 'All 119 reviews'", t)

    def test_a_click_that_opens_a_new_tab(self):
        tabs = iter([1, 2, 2, 2])
        d, p = self.run_case({"p/p/p": WITH_BUTTON, "product/product-reviews/itme": REVIEWS_OK}, click={"tag": "button", "text": "All 119 reviews", "href": ""},
                             tabs=lambda: next(tabs))
        self.assertTrue(d["clicked"]["new_tab"])
        self.assertIn("(a new tab)", self.text(d))

    def test_a_click_that_changes_nothing(self):
        d, p = self.run_case({"p/p/p": WITH_BUTTON, "product/product-reviews/itme": REVIEWS_BAD}, click={"tag": "button", "text": "All 119 reviews", "href": ""})
        self.assertFalse(d["clicked"]["navigated"])
        self.assertIn("clicking it did not open another page", self.text(d))

    def test_reviews_shown_on_the_product_page_itself(self):
        d, p = self.run_case({"p/p/p": INLINE, "product/product-reviews/itme": REVIEWS_BAD})
        t = self.text(d)
        self.assertIn("4 review date(s)", t); self.assertIn("The reviews are shown on the product page", t); self.assertIn("THIS IS THE PROBLEM", t)
        self.assertIn("shows no review dates", t)                                  # the direct address does not help here

    def test_the_direct_address_works(self):
        d, p = self.run_case({"p/p/p": EMPTY, "product/product-reviews/itme": REVIEWS_OK})
        t = self.text(d)
        self.assertIn("built from the product code alone shows 2 review date(s) ('1,355 ratings and 119 reviews')", t)
        self.assertEqual(p.visited[-1][:60], D.direct_url("SOPH6YPYFQYV4FEQ")[:60])

    def test_nothing_anywhere(self):
        d, p = self.run_case({"p/p/p": EMPTY, "product/product-reviews/itme": EMPTY})
        self.assertIn("shows no review dates, no reviews link and no 'All reviews' button", self.text(d))
        self.assertIn("--signed-in", self.text(d))

    def test_bad_pages_and_errors(self):
        for bad in (BLANK, BLOCKED):
            d, p = self.run_case({"p/p/p": bad})
            self.assertIn("did not load normally", self.text(d))
            self.assertEqual(len(p.visited), 1)                                    # nothing else is tried on a bad page
        d, p = self.run_case({})
        self.assertIn("could not be opened (TimeoutError", self.text(d))

    def test_the_wait_polls_then_gives_up(self):
        p = Page({"p/p/p": EMPTY}); p.goto(SHORT)
        D.wait_for_content(p, max_ms=2000)
        self.assertEqual(sum(p.waits), 2000)
        p2 = Page({"p/p/p": INLINE}); p2.goto(SHORT)
        D.wait_for_content(p2)
        self.assertEqual(p2.waits, [])                                             # dates already there: no waiting


class ClickScript(unittest.TestCase):
    """JS_CLICK run in Node against a tiny stub DOM (skipped if Node is not installed)."""

    def run_js(self, elements):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        stub = """
class El { constructor(tag, text, href, parent) { this.tagName = tag; this.innerText = text; this._href = href; this.parent = parent; this.clicked = false; }
  getAttribute(n) { return n === 'href' ? this._href : null; }
  contains(o) { for (let e = o; e; e = e.parent) if (e === this) return true; return false; }
  closest(sel) { for (let e = this; e; e = e.parent) { if (e.tagName === 'BUTTON' || e.tagName === 'A') return e; } return null; }
  click() { this.clicked = true; } }
const wrapper = new El('DIV', 'All 119 reviews', '', null);
const button = new El('BUTTON', 'All 119 reviews', '', wrapper);
const inner = new El('SPAN', 'All 119 reviews', '', button);
const other = new El('A', 'Write a review', '/w', null);
const tooLong = new El('DIV', 'x'.repeat(80) + ' all reviews', '', null);
const all = %s;
const document = {querySelectorAll: () => all};
const f = %s;
const res = f(%s);
console.log(JSON.stringify({res, wrapper: wrapper.clicked, button: button.clicked, inner: inner.clicked, other: other.clicked}));
""" % (elements, D.JS_CLICK, json.dumps(D.CLICK_SRC))
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "a.js"; p.write_text(stub, encoding="utf-8")
            r = subprocess.run([node, str(p)], capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr[:300])
        return json.loads(r.stdout)

    def test_the_deepest_match_is_clicked_and_reported_as_its_button(self):
        out = self.run_js("[wrapper, button, inner, other, tooLong]")
        self.assertEqual(out["res"], {"tag": "button", "text": "All 119 reviews", "href": ""})      # reported as the button, not the span
        self.assertEqual((out["inner"], out["button"], out["wrapper"], out["other"]), (True, False, False, False))   # the text inside is clicked

    def test_nothing_to_click(self):
        out = self.run_js("[other, tooLong]")
        self.assertIsNone(out["res"]); self.assertFalse(out["other"])


class CommandLine(unittest.TestCase):
    def run_main(self, argv, browser=None, connect_error=False):
        buf = io.StringIO()
        class PW:
            def __enter__(s):
                class C:
                    def connect_over_cdp(self, url):
                        if connect_error: raise RuntimeError("ECONNREFUSED")
                        return browser
                return mock.Mock(chromium=C())
            def __exit__(s, *a): return False
        fake = mock.Mock(sync_playwright=lambda: PW())
        with mock.patch.dict(sys.modules, {"playwright": mock.Mock(), "playwright.sync_api": fake}), \
                mock.patch.object(D.time, "sleep", lambda s: None), contextlib.redirect_stdout(buf):
            code = D.main(argv)
        return code, buf.getvalue()

    def test_no_links_and_no_chrome(self):
        self.assertEqual(self.run_main(["hello"])[0], 2)
        code, text = self.run_main([SHORT], connect_error=True)
        self.assertEqual(code, 1); self.assertIn("start_chrome.bat", text)
        code, text = self.run_main([SHORT, "--signed-in"], browser=mock.Mock(contexts=[]))
        self.assertEqual(code, 1); self.assertIn("no open window", text)

    def test_a_run_uses_one_new_window_and_closes_it(self):
        page = Page({"p/p/p": WITH_LINK, "product-reviews/itm0123456789ab": REVIEWS_OK})
        ctx = mock.Mock(pages=[page], new_page=lambda: page)
        browser = mock.Mock(contexts=[], new_context=lambda: ctx)
        code, text = self.run_main([SHORT, "https://www.flipkart.com/dl/p/p/p?pid=OTHER", "--n", "1"], browser=browser)
        self.assertEqual(code, 0)
        self.assertIn("LINK " + SHORT, text); self.assertIn("what this means", text)
        self.assertNotIn("OTHER", text)
        ctx.close.assert_called_once()

if __name__ == "__main__":
    unittest.main(verbosity=1)
