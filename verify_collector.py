"""Check that the link-collector update is installed correctly. Changes nothing, needs no Chrome.

Run from the project folder (the one with app_flipkart.py):

    python verify_collector.py

It also runs the collector and the scraper against a FAKE Flipkart in a temporary folder.
"""
import logging
import random
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))
logging.disable(logging.CRITICAL)        # the fake failures below would otherwise print warnings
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
    "flipkart_reviews/collector.py": ["def collect(", "def pick_reviews_url", "def links_from_upload", "def clean_link",
                                      "def _build_workbook", "def split_args", "save_failed"],
    "collect_review_links.py": ["def main", "--retry-no-link", "File not found", "The Excel file will be saved as"],
    "flipkart_reviews/scraper.py": ["resolve_streak_stop: int = 0", "page_problem_streak_stop: int = 0", "def _resolve_ref"],
    "app_flipkart.py": ["links_from_upload", "collect_review_links.py", "fk_upload_"],
    "flipkart_reviews/links.py": ["def looks_like_product_page", "def parse_link", "def ref_from_urls", "def needs_resolve",
                                  "def is_placeholder_item"],
    "flipkart_reviews/browser.py": ["def resolve_link", "JS_REVIEW_LINKS", "JS_PAGE_INFO"],
    "flipkart_reviews/storage.py": ["def get_link", "def save_link", "CREATE TABLE IF NOT EXISTS links"],
}
for rel, words in markers.items():
    src = read(rel)
    if src is None:
        check("file exists: " + rel, False)
        continue
    missing = [w for w in words if w not in src]
    check(rel + " is the new version", not missing, "missing: " + ", ".join(missing))

ok = True
for module in ("flipkart_reviews.links", "flipkart_reviews.browser", "flipkart_reviews.storage", "flipkart_reviews.scraper",
               "flipkart_reviews.collector", "flipkart_reviews.job", "flipkart_reviews.exporter"):
    try:
        __import__(module)
        check("imports without errors: " + module, True)
    except Exception as e:
        ok = False
        hint = ""
        if isinstance(e, ImportError) and "cannot import name" in str(e):
            hint = "  (a file in flipkart_reviews\\ is an older version: copy the new one from the zip)"
        check("imports without errors: " + module, False, type(e).__name__ + ": " + str(e)[:150] + hint)
if ok:
    from flipkart_reviews import collector as C
    from flipkart_reviews.scraper import FlipkartScraper, Settings
    from flipkart_reviews.storage import Storage

if ok:
    d = Settings()
    check("the automatic stop after several failures is OFF by default", d.resolve_streak_stop == 0 and d.page_problem_streak_stop == 0,
          "resolve_streak_stop=%s, page_problem_streak_stop=%s" % (d.resolve_streak_stop, d.page_problem_streak_stop))

    TITLE = "Some Product Price in India - Buy Some Product Online at Flipkart.com"
    DONE = "https://www.flipkart.com/perfora-teeth-whitening-combo-purple-serum-toothpaste-kit/product-reviews/itm2190554b82e02?pid=%s&lid&marketplace=FLIPKART"
    COMPLETE = ("https://www.flipkart.com/dabur-meswak-toothpaste/product-reviews/itmez3fufzgxzxqu?pid=TPSFNDWZGKYGJFFH"
                "&lid=LSTTPSFNDWZGKYGJFFH7VTWDM&aid=overall&certifiedBuyer=false&sortOrder=MOST_RECENT")

    def card(pid, i):
        return "\n".join(["4.0", "\u2022", "Title %s %d" % (pid, i), "Review for: Color Blue", "Body %s %d" % (pid, i),
                          "User %s %d" % (pid, i), ", Pune", "Helpful", "Verified Purchase", "\u00b7 3 days ago"])

    class Fake:
        """A1, A2: pages with a 'See all reviews' link.  A3: a normal page with no reviews link.  A4-A9: blank pages."""

        def __init__(self, forbid=False):
            self.forbid, self.resolved, self.reads = forbid, [], []

        def page_html(self):
            return ""

        def resolve_link(self, url):
            assert not self.forbid, "a lookup was attempted"
            pid = parse_qs(urlparse(url).query)["pid"][0]
            self.resolved.append(pid)
            base = {"final_url": url, "canonical": [], "review_links": [], "title": TITLE, "text_len": 3000}
            if pid in ("A1", "A2"):
                base["review_links"] = [DONE % pid]
            elif pid != "A3":
                base.update(title="", text_len=0)
            return base

        def read_page(self, url):
            q = parse_qs(urlparse(url).query)
            self.reads.append(urlparse(url).path)
            page = int(q.get("page", ["1"])[0])
            cards = [card(q["pid"][0], i) for i in range((page - 1) * 10, min(3, page * 10))]
            return {"cards": cards, "count_line": "27 ratings and 3 reviews", "title": "Phone Reviews: x"}

    try:
        with tempfile.TemporaryDirectory() as tmp:
            links = [COMPLETE] + ["https://www.flipkart.com/p/p/p?pid=A%d" % i for i in range(1, 10)]
            out = Path(tmp) / "links.xlsx"
            summ = C.collect(links, Fake(), out, sleep=lambda s: None, rng=random.Random(1))
            c = summ.counts
            check("the collector makes the Excel file", out.exists() and Path(summ.txt_path).exists())
            check("complete link copied as it is, 2 found, 1 no-reviews-link, 6 failed (and the run did not stop at 5 failures)",
                  c == {"Complete link": 1, "Found": 2, "No reviews link": 1, "Failed": 6}, str(c))
            from openpyxl import load_workbook
            rows = list(load_workbook(out).worksheets[0].iter_rows(values_only=True))
            header, body = rows[0], [dict(zip(rows[0], r)) for r in rows[1:]]
            check("the columns are Input link / Product code / Reviews URL / Status / Note / Page title / Collected at",
                  list(header) == C.COLUMNS, str(header))
            check("the reviews address is saved in full, exactly as the page gives it", body[1]["Reviews URL"] == DONE % "A1", body[1]["Reviews URL"])
            check("a file name that does not exist is reported, not read as a link",
                  C.split_args(["all_links.txt"]) == ([], ["all_links.txt"]), str(C.split_args(["all_links.txt"])))
            got = C.links_from_upload("links.xlsx", out.read_bytes())
            check("the app reads back only the rows that have an address (3)", got == [COMPLETE, DONE % "A1", DONE % "A2"], str(got))

            browser, s = Fake(forbid=True), Settings(
                db_path=str(Path(tmp) / "t.db"), output_dir=tmp, debug_dir=str(Path(tmp) / "dbg"), page_delay_min=0, page_delay_max=0,
                sort_delay_min=0, sort_delay_max=0, product_delay_min=0, product_delay_max=0, max_pages_per_hour=0, months=0)
            st = Storage(s.db_path)
            result = FlipkartScraper(s, st, browser, sleep=lambda x: None).run(got)
            check("the scraper works from those addresses without opening a lookup page",
                  result.products_ok == 3 and result.new_reviews == 9 and browser.resolved == [],
                  "ok %d, new %d, lookups %s" % (result.products_ok, result.new_reviews, browser.resolved))
            st.close()

            more = Fake()
            st = Storage(str(Path(tmp) / "t2.db"))
            s.db_path = str(Path(tmp) / "t2.db")
            result = FlipkartScraper(s, st, more, sleep=lambda x: None).run(
                ["https://www.flipkart.com/p/p/p?pid=Z%d" % i for i in range(8)])
            check("8 short links in a row that do not open are all tried; the run does not stop",
                  result.products_failed == 8 and result.stopped_early == "" and len(more.resolved) == 8,
                  "failed %d, stopped %r, tried %d" % (result.products_failed, result.stopped_early, len(more.resolved)))
            st.close()
    except Exception as e:
        check("the fake-Flipkart run completes", False, type(e).__name__ + ": " + str(e)[:200])

print()
bad = results.count(False)
print("RESULT: %d of %d checks passed" % (results.count(True), len(results)))
print("Everything is installed correctly." if not bad else "Fix the FAIL lines above, then run this again.")
sys.exit(1 if bad else 0)
