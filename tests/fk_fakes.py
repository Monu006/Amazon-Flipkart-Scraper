"""Shared fakes for the Flipkart tests. Nothing here touches Flipkart or a browser."""
import re
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from flipkart_reviews.scraper import Settings, FlipkartScraper
from flipkart_reviews.storage import Storage

SLUG = "https://www.flipkart.com/test-phone/p/itm{n:012x}?pid={pid}"


def link(pid, n=None):
    n = n if n is not None else (abs(hash(pid)) % 10 ** 9)
    return SLUG.format(n=n, pid=pid)


def pids(n, prefix="MOB"):
    return [prefix + "%09d" % i for i in range(1, n + 1)]


def card_text(pid, i, date_text="3 days ago", helpful="Helpful", body=None):
    """The visible text of one review card, in the shape Flipkart produces. Unique per (pid, i)."""
    lines = ["4.0", "\u2022", "Title %s %d" % (pid, i), "Review for: Color Blue",
             body if body is not None else "Body %s %d" % (pid, i), "User %s %d" % (pid, i), ", Pune", helpful,
             "Verified Purchase", "\u00b7 " + date_text]
    return "\n".join(lines)


class FakeFlipkart:
    """Serves review pages.

    products[pid] = {"claimed": N,                       # "N reviews" shown by Flipkart
                     "reach": {sort: (start, count)},    # review indexes that sort can reach: start..start+count-1
                     "dates": callable(i) -> text}       # optional: date text of review i
    A product not listed behaves like a product with no reviews.
    """

    def __init__(self, products=None, clock=None, load_s=0.0, fail_pids=(), blank_pids=(), flaky_empty=None):
        self.products = products or {}
        self.clock, self.load_s = clock, load_s
        self.fail_pids, self.blank_pids = set(fail_pids), set(blank_pids)
        self.flaky_empty = flaky_empty or {}          # (pid, sort, page) -> number of times to answer "empty" first
        self.calls = []
        self.html = "<html>page</html>"

    def page_html(self):
        return self.html

    def read_page(self, url):
        q = parse_qs(urlparse(url).query)
        pid, sort = q["pid"][0], q["sortOrder"][0]
        page = int(q.get("page", ["1"])[0])
        self.calls.append((pid, sort, page))
        if self.clock is not None:
            self.clock.advance(self.load_s)
        if pid in self.fail_pids:
            raise RuntimeError("simulated browser error")
        if pid in self.blank_pids:                    # blocked / changed page: no cards and no rating count
            return {"cards": [], "count_line": "", "title": ""}
        spec = self.products.get(pid, {"claimed": 0, "reach": {}})
        claimed = spec.get("claimed", 0)
        count_line = "%d ratings and %d reviews" % (max(claimed, 1) * 9, claimed) if claimed is not None else ""
        title = "Test Phone %s Reviews: Latest" % pid
        key = (pid, sort, page)
        if self.flaky_empty.get(key, 0) > 0:
            self.flaky_empty[key] -= 1
            return {"cards": [], "count_line": count_line, "title": title}
        start, count = spec.get("reach", {}).get(sort, (0, 0))
        lo, hi = start + (page - 1) * 10, min(start + count, start + page * 10)
        dates = spec.get("dates") or (lambda i: "3 days ago")
        cards = [card_text(pid, i, dates(i)) for i in range(lo, hi)] if lo < start + count else []
        return {"cards": cards, "count_line": count_line, "title": title}


class Clock:
    """A virtual clock: sleeps and page loads advance it, nothing really waits."""

    def __init__(self, start=1_800_000_000.0):
        self.t = start

    def now(self):
        return self.t

    def advance(self, s):
        self.t += s

    sleep = advance


class Sleeps:
    def __init__(self):
        self.calls = []

    def __call__(self, s):
        self.calls.append(s)

    @property
    def total(self):
        return sum(self.calls)


def settings(tmp, **kw):
    s = Settings(db_path=str(Path(tmp) / "f.db"), output_dir=str(tmp), debug_dir=str(Path(tmp) / "dbg"),
                 page_delay_min=0, page_delay_max=0, sort_delay_min=0, sort_delay_max=0,
                 product_delay_min=10, product_delay_max=10, product_delay_per_page=0,
                 max_pages_per_hour=0, max_pages_per_day=0, products_per_batch=0, batch_pause_minutes=5,
                 batch_pause_full_pages=0, months=0)
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def run(s, fake, inputs, stop_event=None, on_batch_done=None, clock=None, sleep=None):
    st = Storage(s.db_path)
    sl = sleep if sleep is not None else Sleeps()
    events = []
    sc = FlipkartScraper(s, st, fake, sleep=sl, on_event=events.append, stop_event=stop_event,
                         on_batch_done=on_batch_done, now=(clock.now if clock else None))
    summary = sc.run(inputs)
    return summary, st, sl, events


def holds(events):
    seen, out = set(), []
    for e in events:
        if e["kind"] == "batch_hold" and e["next_batch"] not in seen:
            seen.add(e["next_batch"])
            out.append(e["remaining"])
    return out
