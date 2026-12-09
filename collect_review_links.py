"""Collect the complete reviews address of every Flipkart link into an Excel file, before scraping.

Start Chrome with start_chrome.bat first, then from the project folder:

    python collect_review_links.py links.txt
    python collect_review_links.py links.xlsx --out my_links.xlsx
    python collect_review_links.py links.txt --limit 5         # a quick trial on the first 5 links that need a lookup

It writes  flipkart_review_links.xlsx  (and a .txt with the same addresses, one per line):

    Input link | Product code (PID) | Reviews URL | Status | Note | Page title | Collected at

Links that already have the full address are copied as they are. Short links such as
https://www.flipkart.com/p/p/p?pid=TWNHKNS8A6ZCGZSY are opened once and the address behind "See all reviews" is saved,
the same thing you do by hand. Then, in the Flipkart app, upload the Excel file (or paste the .txt) and start scraping:
the app no longer has to look anything up.

It never stops because several links in a row failed. Press Ctrl+C to stop; everything collected so far is saved.
Run the same command again to carry on: finished rows are skipped and Failed rows are tried again.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Collect the complete reviews address of every Flipkart link into Excel")
    ap.add_argument("links", nargs="+", help="a .txt / .csv / .xlsx file with the links, or links")
    ap.add_argument("--out", default="flipkart_review_links.xlsx", help="the Excel file to write (default flipkart_review_links.xlsx)")
    ap.add_argument("--cdp", default="http://127.0.0.1:9222", help="Chrome's debugging address")
    ap.add_argument("--limit", type=int, default=0, help="handle only this many links that still need work (0 = all)")
    ap.add_argument("--pause-min", type=float, default=3.0, help="shortest wait between two pages, seconds (default 3)")
    ap.add_argument("--pause-max", type=float, default=6.0, help="longest wait between two pages, seconds (default 6)")
    ap.add_argument("--save-every", type=int, default=10, help="save the file after this many links (default 10)")
    ap.add_argument("--retry-no-link", action="store_true", help="look the 'No reviews link' rows up again")
    args = ap.parse_args(argv)

    from flipkart_reviews.browser import FlipkartSession
    from flipkart_reviews.collector import collect, split_args
    from flipkart_reviews.scraper import Settings

    items, missing = split_args(args.links)
    if missing:
        print("File not found: " + ", ".join(missing))
        print("The folder I am looking in is: %s" % Path.cwd())
        print("Put the file there, or give its full path, for example:  python collect_review_links.py \"D:\\Data\\links.txt\"")
        listing = sorted(p.name for p in Path.cwd().iterdir() if p.suffix.lower() in (".txt", ".csv", ".xlsx"))
        if listing:
            print("Link files in this folder: " + ", ".join(listing[:12]))
        return 2
    if not items:
        print("No links found in:", ", ".join(args.links))
        return 2
    out = Path(args.out).expanduser().resolve()
    print("%d link(s) to look at." % len(items), flush=True)
    print("The Excel file will be saved as: %s" % out, flush=True)
    try:
        with FlipkartSession(Settings(cdp_url=args.cdp)) as session:
            summary = collect(items, session, args.out, pause=(args.pause_min, args.pause_max), save_every=max(1, args.save_every),
                              retry_no_link=args.retry_no_link, limit=args.limit, log=lambda t: print(t, flush=True))
    except RuntimeError as e:                                  # Chrome is not running
        print(str(e))
        return 1

    print()
    if summary.save_failed:
        print("The Excel file could NOT be saved. The links were looked up but nothing was written.")
        for w in summary.warnings:
            print("WARNING:", w)
        return 1
    print("Saved: %s" % summary.out_path)
    if summary.txt_path:
        print("Addresses only, one per line: %s" % summary.txt_path)
    print("Links in the file: %d" % summary.total_links)
    for status, n in sorted(summary.counts.items(), key=lambda kv: -kv[1]):
        print("   %-16s %d" % (status, n))
    print("Looked up in this run: %d pages | already done earlier: %d" % (summary.looked_up, summary.skipped_done))
    for w in summary.warnings:
        print("WARNING:", w)
    failed = summary.counts.get("Failed", 0) + summary.counts.get("Needs check", 0)
    total_rows = sum(summary.counts.values()) or 1
    if failed:
        print("\n%d link(s) are marked Failed or Needs check. Run the same command again to retry the Failed ones." % failed)
        if failed * 2 > total_rows:
            print("More than half failed. Open a few of them in Chrome, and look at the Note column in the Excel file.")
    if summary.interrupted:
        print("\nStopped early. Run the same command again to carry on.")
    else:
        print("\nNext: in the Flipkart app, upload %s and click Start scraping." % Path(summary.out_path).name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
