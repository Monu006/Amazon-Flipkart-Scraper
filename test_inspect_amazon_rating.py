"""inspect_amazon_rating.py with INVENTED page fragments and a fake Chrome (no Amazon, no network).
The fragments only test the reading logic; they are NOT copies of Amazon's real pages.
    python -m unittest discover -s tests -p "test_inspect_amazon_rating.py" -v
"""
import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import inspect_amazon_rating as R

# a reviews page where the app's selectors work
WITH_HOOKS = """<html><head><title>Customer reviews</title></head><body>
<span data-hook="rating-out-of-text">4.3 out of 5</span>
<div data-hook="cr-filter-info-review-rating-count">1,590 total ratings, 100 with reviews</div>
<div data-hook="histogram-table">5 star 61%</div></body></html>"""
# a page that shows the numbers only as text, in places the app does not look at
TEXT_ONLY = """<html><head><title>Product</title></head><body>
<span id="acrPopover" title="4.1 out of 5 stars"><span>4.1</span></span>
<span id="acrCustomerReviewText">2,345 ratings</span>
<p>Customers say it is good. 3.9 out of 5 stars from 2,345 global ratings.</p></body></html>"""
NOTHING = "<html><head><title>Product</title></head><body><p>No ratings yet.</p></body></html>"
FALLBACK = '<html><body><span data-hook="total-review-count">7</span></body></html>'


class Page:
    """pages[url_fragment] = (final_url, title, html). A missing fragment raises like a timeout."""

    def __init__(self, pages):
        self.pages, self.url, self._html, self._title, self.visited, self.waits, self.closed = pages, "", "", "", [], [], False

    def goto(self, url, **kw):
        self.visited.append((url, kw))
        for key, (final, title, html) in self.pages.items():
            if key in url:
                self.url, self._title, self._html = final or url, title, html
                return
        raise TimeoutError("page did not load")

    def wait_for_timeout(self, ms):
        self.waits.append(ms)

    def title(self):
        return self._title

    def content(self):
        return self._html

    def close(self):
        self.closed = True


class Reading(unittest.TestCase):
    def test_the_app_selectors_are_read_like_the_parser_does(self):
        v = R.parser_view(R.make_soup(WITH_HOOKS))
        self.assertEqual(v, {"avg": 4.3, "total_ratings": 1590, "total_reviews": 100})

    def test_the_fallback_count(self):
        self.assertEqual(R.parser_view(R.make_soup(FALLBACK)), {"avg": None, "total_ratings": 7, "total_reviews": None})

    def test_a_page_with_the_numbers_only_as_text_gives_the_app_nothing(self):
        v = R.parser_view(R.make_soup(TEXT_ONLY))
        self.assertEqual(v, {"avg": None, "total_ratings": None, "total_reviews": None})
        lines, view, problem = R.describe_page("p", "u", "u", "Product", TEXT_ONLY)
        text = "\n".join(lines)
        self.assertEqual(problem, "")
        self.assertIn("average rating   : (nothing found)", text)
        self.assertIn("1x  acrPopover (product page rating)  ->  4.1", text)                      # but the other places are shown
        self.assertIn("attributes (title / aria-label / alt) that say 'x out of 5':", text)
        self.assertIn("<span acrPopover> title = 4.1 out of 5 stars", text)                       # an attribute: not in the page text
        self.assertIn("3.9 out of 5 stars from 2,345 global ratings", text)
        self.assertIn("2,345 ratings", text)

    def test_attributes_and_hidden_icon_text_are_scanned(self):
        html = ('<html><body><i class="a-icon a-icon-star"><span class="a-icon-alt">4.5 out of 5 stars</span></i>'
                '<div aria-label="Rated 3.8 out of 5"></div><img alt="4.0 out of 5 stars" src="x">'
                '<div title="nothing here"></div><div aria-label="Rated 3.8 out of 5"></div></body></html>')
        hits = R.attribute_hits(R.make_soup(html))
        values = [v for _, v in hits]
        self.assertEqual(sorted(values), ["4.0 out of 5 stars", "4.5 out of 5 stars", "Rated 3.8 out of 5"])    # the repeat is listed once
        self.assertEqual(R.attribute_hits(R.make_soup("<p>none</p>")), [])
        self.assertLessEqual(len(R.attribute_hits(R.make_soup("".join('<div title="%d.0 out of 5"></div>' % (i % 5) + '<div aria-label="a%d out of 5"></div>' % i for i in range(30))))), 6)

    def test_the_selector_lines_say_found_or_no(self):
        text = "\n".join(R.describe_page("p", "u", "u", "T", WITH_HOOKS)[0])
        self.assertIn("1x  rating-out-of-text   (app: average rating)  ->  4.3 out of 5", text)
        self.assertIn("1x  cr-filter-info-review-rating-count", text)
        self.assertIn("no  total-review-count", text)
        self.assertIn("average rating   : 4.3", text)
        self.assertIn("total ratings    : 1,590", text)
        self.assertIn("reviews with text: 100", text)

    def test_text_hits_are_short_unique_and_limited(self):
        text = "4.3 out of 5 " * 20
        hits = R.text_hits(text, R.OUT_OF_RE, limit=4)
        self.assertLessEqual(len(hits), 4)
        self.assertEqual(len(hits), len(set(hits)))
        self.assertTrue(all(len(h) <= 140 for h in hits))
        self.assertEqual(R.text_hits("nothing", R.OUT_OF_RE), [])

    def test_sign_in_and_robot_pages_are_called_out_and_not_analysed(self):
        for final, title in (("https://www.amazon.in/ap/signin?x=1", "Amazon Sign-In"), ("https://www.amazon.in/x", "Robot Check"),
                             ("https://www.amazon.in/ap/cvf/request", "Verify"), ("https://www.amazon.in/x", "Sorry! Something went wrong")):
            lines, view, problem = R.describe_page("p", "u", final, title, WITH_HOOKS)
            self.assertTrue(problem, (final, title))
            self.assertIn("PROBLEM", "\n".join(lines))
            self.assertNotIn("what the app would save", "\n".join(lines))
            self.assertEqual(view["avg"], None)
        self.assertEqual(R.page_problem("https://www.amazon.in/dp/X", "Some Product : Buy Online"), "")

    def test_nothing_on_the_page(self):
        lines, view, problem = R.describe_page("p", "u", "u", "Product", NOTHING)
        self.assertEqual((problem, view["avg"]), ("", None))
        self.assertIn("text that says 'x out of 5': none", "\n".join(lines))


class Conclusions(unittest.TestCase):
    V = {"avg": 4.3, "total_ratings": 10, "total_reviews": None}
    N = {"avg": None, "total_ratings": None, "total_reviews": None}

    def test_the_three_cases(self):
        a = "\n".join(R.conclude(self.V, self.N))
        self.assertIn("DOES give a rating", a)
        self.assertIn("missed it on a different page layout", a)
        b = "\n".join(R.conclude(self.N, self.V))
        self.assertIn("gives NO rating", b)
        self.assertIn("normal product page does show it (4.3)", b)
        self.assertIn("one extra page per product", b)
        c = "\n".join(R.conclude(self.N, self.N))
        self.assertIn("Neither page gave a rating", c)
        self.assertIn("attributes", c)
        self.assertIn("may have no ratings yet", c)

    def test_a_page_problem_is_flagged(self):
        self.assertIn("not reliable", "\n".join(R.conclude(self.N, self.N, "sign-in page", "")))


class Products(unittest.TestCase):
    def test_codes_and_links(self):
        self.assertEqual(R.asin_from("b0hknppj9v"), "B0HKNPPJ9V")
        self.assertEqual(R.asin_from('"B0HKNPPJ9V"'), "B0HKNPPJ9V")
        self.assertEqual(R.asin_from("https://www.amazon.in/dp/B0H5RF2HHT?th=1"), "B0H5RF2HHT")
        self.assertEqual(R.asin_from("https://www.amazon.in/portal/customer-reviews/B0H4V3W93D/"), "B0H4V3W93D")
        self.assertEqual(R.asin_from("https://www.amazon.in/gp/product/B0H4MMYD5N"), "B0H4MMYD5N")
        for bad in ("", "hello", "B0HKNPPJ9", "https://www.flipkart.com/p/p/p?pid=TWN"):
            self.assertEqual(R.asin_from(bad), "", bad)


class OneProduct(unittest.TestCase):
    def pages(self, reviews=WITH_HOOKS, product=TEXT_ONLY, **kw):
        return {"portal/customer-reviews/B0HKNPPJ9V": (kw.get("rfinal"), kw.get("rtitle", "Reviews"), reviews),
                "/dp/B0HKNPPJ9V": (kw.get("pfinal"), kw.get("ptitle", "Product"), product)}

    def test_both_pages_are_opened_in_the_order_and_form_the_app_uses(self):
        p = Page(self.pages())
        waits = []
        lines = R.inspect_asin(p, "B0HKNPPJ9V", wait_ms=1000, pause_s=3.0, sleep=waits.append)
        self.assertEqual([v[0] for v in p.visited], [
            "https://www.amazon.in/portal/customer-reviews/B0HKNPPJ9V/?ie=UTF8&reviewerType=all_reviews&sortBy=recent",
            "https://www.amazon.in/dp/B0HKNPPJ9V"])
        self.assertTrue(all(v[1]["wait_until"] == "domcontentloaded" and v[1]["timeout"] == 60000 for v in p.visited))
        self.assertEqual((waits, p.waits), ([3.0], [1000, 1000]))                                       # a pause between the two pages only
        text = "\n".join(lines)
        self.assertIn("PRODUCT B0HKNPPJ9V", text)
        self.assertIn("1. the reviews page the scraper uses", text)
        self.assertIn("2. the normal product page", text)
        self.assertIn("what this means", text)
        self.assertIn("DOES give a rating", text)

    def test_the_case_the_database_suggests_reviews_page_empty_product_page_has_it(self):
        p = Page(self.pages(reviews=NOTHING, product=WITH_HOOKS))
        text = "\n".join(R.inspect_asin(p, "B0HKNPPJ9V", sleep=lambda s: None))
        self.assertIn("gives NO rating", text)
        self.assertIn("normal product page does show it (4.3)", text)

    def test_a_page_that_does_not_load_is_reported_and_the_other_still_runs(self):
        pages = self.pages()
        del pages["portal/customer-reviews/B0HKNPPJ9V"]
        text = "\n".join(R.inspect_asin(Page(pages), "B0HKNPPJ9V", sleep=lambda s: None))
        self.assertIn("could not open it: TimeoutError: page did not load", text)
        self.assertIn("2. the normal product page", text)
        self.assertIn("what the app would save from this page", text)

    def test_a_sign_in_page_is_reported(self):
        p = Page(self.pages(rfinal="https://www.amazon.in/ap/signin?x", rtitle="Amazon Sign-In"))
        text = "\n".join(R.inspect_asin(p, "B0HKNPPJ9V", sleep=lambda s: None))
        self.assertIn("Amazon sent you to a sign-in page", text)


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
        fake = mock.Mock(sync_playwright=lambda: PW())
        with mock.patch.dict(sys.modules, {"playwright": mock.Mock(), "playwright.sync_api": fake}), \
                mock.patch.object(R.time, "sleep", lambda s: None), contextlib.redirect_stdout(buf):
            code = R.main(argv)
        return code, buf.getvalue()

    def test_bad_input(self):
        code, text = self.run_main(["hello"])
        self.assertEqual(code, 2)
        self.assertIn("Not a product code or amazon.in link, skipped: hello", text)
        self.assertIn("No product codes given", text)

    def test_chrome_not_running_and_no_window(self):
        code, text = self.run_main(["B0HKNPPJ9V"], connect_error=True)
        self.assertEqual(code, 1)
        self.assertIn("Start it with start_chrome.bat", text)
        code, text = self.run_main(["B0HKNPPJ9V"], browser=mock.Mock(contexts=[]))
        self.assertEqual(code, 1)
        self.assertIn("Chrome has no open window", text)

    def test_a_full_run_uses_one_tab_closes_it_and_respects_n(self):
        page = Page({"/customer-reviews/": (None, "R", WITH_HOOKS), "/dp/": (None, "P", TEXT_ONLY)})
        browser = mock.Mock(contexts=[mock.Mock(new_page=lambda: page)])
        code, text = self.run_main(["B0HKNPPJ9V", "B0H5RF2HHT", "B0H4V3W93D", "B0H4MMYD5N", "--n", "2"], browser=browser)
        self.assertEqual(code, 0)
        self.assertIn("Looking at 2 product(s): B0HKNPPJ9V, B0H5RF2HHT", text)
        self.assertEqual(len(page.visited), 4)                                                              # 2 products x 2 pages
        self.assertTrue(page.closed)
        self.assertIn("PRODUCT B0H5RF2HHT", text)
        self.assertNotIn("B0H4V3W93D", text.split("Looking at")[1].split("\n")[0])


if __name__ == "__main__":
    unittest.main(verbosity=1)
