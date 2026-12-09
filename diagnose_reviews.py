"""Find out why no reviews are found.

1) Static check: which of the recent code edits are actually in your files.
2) Live check: open the reviews page in your debug Chrome and test the parser on it.

Run from the project folder, with the debug Chrome (start_chrome.bat) open and signed in:
    python diagnose_reviews.py B09BL1CLYF
A copy of the output is saved to diagnose_report.txt (it contains no review text).
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ASIN = sys.argv[1] if len(sys.argv) > 1 else "B09BL1CLYF"
LINES = []


def out(msg=""):
    print(msg)
    LINES.append(str(msg))


def read(root, rel):
    p = Path(root) / rel
    return p.read_text(encoding="utf-8", errors="ignore") if p.exists() else None


def static_checks(root):
    """Returns the number of problems found."""
    out("== 1. Code edits found in your files ==")
    rules = [
        # (file, description, test(source) -> True when OK)
        ("amazon_reviews/config.py", "Config has cdp_url", lambda s: "cdp_url" in s),
        ("amazon_reviews/urls.py", "reviews link uses /portal/customer-reviews/", lambda s: "portal/customer-reviews/{asin}" in s),
        ("amazon_reviews/urls.py", "no ',,' typo", lambda s: ",," not in s),
        ("amazon_reviews/parser.py", "review selector is NOT limited to div (old)", lambda s: 'div[data-hook="review"]' not in s),
        ("amazon_reviews/parser.py", "selector matches [data-hook=\"review\"]", lambda s: "[data-hook=\"review\"]" in s or "[data-hook='review']" in s),
        ("amazon_reviews/parser.py", "knows the show-more button", lambda s: "show-more-button" in s),
        ("amazon_reviews/browser.py", "has reviews_html_from()", lambda s: "def reviews_html_from" in s),
        ("amazon_reviews/browser.py", "has show_more()", lambda s: "def show_more" in s),
        ("amazon_reviews/browser.py", "has snapshot()", lambda s: "def snapshot" in s),
        ("amazon_reviews/browser.py", "no garbled '-> list\"\"\"' line", lambda s: '-> list"""' not in s),
        ("amazon_reviews/scraper.py", "has _load_more()", lambda s: "def _load_more" in s),
        ("amazon_reviews/scraper.py", "reads blocks with reviews_html_from", lambda s: "reviews_html_from" in s),
    ]
    problems = 0
    cache = {}
    for rel, desc, test in rules:
        if rel not in cache:
            cache[rel] = read(root, rel)
        src = cache[rel]
        if src is None:
            out(f"  MISSING FILE  {rel}")
            problems += 1
            continue
        ok = bool(test(src))
        out(f"  {'OK     ' if ok else 'PROBLEM'}  {rel}: {desc}")
        problems += 0 if ok else 1
    out(f"  -> {problems} problem(s) in the code edits" if problems else "  -> all edits present")
    return problems


def live_check(root, asin):
    out("")
    out("== 2. Live page check ==")
    sys.path.insert(0, str(root))
    from playwright.sync_api import sync_playwright
    from amazon_reviews.config import load_config
    from amazon_reviews.parser import parse_review_page
    from amazon_reviews.urls import review_page_url

    cfg = load_config(str(Path(root) / "config.toml"))
    cdp = getattr(cfg, "cdp_url", "") or "http://127.0.0.1:9222"
    url = review_page_url(cfg, asin, 1)
    out(f"  opening: {url}")
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(cdp)
        page = browser.contexts[0].new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(8000)
            out(f"  final URL : {page.url.split('?')[0]}")
            out(f"  title     : {page.title()[:90]}")
            def count(selector):
                return page.locator(selector).count()

            sel_review = '[data-hook="review"]'
            sel_li = 'li[data-hook="review"]'
            sel_div = 'div[data-hook="review"]'
            sel_more = 'a[data-hook="show-more-button"]'
            sel_form = 'form[action*="validateCaptcha"]'
            n_review, n_li, n_div = count(sel_review), count(sel_li), count(sel_div)
            n_more, n_signin, n_captcha = count(sel_more), count("#ap_email") + count("#ap_password"), count(sel_form)
            out("  [data-hook=review] blocks : " + str(n_review))
            out("    of which <li>           : " + str(n_li))
            out("    of which <div>          : " + str(n_div))
            out("  'Show more reviews' button : " + str(n_more))
            out("  sign-in form on page       : " + str(n_signin))
            out("  captcha form on page       : " + str(n_captcha))
            blocks = page.eval_on_selector_all(sel_review, "els => els.map(e => e.outerHTML)")
            parsed = parse_review_page("<ul>" + "".join(blocks) + "</ul>", cfg.marketplace_domain)
            out(f"  blocks read by the browser : {len(blocks)}")
            out(f"  reviews your parser reads  : {len(parsed.reviews)}")
            if parsed.reviews:
                r = parsed.reviews[0]
                out(f"  first review -> id={r.review_id} date={r.review_date} rating={r.rating} "
                    f"verified={r.verified} country={r.country_flag}")
        finally:
            page.close()


if __name__ == "__main__":
    problems = static_checks(ROOT)
    try:
        live_check(ROOT, ASIN)
    except Exception as e:
        out(f"  LIVE CHECK FAILED: {type(e).__name__}: {str(e)[:300]}")
    (ROOT / "diagnose_report.txt").write_text("\n".join(LINES), encoding="utf-8")
    out("")
    out("Saved diagnose_report.txt")
