"""Model a 1,030-product run with the REAL scraper on a virtual clock (nothing waits).

ASSUMED, not measured: the review-count mix of your products, 2.5 s per fast page read, 6.5 s per old fixed read.
"""
import math, random, sys, tempfile, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fk_fakes import Clock, FakeFlipkart, FlipkartScraper, Storage, link, settings
from flipkart_reviews.core import SORTS

SCALE = 1
N = 1030
MIXES = {
    "mostly small": [(0.60, 3, 3), (0.25, 25, 25), (0.10, 90, 90), (0.05, 1000, 120)],
    "balanced":     [(0.30, 3, 3), (0.30, 25, 25), (0.25, 90, 90), (0.15, 1000, 120)],
    "mostly big":   [(0.10, 3, 3), (0.20, 25, 25), (0.30, 90, 90), (0.40, 1000, 120)],
}
ALL4 = list(SORTS)

def build(mix, spread_dates=False):
    prods, i = {}, 0
    for w, claimed, reach in mix:
        for _ in range(round(w * N)):
            pid = "SIM%05d" % i; i += 1
            spec = {"claimed": claimed, "reach": {s: (0, reach) for s in ALL4}}
            if spread_dates:
                spec["dates"] = lambda k: "%d days ago" % (k * 2)
            prods[pid] = spec
    return prods

def run_new(mix, **over):
    prods = build(mix, spread_dates=over.pop("spread_dates", False))
    clock = Clock()
    fake = FakeFlipkart(prods, clock=clock, load_s=2.5)
    with tempfile.TemporaryDirectory() as t:
        s = settings(t, page_delay_min=4, page_delay_max=8, sort_delay_min=4, sort_delay_max=8, product_delay_min=6, product_delay_max=12,
                     product_delay_per_page=2, product_delay_cap=45, max_pages_per_hour=300 // SCALE, products_per_batch=30 // SCALE,
                     batch_pause_minutes=5, batch_pause_full_pages=300 // SCALE, months=12, max_pages_per_sort=15, stop_after_dry_pages=3)
        for k, v in over.items():
            setattr(s, k, v)
        st = Storage(s.db_path)
        st.db.execute("PRAGMA synchronous=OFF")          # model only: no need to wait for the disk
        st.db.execute("PRAGMA journal_mode=MEMORY")
        sc = FlipkartScraper(s, st, fake, sleep=clock.sleep, now=clock.now, rng=random.Random(7))
        t0 = clock.t
        summ = sc.run([link(p) for p in prods])
        hours = (clock.t - t0) * SCALE / 3600
        pages = summ.pages * SCALE
        reviews = summ.new_reviews * SCALE
        st.close()
    return hours, pages, summ.products_ok

def old_model(mix):
    LOAD, PP, SP, PRP = 6.5, 6.0, 15.0, 30.0
    pages = secs = 0.0
    for w, claimed, reach in mix:
        per_sort = min(25, (math.ceil(reach / 10) if reach else 0) + 3)
        p = per_sort * 4
        sec = p * LOAD + (p - 4) * PP + 3 * SP + PRP
        pages += w * p; secs += w * sec
    return pages * 1030, max(secs * 1030 / 3600, pages * 1030 / 150)     # the 150 pages/hour budget is the floor

out = {}
for name, mix in MIXES.items():
    row = {}
    p, h = old_model(mix); row["old"] = (h, p)
    for label, over in (("new, 4 sorts", {}),
                        ("new, 4 sorts, skip other sorts when complete", {"skip_sorts_when_complete": True}),
                        ("new, 2 sorts", {"sorts": ["MOST_RECENT", "NEGATIVE_FIRST"]}),
                        ("new, 2 sorts, months=1", {"sorts": ["MOST_RECENT", "NEGATIVE_FIRST"], "months": 1, "spread_dates": True})):
        h, pg, ok = run_new(mix, **dict(over))
        row[label] = (h, pg)
    out[name] = row
    print(name, flush=True)
    for k, (h, pg) in row.items():
        print("   %-48s %7.0f pages  %6.1f h  (%.1f days)" % (k, pg, h, h / 24), flush=True)
json.dump(out, open("/home/claude/sim_out.json", "w"))
print("DONE", flush=True)
