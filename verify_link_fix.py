"""Check that the short-link update is installed correctly. Changes nothing, needs no Chrome.

Run from the project folder (the one with app_flipkart.py):

    python verify_link_fix.py
"""
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))
results = []


def check(label, ok, detail=""):
    results.append(bool(ok))
    print(("PASS  " if ok else "FAIL  ") + label + (("  -> " + detail) if (detail and not ok) else ""))


def read(rel):
    p = ROOT / rel
    return p.read_text(encoding="utf-8", errors="ignore") if p.exists() else None


print("Project folder:", ROOT)
print()
markers = {
    "flipkart_reviews/links.py": ["def parse_link", "def ref_from_urls", "def needs_resolve", "def is_placeholder_item"],
    "flipkart_reviews/scraper.py": ["class LinkProblem", "def _resolve_ref", "resolve_streak_stop", "review_links"],
    "flipkart_reviews/storage.py": ["CREATE TABLE IF NOT EXISTS links", "def get_link", "def save_link"],
    "flipkart_reviews/browser.py": ["def resolve_link", "JS_REVIEW_LINKS", "JS_CANONICAL"],
    "app_flipkart.py": ["parse_link", "needs_resolve", "no product-page address"],
    "check_links.py": ["def check_one", "def check_direct"],
}
for rel, words in markers.items():
    src = read(rel)
    if src is None:
        check("file exists: " + rel, False)
        continue
    missing = [w for w in words if w not in src]
    check(rel + " is the new version", not missing, "missing: " + ", ".join(missing))

try:
    from flipkart_reviews.links import needs_resolve, parse_link
    from flipkart_reviews.scraper import FlipkartScraper, Settings
    from flipkart_reviews.storage import Storage
    ok = True
except Exception as e:
    ok = False
    check("modules import without errors", False, type(e).__name__ + ": " + str(e)[:150])

if ok:
    r = parse_link("https://www.flipkart.com/p/p/p?pid=twnhknS8a6zcgzsy")
    check("a /p/p/p?pid=... short link is accepted", r.ok and r.pid == "TWNHKNS8A6ZCGZSY" and needs_resolve(r))
    r = parse_link("https://www.flipkart.com/product/p/itme?pid=HNYH7NYUSNYMY6TA")
    check("a /product/p/itme?pid=... placeholder link is looked up, not trusted", r.ok and needs_resolve(r))
    r = parse_link("https://www.flipkart.com/dabur-meswak-toothpaste/product-reviews/itmez3fufzgxzxqu?pid=TPSFNDWZGKYGJFFH&lid=X")
    check("a complete link is left alone", r.ok and not needs_resolve(r) and r.item_id == "itmez3fufzgxzxqu")
    check("a link with no pid is still rejected", not parse_link("https://www.flipkart.com/p/p/p").ok)

    def card(pid, i):
        return "\n".join(["4.0", "\u2022", "Title %s %d" % (pid, i), "Review for: Color Blue", "Body %s %d" % (pid, i),
                          "User %s %d" % (pid, i), ", Pune", "Helpful", "Verified Purchase", "\u00b7 3 days ago"])

    class Fake:
        """A page that stays on the short link but has its own 'See all reviews' link, like the one you copy by hand."""

        def __init__(self):
            self.resolved, self.reads = [], []

        def page_html(self):
            return ""

        def resolve_link(self, url):
            pid = parse_qs(urlparse(url).query)["pid"][0]
            self.resolved.append(pid)
            return {"final_url": url, "canonical": [],
                    "review_links": ["https://www.flipkart.com/real-name/product-reviews/itm2190554b82e02?pid=" + pid + "&lid&marketplace=FLIPKART"]}

        def read_page(self, url):
            q = parse_qs(urlparse(url).query)
            self.reads.append(urlparse(url).path)
            page = int(q.get("page", ["1"])[0])
            cards = [card(q["pid"][0], i) for i in range((page - 1) * 10, min(3, page * 10))]
            return {"cards": cards, "count_line": "27 ratings and 3 reviews", "title": "Phone Reviews: x"}

    try:
        with tempfile.TemporaryDirectory() as tmp:
            s = Settings(db_path=str(Path(tmp) / "t.db"), output_dir=tmp, debug_dir=str(Path(tmp) / "dbg"), page_delay_min=0,
                         page_delay_max=0, sort_delay_min=0, sort_delay_max=0, product_delay_min=0, product_delay_max=0,
                         resolve_delay_min=0, resolve_delay_max=0, max_pages_per_hour=0, months=0)
            links = ["https://www.flipkart.com/p/p/p?pid=AIR1", "https://www.flipkart.com/product/p/itme?pid=AIR2"]
            fake, st = Fake(), Storage(s.db_path)
            summ = FlipkartScraper(s, st, fake, sleep=lambda x: None).run(links)
            check("a short link and a placeholder link are both resolved and scraped", summ.products_ok == 2 and summ.products_failed == 0,
                  "ok %d, failed %d" % (summ.products_ok, summ.products_failed))
            check("each opened once to find its address", sorted(fake.resolved) == ["AIR1", "AIR2"], str(fake.resolved))
            check("the page's own 'See all reviews' link was used", all("/real-name/product-reviews/itm2190554b82e02" in p for p in fake.reads))
            check("the address was remembered in the database", st.get_link("AIR1") == ("real-name", "itm2190554b82e02"))
            st.close()
            fake2, st = Fake(), Storage(s.db_path)
            FlipkartScraper(s, st, fake2, sleep=lambda x: None).run(links)
            check("a re-run does not open them again", fake2.resolved == [], str(fake2.resolved))
            st.close()
    except Exception as e:
        check("the fake-Flipkart run completes", False, type(e).__name__ + ": " + str(e)[:200])

print()
bad = results.count(False)
print("RESULT: %d of %d checks passed" % (results.count(True), len(results)))
print("Everything is installed correctly." if not bad else "Fix the FAIL lines above, then run this again.")
sys.exit(1 if bad else 0)
