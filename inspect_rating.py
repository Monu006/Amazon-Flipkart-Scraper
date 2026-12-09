"""Show where a Flipkart reviews page displays the product's overall (lifetime) rating. Reads one page, writes nothing.

Start Chrome with start_chrome.bat first, then from the project folder:

    python inspect_rating.py "https://www.flipkart.com/.../product-reviews/itm...?pid=...&lid&marketplace=FLIPKART"
    python inspect_rating.py links.txt            # uses the first complete reviews link in the file
    python inspect_rating.py links.txt --n 3      # the first 3 links (3 pages, a few seconds apart)

For each page it prints:
  1. the lines around "N ratings and M reviews",
  2. lines that are just a number such as 4.3 near the top of the page (a likely overall rating),
  3. lines that look like a star breakdown (5 stars ... 1 star with counts), and the average worked out from them,
  4. labels such as aria-label / alt text that mention a rating.

It needs no other file of the project. Paste the printout and the overall-rating column can be built from what it shows.
"""
import argparse
import re
import sys
import time
from pathlib import Path

QUOTES = "\"'\u201c\u201d\u2018\u2019`"
COUNT_RE = re.compile(r"([\d,]+)\s+ratings?\s+and\s+([\d,]+)\s+reviews?", re.I)
DECIMAL_RE = re.compile(r"^[1-5]\.\d$")
STAR_WORD = re.compile(r"(\u2605|\u2B50|stars?\b)", re.I)
NUMBER_RE = re.compile(r"^\(?([\d,]{1,9})\)?$")

JS_TEXT = r"""
() => {
  const labels = [];
  document.querySelectorAll('[aria-label],[alt],[title]').forEach(e => {
    for (const a of ['aria-label', 'alt', 'title']) {
      const v = e.getAttribute(a);
      if (v && /rating|star|out of/i.test(v) && v.length < 120) labels.push(a + ': ' + v);
    }
  });
  return {text: (document.body ? document.body.innerText : '').slice(0, 30000), labels: labels.slice(0, 25)};
}
"""


def lines_of(text):
    return [ln.strip() for ln in (text or "").splitlines() if ln.strip()]


def find_count_line(lines):
    for i, ln in enumerate(lines):
        if COUNT_RE.search(ln):
            return i
    return None


def decimal_candidates(lines, limit=120):
    """Lines that are only a number like 4.3, within the first `limit` lines: likely the overall rating."""
    return [(i, ln) for i, ln in enumerate(lines[:limit]) if DECIMAL_RE.match(ln)]


def star_breakdown(lines):
    """{1..5: count} from lines such as '5 ★ 17,478', '5★', '17,478' or '5 stars' / '17,478'. Only levels that were found."""
    found = {}
    for i, ln in enumerate(lines):
        if not STAR_WORD.search(ln):
            continue
        digits = re.findall(r"[1-5]", re.sub(r"[\d,]{3,}", " ", ln))          # the star level, ignoring long counts
        if not digits:
            continue
        level = int(digits[0])
        count = None
        tail = STAR_WORD.split(ln, maxsplit=1)[-1]
        m = re.search(r"([\d,]{1,9})\s*$", tail.strip())
        if m and re.search(r"\d", m.group(1)):
            count = int(m.group(1).replace(",", ""))
        elif i + 1 < len(lines) and NUMBER_RE.match(lines[i + 1]):
            count = int(NUMBER_RE.match(lines[i + 1]).group(1).replace(",", ""))
        if count is not None and level not in found:
            found[level] = count
    return found


def average_from(breakdown):
    """The average rating worked out from a complete 1-5 star breakdown, or None if a level is missing."""
    if set(breakdown) != {1, 2, 3, 4, 5}:
        return None
    total = sum(breakdown.values())
    return round(sum(k * v for k, v in breakdown.items()) / total, 2) if total else None


def report(text, labels=None):
    """The printout as a list of lines."""
    lines, out = lines_of(text), []
    out.append("page text: %d lines" % len(lines))
    idx = find_count_line(lines)
    if idx is None:
        out.append("1. no 'N ratings and M reviews' line found on this page")
    else:
        out.append("1. lines around '%s':" % COUNT_RE.search(lines[idx]).group(0))
        for j in range(max(0, idx - 6), min(len(lines), idx + 9)):
            out.append("   %s %3d | %s" % (">>" if j == idx else "  ", j, lines[j][:110]))
    cands = decimal_candidates(lines)
    out.append("2. lines that are only a number like 4.3 in the first 120 lines: " + (", ".join("%d: %s" % c for c in cands) or "none"))
    star_lines = [(i, ln) for i, ln in enumerate(lines) if STAR_WORD.search(ln)][:15]
    out.append("3. lines mentioning stars (first 15):")
    for i, ln in star_lines:
        nxt = lines[i + 1][:30] if i + 1 < len(lines) else ""
        out.append("   %3d | %s   [next line: %s]" % (i, ln[:80], nxt))
    if not star_lines:
        out.append("   none")
    b = star_breakdown(lines)
    out.append("   breakdown read: %s" % (", ".join("%d star = %s" % (k, "{:,}".format(v)) for k, v in sorted(b.items(), reverse=True)) or "none"))
    avg = average_from(b)
    out.append("   average worked out from it: %s" % (avg if avg is not None else "not possible (a level is missing)"))
    out.append("4. labels that mention a rating: " + ("" if labels else "none"))
    for lab in (labels or [])[:12]:
        out.append("   " + lab)
    return out


def read_links(args, n):
    items = []
    for a in args:
        p = Path(a)
        if p.suffix.lower() in (".txt", ".csv") and p.exists():
            lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
        else:
            lines = [a]
        for ln in lines:
            ln = ln.strip().strip(QUOTES).strip().rstrip(",;").strip()
            if ln and not ln.startswith("#") and "/product-reviews/itm" in ln:
                items.append(ln)
    return items[: max(1, n)]


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Show where Flipkart displays a product's overall rating")
    ap.add_argument("links", nargs="+", help="a reviews link, or a .txt file with links")
    ap.add_argument("--n", type=int, default=1, help="how many links to read (default 1)")
    ap.add_argument("--cdp", default="http://127.0.0.1:9222")
    args = ap.parse_args(argv)
    links = read_links(args.links, args.n)
    if not links:
        print("No complete reviews link found (it must contain /product-reviews/itm...).")
        return 2
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.connect_over_cdp(args.cdp)
        except Exception:
            print("Could not connect to Chrome at %s. Start it with start_chrome.bat and keep it open." % args.cdp)
            return 1
        ctx = browser.new_context()
        page = ctx.new_page()
        try:
            for i, url in enumerate(links):
                if i:
                    time.sleep(6)
                print("\n=== %d. %s" % (i + 1, url[:140]))
                page.goto(url, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(6000)
                data = page.evaluate(JS_TEXT)
                for line in report(data.get("text", ""), data.get("labels")):
                    print(line)
        finally:
            ctx.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
