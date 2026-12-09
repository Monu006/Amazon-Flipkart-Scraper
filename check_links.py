"""Try a few of your Flipkart links in YOUR Chrome before a big run. Writes no reviews, changes nothing.

Start Chrome with start_chrome.bat first, then from the project folder:

    python check_links.py links.txt              # the first 5 links in the file (one link per line)
    python check_links.py links.txt --n 10
    python check_links.py "https://www.flipkart.com/p/p/p?pid=TWNHKNS8A6ZCGZSY"
    python check_links.py links.txt --direct     # extra test, see below

For each link it prints where the link landed, whether the real product address was found (from the
address bar, the page's canonical address, or the page's own "See all reviews" link), and how many
reviews the Most Recent page shows. It opens 2 pages per link and waits a few seconds between links.

--direct tests something different: it builds a reviews address from the pid alone (no product name,
no item id) and opens it. If that shows reviews, short links would not need the lookup page at all.
"""
import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))


def _verdict(cards, claimed):
    if cards:
        return "OK: %d review(s) on the first page, Flipkart lists %s" % (cards, claimed)
    if claimed == 0:
        return "OK: the product has no written reviews"
    if claimed is None:
        return "FAIL: the reviews page showed neither reviews nor a review count"
    return "CHECK: Flipkart lists %s reviews but none were read on page 1" % claimed


def _blank(raw, pid=""):
    return {"input": (raw or "").strip()[:100], "pid": pid, "verdict": "", "landed_on": "", "canonical": [],
            "review_links": [], "product_page_found": None, "cards": 0, "reviews_claimed": None}


def check_one(session, raw):
    """Test one link with a session that has resolve_link() and read_page(). Returns a dict."""
    from flipkart_reviews.core import parse_card, parse_counts, reviews_url
    from flipkart_reviews.links import needs_resolve, parse_link, ref_from_urls

    ref = parse_link(raw)
    out = _blank(raw, ref.pid)
    if not ref.ok:
        out["verdict"] = "FAIL: " + ref.error
        return out
    if needs_resolve(ref):
        data = session.resolve_link(ref.raw) or {}
        out["landed_on"] = (data.get("final_url") or "")[:150]
        out["canonical"] = [c[:150] for c in (data.get("canonical") or [])]
        out["review_links"] = [c[:150] for c in (data.get("review_links") or [])][:3]
        urls = [data.get("final_url", "")] + list(data.get("canonical") or []) + list(data.get("review_links") or [])
        found = ref_from_urls(urls, pid=ref.pid)
        out["product_page_found"] = bool(found)
        if not found:
            out["verdict"] = "FAIL: the link did not lead to a /p/itm... product page or show a reviews link"
            return out
        ref.slug, ref.item_id = found[0], found[1]
    page = session.read_page(reviews_url(ref, "MOST_RECENT", 1))
    cards = [c for c in (parse_card(t) for t in page.get("cards", [])) if c is not None]
    _, claimed = parse_counts(page.get("count_line", ""))
    out["cards"], out["reviews_claimed"] = len(cards), claimed
    out["verdict"] = _verdict(len(cards), claimed)
    return out


def check_direct(session, raw):
    """Open a reviews address built from the pid alone ("/product/product-reviews/itme?pid=...")."""
    from flipkart_reviews.core import parse_card, parse_counts, reviews_url
    from flipkart_reviews.links import parse_link

    ref = parse_link(raw)
    out = _blank(raw, ref.pid)
    if not ref.ok:
        out["verdict"] = "FAIL: " + ref.error
        return out
    ref.slug, ref.item_id = "product", "itme"
    out["landed_on"] = reviews_url(ref, "MOST_RECENT", 1)[:150]
    page = session.read_page(out["landed_on"])
    cards = [c for c in (parse_card(t) for t in page.get("cards", [])) if c is not None]
    _, claimed = parse_counts(page.get("count_line", ""))
    out["cards"], out["reviews_claimed"] = len(cards), claimed
    out["verdict"] = _verdict(len(cards), claimed)
    return out


def read_links(args):
    items = []
    for a in args:
        p = Path(a)
        if p.suffix.lower() in (".txt", ".csv") and p.exists():
            items += [ln.strip() for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines()
                      if ln.strip() and not ln.strip().startswith("#")]
        else:
            items.append(a)
    return items


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Try a few Flipkart links in your Chrome")
    ap.add_argument("links", nargs="+", help="a .txt file with one link per line, or links")
    ap.add_argument("--n", type=int, default=5, help="how many links to try (default 5)")
    ap.add_argument("--direct", action="store_true", help="test a reviews address built from the pid alone")
    args = ap.parse_args(argv)

    from flipkart_reviews.browser import FlipkartSession
    from flipkart_reviews.scraper import Settings

    items = read_links(args.links)[: max(1, args.n)]
    test = check_direct if args.direct else check_one
    results = []
    with FlipkartSession(Settings()) as session:
        for i, raw in enumerate(items):
            if i:
                time.sleep(6)
            try:
                res = test(session, raw)
            except Exception as e:
                res = _blank(raw)
                res["verdict"] = "FAIL: " + type(e).__name__ + ": " + str(e)[:120]
            results.append(res)
            print()
            print("%d. %s" % (i + 1, res["input"]))
            if res["landed_on"]:
                print("   %s: %s" % ("tried     " if args.direct else "landed on ", res["landed_on"]))
            if res["canonical"]:
                print("   canonical : " + res["canonical"][0])
            if res["review_links"]:
                print("   reviews link on the page: " + res["review_links"][0])
            print("   verdict   : " + res["verdict"])
    ok = sum(1 for r in results if r["verdict"].startswith("OK"))
    print()
    print("%d of %d links OK" % (ok, len(results)))
    if ok == len(results):
        print("These links work with the scraper. Go ahead with the run." if not args.direct else
              "A reviews address built from the pid alone works for these links.")
    else:
        print("Send me the lines above for the links that did not say OK.")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
