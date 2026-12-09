"""Find out why a Flipkart link that HAS reviews is not scraped. Reads pages in a new window of your Chrome, writes nothing.

Start Chrome with start_chrome.bat first, then from the project folder:

    python diagnose_flipkart_link.py "https://www.flipkart.com/p/p/p?pid=SOPH6YPYFQYV4FEQ"
    python diagnose_flipkart_link.py links.txt --n 2
    python diagnose_flipkart_link.py links.txt --signed-in      # use a tab in your own Chrome window (your login) instead

For each link it does up to four things and prints what it saw:
  1. opens the link and counts the review-looking dates on the page ("2 days ago", "15 days ago") and the links to a reviews page;
  2. lists clickable things that say "All reviews" / "See all reviews" (a BUTTON has no address, so the app cannot read it);
  3. if there is such a thing and no link, CLICKS it and reports where it leads;
  4. opens a reviews address built from the product code alone, and counts the dates there.
Then it says in plain words which case you are in. It needs no other file of the project (only beautifulsoup4).
"""
import argparse
import re
import sys
import time
from urllib.parse import parse_qs, urlparse

DATE_RE = re.compile(r"\b(?:\d+|a|an)\s+(?:minute|hour|day|week|month|year)s?\s+ago\b", re.I)
COUNT_RE = re.compile(r"[\d,]+\s+ratings?\s+and\s+[\d,]+\s+reviews?", re.I)
CLICK_SRC = (r"^(?:(?:see|view|read)\s+)?all\s*(?:[\d,]+\s*)?(?:ratings?\s*(?:and|&)\s*)?reviews?$"
             r"|^all\s+[\d,]+\s+reviews?$|^see\s+all$")
CLICK_RE = re.compile(CLICK_SRC, re.I)
BAD_TITLE = re.compile(r"access denied|captcha|are you a robot|unusual traffic|verify you are|page not found|404|went wrong|oops", re.I)
QUOTES = "\"'\u201c\u201d\u2018\u2019`"

JS_TEXT = "() => document.body ? document.body.innerText : ''"
JS_CLICK = r"""
(src) => {
  const rx = new RegExp(src, 'i');
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const all = [...document.querySelectorAll('a, button, [role="button"], [onclick], div, span')];
  const hits = all.filter(e => { const t = norm(e.innerText); return t.length > 0 && t.length < 50 && rx.test(t); });
  const deepest = hits.filter(h => !hits.some(o => o !== h && h.contains(o)));
  if (!deepest.length) return null;
  const e = deepest[0];
  const owner = (e.closest && e.closest('a, button, [role="button"]')) || e;          // the text often sits in a <span> inside it
  const out = {tag: owner.tagName.toLowerCase(), text: norm(e.innerText), href: owner.getAttribute('href') || ''};
  e.click();                                                                           // a click on the inner text bubbles up to the owner
  return out;
}
"""


# ------------------------------------------------------------------ reading a page
def clean(text, n=110):
    return re.sub(r"\s+", " ", text or "").strip()[:n]


def make_soup(html):
    from bs4 import BeautifulSoup
    try:
        return BeautifulSoup(html or "", "lxml")
    except Exception:
        return BeautifulSoup(html or "", "html.parser")


def review_anchors(soup, base="https://www.flipkart.com"):
    """Full addresses of every <a> that points to a /product-reviews/ page."""
    out = []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "/product-reviews/" in href:
            out.append(href if href.startswith("http") else base + href)
    return out


def clickables(soup):
    """The deepest elements whose own text says "All reviews", "See all reviews", "All 119 reviews": [(tag, text, href, kind)]."""
    hits = []
    for el in soup.find_all(["a", "button", "div", "span"]):
        text = clean(el.get_text(" ", strip=True), 60)
        if text and len(text) < 50 and CLICK_RE.match(text):
            hits.append((el, text))
    out = []
    for el, text in hits:
        if any(other is not el and el in other.parents for other, _ in hits):      # a wrapper around a deeper match
            continue
        owner = el if el.name in ("a", "button") else (el.find_parent(["a", "button"]) or el)       # the text often sits in a <span> inside it
        href = owner.get("href") or ""
        kind = "a link" if owner.name == "a" and href else ("a BUTTON" if owner.name == "button" else "a %s (not a link)" % owner.name)
        out.append((owner.name, text, href, kind))
    return out


def page_facts(page, html=None, text=None):
    """What one loaded page shows: title, size, review-looking dates, reviews links, clickables."""
    html = html if html is not None else page.content()
    text = text if text is not None else (page.evaluate(JS_TEXT) or "")
    soup = make_soup(html)
    m = COUNT_RE.search(text)
    return {"url": page.url, "title": clean(page.title(), 90), "text_len": len(text), "dates": len(DATE_RE.findall(text)),
            "count_line": m.group(0) if m else "", "anchors": review_anchors(soup), "clickables": clickables(soup)}


def is_normal(facts):
    return len(facts["title"]) >= 6 and not BAD_TITLE.search(facts["title"]) and facts["text_len"] >= 400


def wait_for_content(page, want_dates=True, max_ms=8000, poll_ms=500):
    """Wait until review dates or a reviews link appear, or give up after max_ms. Returns the facts of the last look."""
    waited = 0
    while True:
        facts = page_facts(page)
        if (want_dates and facts["dates"]) or facts["anchors"] or waited >= max_ms:
            return facts
        page.wait_for_timeout(poll_ms)
        waited += poll_ms


# ------------------------------------------------------------------ the steps
def pid_of(url):
    return (parse_qs(urlparse(url).query).get("pid") or [""])[0].strip().upper()


def direct_url(pid):
    return "https://www.flipkart.com/product/product-reviews/itme?pid=%s&lid=&aid=overall&certifiedBuyer=false&sortOrder=MOST_RECENT" % pid


def go(page, url, **kw):
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    return wait_for_content(page, **kw)


def diagnose(page, link, context_pages=lambda: 0):
    """Run the steps for one link. Returns a dict that analyse() turns into words."""
    pid = pid_of(link)
    d = {"link": link, "pid": pid, "product": None, "anchor": None, "clicked": None, "direct": None, "error": ""}
    try:
        d["product"] = go(page, link)
        prod = d["product"]
        if is_normal(prod) and prod["anchors"]:
            pick = next((a for a in prod["anchors"] if pid_of(a) == pid), prod["anchors"][0])
            d["anchor"] = dict(go(page, pick), href=pick)
            go(page, link, want_dates=False)                                    # back on the product page for the next step
        elif is_normal(prod) and prod["clickables"]:
            before = context_pages()
            hit = page.evaluate(JS_CLICK, CLICK_SRC)
            if hit:
                page.wait_for_timeout(1500)
                after = wait_for_content(page)
                d["clicked"] = dict(hit, to=after["url"], title=after["title"], dates=after["dates"], count_line=after["count_line"],
                                    navigated=after["url"] != prod["url"], new_tab=context_pages() > before,
                                    reviews_address="/product-reviews/" in after["url"])
        if is_normal(prod) and not d["anchor"]:
            d["direct"] = go(page, direct_url(pid))
    except Exception as e:
        d["error"] = "%s: %s" % (type(e).__name__, str(e)[:120])
    return d


def analyse(d):
    """Plain-language conclusion lines for one diagnosed link."""
    if d["error"]:
        return ["The page could not be opened (%s). Check your connection and Chrome, then run it again." % d["error"]]
    prod = d["product"]
    if prod is None or not is_normal(prod):
        t = prod["title"] if prod else ""
        return ["The page did not load normally (title %r, %s characters of text). It is blank, blocked or an error page, so nothing "
                "can be said about the reviews. Run it again, or try --signed-in." % (t, prod["text_len"] if prod else 0)]
    lines = []
    if d["anchor"]:
        a = d["anchor"]
        lines.append("The product page has a link to its reviews page, so the app SHOULD have found the address.")
        if a["dates"] > 0:
            lines.append("That reviews page shows %d review dates here, so the scraper should be able to read it. If the app still "
                         "failed, the problem is in the app run, not the page: send me the Run log line for this product." % a["dates"])
        else:
            lines.append("But that reviews page shows NO review dates%s. The app would find the link and then read no reviews, which "
                         "is the 'page 1 showed no reviews although Flipkart lists N' case." %
                         ((" (the page says '%s')" % a["count_line"]) if a["count_line"] else ""))
        return lines
    c = d["clicked"]
    if c:
        if c["reviews_address"] or c["navigated"] or c["new_tab"]:
            lines.append("The product page has %s that says %r, but it is not a normal link, so the app (which only reads links) "
                         "finds no reviews address and records the product as having no reviews. THIS IS THE PROBLEM." % (
                             "a %s" % c["tag"], c["text"]))
            lines.append("Clicking it leads to %s%s, which shows %d review date(s). So the address can be read by clicking it." % (
                clean(c["to"], 110), " (a new tab)" if c["new_tab"] else "", c["dates"]))
        else:
            lines.append("The page has %r (a %s) but clicking it did not open another page. The reviews may open on the same page." % (
                c["text"], c["tag"]))
    elif prod["clickables"]:
        lines.append("The page has %r but it could not be clicked." % prod["clickables"][0][1])
    if prod["dates"] > 0 and not c:
        lines.append("There are %d review date(s) ('x days ago') on the product page itself and no link to a separate reviews page. "
                     "The reviews are shown on the product page, so the app finds no reviews link and records no reviews. THIS IS THE PROBLEM." %
                     prod["dates"])
    if d["direct"] is not None:
        dr = d["direct"]
        if dr["dates"] > 0:
            lines.append("A reviews address built from the product code alone shows %d review date(s)%s. So the app can read this product "
                         "that way, without finding a link." % (dr["dates"], (" ('%s')" % dr["count_line"]) if dr["count_line"] else ""))
        else:
            lines.append("A reviews address built from the product code alone shows no review dates.")
    nothing = (prod["dates"] == 0 and not c and not prod["clickables"] and (d["direct"] is None or d["direct"]["dates"] == 0))
    if nothing:
        lines.append("The page loaded normally but shows no review dates, no reviews link and no 'All reviews' button to this browser. "
                     "Try --signed-in: the reviews may only show to a signed-in session or only on the app.")
    return lines


def render(d):
    out = ["", "=" * 78, "LINK %s" % d["link"][:100], "=" * 78]
    p = d["product"]
    if p:
        out += ["opened            : %s" % p["url"][:100], "title             : %s" % p["title"],
                "text size         : %s characters%s" % (format(p["text_len"], ","), "" if is_normal(p) else "   <- NOT a normal page"),
                "review dates      : %d  ('x days ago' style dates on the page)" % p["dates"],
                "reviews count line: %s" % (p["count_line"] or "(none)"),
                "links to a reviews page: %d%s" % (len(p["anchors"]), ("  e.g. " + clean(p["anchors"][0], 90)) if p["anchors"] else ""),
                "'All reviews' things  : %s" % (", ".join("%s %r" % (k, t) for _, t, _, k in p["clickables"]) or "none")]
    if d["anchor"]:
        a = d["anchor"]
        out += ["--- opened the reviews link", "   review dates there: %d  | count line: %s" % (a["dates"], a["count_line"] or "(none)")]
    if d["clicked"]:
        c = d["clicked"]
        out += ["--- clicked %r" % c["text"], "   went to: %s" % clean(c["to"], 100),
                "   new tab: %s | review dates there: %d" % ("yes" if c["new_tab"] else "no", c["dates"])]
    if d["direct"] is not None:
        out += ["--- opened a reviews address built from the product code alone",
                "   review dates there: %d | count line: %s" % (d["direct"]["dates"], d["direct"]["count_line"] or "(none)")]
    out.append("--- what this means")
    out += ["   - " + l for l in analyse(d)]
    return out


# ------------------------------------------------------------------ command line
def read_links(args):
    items = []
    for a in args:
        text = open(a, encoding="utf-8", errors="ignore").read().splitlines() if a.lower().endswith((".txt", ".csv")) else [a]
        for ln in text:
            ln = ln.strip().strip(QUOTES).strip().rstrip(",;").strip()
            if ln and not ln.startswith("#") and pid_of(ln):
                items.append(ln)
    return items


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Find out why a Flipkart link with reviews is not scraped")
    ap.add_argument("links", nargs="+")
    ap.add_argument("--n", type=int, default=2)
    ap.add_argument("--signed-in", action="store_true", help="use a tab in your own Chrome window (your login)")
    ap.add_argument("--cdp", default="http://127.0.0.1:9222")
    args = ap.parse_args(argv)
    links = read_links(args.links)[: max(1, args.n)]
    if not links:
        print("No Flipkart links with a pid= found.")
        return 2
    print("Looking at %d link(s): about %d seconds each." % (len(links), 40), flush=True)
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.connect_over_cdp(args.cdp)
        except Exception:
            print("Could not connect to Chrome at %s. Start it with start_chrome.bat and keep it open." % args.cdp)
            return 1
        own = None
        if args.signed_in:
            if not browser.contexts:
                print("Chrome has no open window to use for --signed-in.")
                return 1
            ctx = browser.contexts[0]
        else:
            ctx = own = browser.new_context()
        page = ctx.new_page()
        try:
            for i, link in enumerate(links):
                if i:
                    time.sleep(6)
                for line in render(diagnose(page, link, lambda: len(ctx.pages))):
                    print(line, flush=True)
        finally:
            for thing in (page, own):
                try:
                    if thing is not None:
                        thing.close()
                except Exception:
                    pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
