"""Find where an Amazon.in product page shows its rating. Reads two pages per product, writes nothing.

Start your Chrome with start_chrome.bat and make sure you are signed in to amazon.in in it, then from the project folder:

    python inspect_amazon_rating.py B0HKNPPJ9V
    python inspect_amazon_rating.py B0HKNPPJ9V B0H5RF2HHT B0H4V3W93D     # several products, a few seconds apart

For each product it opens two pages in a new tab of your Chrome (and closes the tab again):
    1. the reviews page the scraper uses   https://www.amazon.in/portal/customer-reviews/<ASIN>/
    2. the normal product page             https://www.amazon.in/dp/<ASIN>

and prints, for each page:
    * whether it is a normal page (not a sign-in or robot-check page),
    * what the scraper's own selectors find (average rating, total ratings, reviews with text),
      i.e. exactly what the app would have saved for that product,
    * other places that usually hold a rating, and every "x out of 5" / "N ratings" text on the page.

It needs no other file of the project (only beautifulsoup4, which the Amazon app already uses).
Paste the printout, and the rating can be read from the right place.
"""
import argparse
import re
import sys
import time

ASIN_RE = re.compile(r"^[A-Z0-9]{10}$")
URL_ASIN_RE = re.compile(r"(?:/dp/|/customer-reviews/|/product-reviews/|/gp/product/)([A-Z0-9]{10})(?:[/?#]|$)", re.I)

REVIEWS_URL = "https://www.amazon.in/portal/customer-reviews/{asin}/?ie=UTF8&reviewerType=all_reviews&sortBy=recent"
PRODUCT_URL = "https://www.amazon.in/dp/{asin}"

# (label, css selector). The first three are what the scraper's parser uses today.
APP_SELECTORS = [
    ("rating-out-of-text   (app: average rating)", '[data-hook="rating-out-of-text"]'),
    ("cr-filter-info-review-rating-count   (app: total ratings, with reviews)", '[data-hook="cr-filter-info-review-rating-count"]'),
    ("total-review-count   (app: total ratings, fallback)", '[data-hook="total-review-count"]'),
]
OTHER_SELECTORS = [
    ("acrPopover (product page rating)", "#acrPopover"),
    ("acrCustomerReviewText (product page count)", "#acrCustomerReviewText"),
    ("average-star-rating", '[data-hook="average-star-rating"]'),
    ("rating-histogram / histogram table", '[data-hook="histogram-table"], #histogramTable, [data-hook="rating-histogram"]'),
    ("reviewer-type / filter info", '[data-hook="cr-filter-info-section"]'),
]

OUT_OF_RE = re.compile(r"(\d(?:[.,]\d)?)\s*out of\s*5", re.I)
RATINGS_RE = re.compile(r"([\d,]+)\s+(?:global\s+)?ratings?", re.I)
REVIEWS_RE = re.compile(r"([\d,]+)\s+(?:global\s+)?(?:with\s+)?reviews?", re.I)
BAD_TITLE = re.compile(r"sign[- ]?in|robot check|captcha|enter the characters|page not found|sorry", re.I)


# ------------------------------------------------------------------ reading the page
def make_soup(html):
    from bs4 import BeautifulSoup
    try:
        return BeautifulSoup(html or "", "lxml")
    except Exception:                                   # lxml is not installed: the built-in parser still works
        return BeautifulSoup(html or "", "html.parser")


def clean(text, n=110):
    return re.sub(r"\s+", " ", text or "").strip()[:n]


def _int(text):
    m = re.search(r"[\d,]+", text or "")
    return int(m.group(0).replace(",", "")) if m else None


def _float(text):
    m = re.search(r"\d+(?:[.,]\d+)?", text or "")
    return float(m.group(0).replace(",", ".")) if m else None


def parser_view(soup):
    """What the app's parser would save for this page: average rating, total ratings, reviews with text."""
    out = {"avg": None, "total_ratings": None, "total_reviews": None}
    el = soup.select_one('[data-hook="rating-out-of-text"]')
    out["avg"] = _float(el.get_text(" ", strip=True)) if el else None
    el = soup.select_one('[data-hook="cr-filter-info-review-rating-count"]')
    text = el.get_text(" ", strip=True) if el else ""
    m = re.search(r"([\d,]+)\s+total ratings?", text, re.I)
    if m:
        out["total_ratings"] = _int(m.group(1))
    m = re.search(r"([\d,]+)\s+with reviews?", text, re.I)
    if m:
        out["total_reviews"] = _int(m.group(1))
    if out["total_ratings"] is None:
        el = soup.select_one('[data-hook="total-review-count"]')
        if el:
            out["total_ratings"] = _int(el.get_text(" ", strip=True))
    return out


def selector_report(soup, selectors):
    rows = []
    for label, css in selectors:
        found = soup.select(css)
        first = ""
        if found:
            e = found[0]
            first = clean(e.get_text(" ", strip=True)) or clean(e.get("title") or e.get("aria-label") or "")
        rows.append((label, len(found), first))
    return rows


def text_hits(text, regex, limit=4, width=45):
    """Up to `limit` short pieces of page text around each match of `regex`."""
    out, seen = [], set()
    for m in regex.finditer(text or ""):
        a, b = max(0, m.start() - width), min(len(text), m.end() + width)
        piece = clean(text[a:b], 140)
        if piece not in seen:
            seen.add(piece)
            out.append(piece)
        if len(out) >= limit:
            break
    return out


def attribute_hits(soup, regex=OUT_OF_RE, limit=6):
    """Values of title / aria-label / alt attributes that match `regex`: Amazon often keeps '4.1 out of 5 stars' there,
    and page text does not include attributes. Returns [(tag description, value)]."""
    out, seen = [], set()
    for el in soup.find_all(True):
        for attr in ("title", "aria-label", "alt"):
            value = el.get(attr)
            if isinstance(value, str) and regex.search(value):
                key = (attr, clean(value, 80))
                if key in seen:
                    continue
                seen.add(key)
                ident = el.get("id") or el.get("data-hook") or " ".join(el.get("class") or [])[:30] or ""
                out.append(("<%s%s> %s" % (el.name, (" " + ident) if ident else "", attr), clean(value, 90)))
        for el_text in ([clean(el.get_text(" ", strip=True), 60)] if "a-icon-alt" in (el.get("class") or []) else []):
            if regex.search(el_text) and ("a-icon-alt", el_text) not in seen:
                seen.add(("a-icon-alt", el_text))
                out.append(("<%s a-icon-alt> text" % el.name, el_text))
        if len(out) >= limit:
            break
    return out[:limit]


def page_problem(url, title):
    """A reason this is not a normal page, or ''."""
    if "/ap/signin" in (url or "").lower() or "/ap/cvf" in (url or "").lower():
        return "Amazon sent you to a sign-in page. Sign in to amazon.in in this Chrome and run it again."
    if BAD_TITLE.search(title or ""):
        return "the page title is %r: a sign-in, robot-check or error page, not a normal product page." % clean(title, 60)
    return ""


def describe_page(name, url, final_url, title, html):
    """The printout for one page, as a list of lines."""
    soup = make_soup(html)
    text = soup.get_text("\n")
    out = ["--- %s" % name, "    asked for : %s" % url[:110], "    ended on  : %s" % (final_url or "")[:110],
           "    title     : %s" % clean(title, 90)]
    problem = page_problem(final_url, title)
    if problem:
        out.append("    PROBLEM   : " + problem)
        return out, {"avg": None, "total_ratings": None, "total_reviews": None}, problem
    out.append("    the page has %s characters of text" % format(len(text), ","))
    view = parser_view(soup)
    out.append("    what the app would save from this page:")
    out.append("       average rating   : %s" % (view["avg"] if view["avg"] is not None else "(nothing found)"))
    out.append("       total ratings    : %s" % (format(view["total_ratings"], ",") if view["total_ratings"] is not None else "(nothing found)"))
    out.append("       reviews with text: %s" % (format(view["total_reviews"], ",") if view["total_reviews"] is not None else "(nothing found)"))
    out.append("    the app's selectors on this page:")
    for label, n, first in selector_report(soup, APP_SELECTORS):
        out.append("       %-3s %s" % ("%dx" % n if n else "no", label) + (("  ->  " + first) if first else ""))
    out.append("    other places that usually hold a rating:")
    for label, n, first in selector_report(soup, OTHER_SELECTORS):
        out.append("       %-3s %s" % ("%dx" % n if n else "no", label) + (("  ->  " + first) if first else ""))
    attrs = attribute_hits(soup)
    out.append("    attributes (title / aria-label / alt) that say 'x out of 5': " + ("" if attrs else "none"))
    for where, value in attrs:
        out.append("       | %s = %s" % (where, value))
    for title_, regex in (("'x out of 5'", OUT_OF_RE), ("'N ratings'", RATINGS_RE), ("'N reviews'", REVIEWS_RE)):
        hits = text_hits(text, regex)
        out.append("    text that says %s: %s" % (title_, ("" if hits else "none")))
        for h in hits:
            out.append("       | " + h)
    return out, view, ""


def conclude(reviews_view, product_view, reviews_problem="", product_problem=""):
    """Plain-language conclusions from the two pages of one product."""
    lines = []
    if reviews_problem or product_problem:
        lines.append("At least one page was not a normal page (see PROBLEM above), so the comparison below is not reliable.")
    r_has = reviews_view["avg"] is not None
    p_has = product_view["avg"] is not None
    if r_has:
        lines.append("The reviews page the scraper opens DOES give a rating with the app's selectors (%s). The rating is on that page for "
                     "this product, so a product without a saved rating means the scraper missed it on a different page layout." % reviews_view["avg"])
    else:
        lines.append("The reviews page the scraper opens gives NO rating with the app's selectors. That matches the 84% of your products "
                     "that have no saved rating.")
    if not r_has and p_has:
        lines.append("The normal product page does show it (%s). Reading it there costs one extra page per product." % product_view["avg"])
    if not r_has and not p_has:
        lines.append("Neither page gave a rating with these selectors. Look at the \"attributes ... that say 'x out of 5'\" and \"text that "
                     "says 'x out of 5'\" lines above: if one shows the rating, send me those lines and I will read it from there; if "
                     "none does, this product may have no ratings yet.")
    return lines


# ------------------------------------------------------------------ command line
def asin_from(text):
    t = (text or "").strip().strip("\"'").upper()
    if ASIN_RE.match(t):
        return t
    m = URL_ASIN_RE.search(text or "")
    return m.group(1).upper() if m else ""


def open_and_read(page, url, wait_ms=4500):
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(wait_ms)
    return page.url, page.title(), page.content()


def inspect_asin(page, asin, wait_ms=4500, pause_s=3.0, sleep=time.sleep):
    """Open both pages for `asin` and return the printout lines."""
    out = ["", "=" * 78, "PRODUCT %s" % asin, "=" * 78]
    views, problems = [], []
    for i, (name, template) in enumerate((("1. the reviews page the scraper uses", REVIEWS_URL), ("2. the normal product page", PRODUCT_URL))):
        if i:
            sleep(pause_s)
        url = template.format(asin=asin)
        try:
            final, title, html = open_and_read(page, url, wait_ms)
        except Exception as e:
            out += ["--- %s" % name, "    could not open it: %s: %s" % (type(e).__name__, str(e)[:100])]
            views.append({"avg": None, "total_ratings": None, "total_reviews": None})
            problems.append("could not open")
            continue
        lines, view, problem = describe_page(name, url, final, title, html)
        out += lines
        views.append(view)
        problems.append(problem)
    out.append("--- what this means")
    for line in conclude(views[0], views[1], problems[0], problems[1]):
        out.append("    - " + line)
    return out


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Show where an Amazon.in product page keeps its rating")
    ap.add_argument("products", nargs="+", help="product codes (ASINs) or amazon.in links")
    ap.add_argument("--n", type=int, default=3, help="look at the first N products only (default 3)")
    ap.add_argument("--cdp", default="http://127.0.0.1:9222", help="Chrome's debugging address")
    args = ap.parse_args(argv)
    asins = []
    for a in args.products:
        asin = asin_from(a)
        if not asin:
            print("Not a product code or amazon.in link, skipped: %s" % a)
        elif asin not in asins:
            asins.append(asin)
    asins = asins[: max(1, args.n)]
    if not asins:
        print("No product codes given. Example: python inspect_amazon_rating.py B0HKNPPJ9V")
        return 2
    print("Looking at %d product(s): %s. Two pages each, about %d seconds in all." % (len(asins), ", ".join(asins), len(asins) * 20), flush=True)

    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.connect_over_cdp(args.cdp)
        except Exception:
            print("Could not connect to Chrome at %s. Start it with start_chrome.bat and keep it open." % args.cdp)
            return 1
        if not browser.contexts:
            print("Chrome has no open window to use. Open amazon.in in it, sign in, and run this again.")
            return 1
        page = browser.contexts[0].new_page()
        try:
            for i, asin in enumerate(asins):
                if i:
                    time.sleep(6)
                for line in inspect_asin(page, asin):
                    print(line, flush=True)
        finally:
            try:
                page.close()
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
