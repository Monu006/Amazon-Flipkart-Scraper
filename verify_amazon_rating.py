"""Check that the Amazon rating fix is installed correctly. Changes nothing, needs no Chrome, touches no real data.

Run from the project folder (the one with app.py):

    python verify_amazon_rating.py
"""
import contextlib
import io
import random
import sqlite3
import sys
import tempfile
from pathlib import Path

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
for rel in ("amazon_reviews/rating_fallback.py", "backfill_amazon_ratings.py", "apply_rating_patch.py"):
    check("file exists: " + rel, (ROOT / rel).exists())

parser_src = read("amazon_reviews/parser.py")
if parser_src is None:
    check("file exists: amazon_reviews/parser.py", False)
else:
    has_import = "from .rating_fallback import fill_product_rating" in parser_src
    has_call = "fill_product_rating(soup, page.product)" in parser_src
    check("parser.py has the import line", has_import, "run  python apply_rating_patch.py")
    check("parser.py calls fill_product_rating before it reads the reviews", has_call, "run  python apply_rating_patch.py")

scraper_src = read("amazon_reviews/scraper.py")
if scraper_src is not None:
    check("scraper.py saves the product info it gets from parse_review_page (so new scrapes get the rating)",
          "parse_review_page(" in scraper_src and "upsert_product(" in scraper_src)

ok = True
try:
    from amazon_reviews.parser import parse_review_page
    check("imports without errors: amazon_reviews.parser", True)
except Exception as e:
    ok = False
    check("imports without errors: amazon_reviews.parser", False, type(e).__name__ + ": " + str(e)[:140])

if ok:
    def page(avg="4.2", ratings="3,483", reviews="784", before=""):
        return ('<html><body>' + before + '<a data-hook="product-link">Storia Tender Coconut Water</a>'
                '<div data-hook="cr-filter-info-review-rating-count">%s customer reviews</div>' % reviews +
                '<span class="aui-primitive" aria-label="%s out of 5 stars, %s ratings"></span>' % (avg, ratings) +
                '<li id="R1" data-hook="review"><span data-hook="review-star-rating"><span class="a-icon-alt">1.0 out of 5 stars</span></span>'
                '<span class="a-profile-name">A</span><span data-hook="review-date">Reviewed in India on 19 November 2026</span>'
                '<span data-hook="review-body"><span>Bad</span></span></li>'
                '<a class="a-link-normal" aria-label="4.3 out of 5 stars, 15,103 ratings">other product</a></body></html>')

    def numbers(html):
        pp = parse_review_page(html)
        return (pp.product.avg_rating, pp.product.total_ratings, pp.product.total_reviews), pp

    got, pp = numbers(page())
    check("a page shaped like the ones you checked gives rating 4.2, 3,483 ratings, 784 reviews", got == (4.2, 3483, 784), str(got))
    check("the reviews on that page are still read", len(pp.reviews) == 1 and pp.reviews[0].rating == 1.0, str(len(pp.reviews)))
    got, _ = numbers(page(before='<a class="a-link-normal" aria-label="4.9 out of 5 stars, 99,999 ratings">ad</a>'))
    check("a link to another product placed first is ignored", got == (4.2, 3483, 784), str(got))
    got, _ = numbers(page("4.0", "10", "50"))
    check("ratings fewer than reviews is not trusted: the rating stays blank", got == (None, None, 50), str(got))
    old = ('<html><body><span data-hook="rating-out-of-text">4.3 out of 5</span>'
           '<div data-hook="cr-filter-info-review-rating-count">1,590 total ratings, 100 with reviews</div></body></html>')
    got, _ = numbers(old)
    check("a page with the older markup gives exactly what it gave before (4.3, 1,590, 100)", got == (4.3, 1590, 100), str(got))
    got, _ = numbers("<html><body><p>No ratings yet.</p></body></html>")
    check("a page with no rating stays blank (never 0)", got == (None, None, None), str(got))

    try:
        import backfill_amazon_ratings as BF
        check("imports without errors: backfill_amazon_ratings", True)
        check("the backfill program recognises the installed parser as updated", BF.parser_is_patched())

        class Page:
            def __init__(self, pages):
                self.pages, self.opened = pages, []

            def goto(self, url, **kw):
                self.opened.append(url.split("/customer-reviews/")[1].split("/")[0])
                self.html = self.pages[self.opened[-1]]
                self.url = url

            def wait_for_timeout(self, ms):
                pass

            def content(self):
                return self.html

        with tempfile.TemporaryDirectory() as tmp:
            con = sqlite3.connect(str(Path(tmp) / "t.db"))
            con.executescript("CREATE TABLE products(asin TEXT PRIMARY KEY, input_url TEXT, name TEXT, avg_rating REAL, "
                              "total_ratings INTEGER, total_reviews INTEGER, last_scraped_at TEXT);"
                              "CREATE TABLE reviews(asin TEXT, review_id TEXT);")
            con.execute("INSERT INTO products VALUES('A1','u','n',NULL,NULL,NULL,'x')")
            con.execute("INSERT INTO products VALUES('A2','u','n',4.4,3156,NULL,'x')")
            con.execute("INSERT INTO reviews VALUES('A1','R1')")
            con.commit()
            BF.ensure_tables(con)
            fake = Page({"A1": page(), "A2": page("3.9", "500", "90")})
            with contextlib.redirect_stdout(io.StringIO()):
                BF.run(con, fake, BF.select_asins(con), pause=(0, 0), hourly=0, sleep=lambda s: None, rng=random.Random(1), log=lambda t: None)
            a1 = con.execute("SELECT avg_rating, total_ratings, total_reviews FROM products WHERE asin='A1'").fetchone()
            a2 = con.execute("SELECT avg_rating, total_ratings, total_reviews FROM products WHERE asin='A2'").fetchone()
            check("the backfill fills an empty product from its page", a1 == (4.2, 3483, 784), str(a1))
            check("the backfill keeps a value that was already stored (4.4 / 3,156) and fills only the empty one", a2 == (4.4, 3156, 90), str(a2))
            check("the backfill leaves the reviews table alone", con.execute("SELECT COUNT(*) FROM reviews").fetchone()[0] == 1)
            con.close()
    except Exception as e:
        check("the backfill program runs against a fake page", False, type(e).__name__ + ": " + str(e)[:200])

print()
bad = results.count(False)
print("RESULT: %d of %d checks passed" % (results.count(True), len(results)))
print("Everything is installed correctly." if not bad else "Fix the FAIL lines above, then run this again.")
sys.exit(1 if bad else 0)
