"""Check that the cost-based pacing update is correctly installed in your project.

Run it from the project folder (the one that has app.py and config.toml):

    python verify_pacing_install.py

It changes nothing. It prints PASS / FAIL / NOTE lines and a final verdict.
"""
import inspect
import random
import re
import sys
from pathlib import Path

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))
results = []


def check(label, ok, detail=""):
    results.append(bool(ok))
    print(("PASS  " if ok else "FAIL  ") + label + (("  -> " + detail) if (detail and not ok) else ""))


def note(text):
    print("NOTE  " + text)


def read(rel):
    p = ROOT / rel
    return p.read_text(encoding="utf-8", errors="ignore") if p.exists() else None


print("Project folder:", ROOT)
print()

# ---- 1. files exist
for rel in ("amazon_reviews/pacing.py", "amazon_reviews/scraper.py", "amazon_reviews/config.py", "config.toml", "app.py"):
    check("file exists: " + rel, (ROOT / rel).exists())

# ---- 2. the code is the new code
cfg_src, pac_src, scr_src = read("amazon_reviews/config.py"), read("amazon_reviews/pacing.py"), read("amazon_reviews/scraper.py")
if cfg_src and pac_src and scr_src:
    for name in ("product_delay_per_page", "product_delay_cap", "batch_pause_full_pages", "batch_pause_max_minutes"):
        check("config.py has " + name, name in cfg_src)
    check("pacing.py: product_delay takes pages_used", "def product_pause(self, pages_used" in pac_src)
    check("pacing.py: batch_pause takes pages_in_batch", "def batch_pause(self, pages_in_batch" in pac_src)
    check("scraper.py passes pages to product_pause", "self.pacer.product_pause(self._last_pages)" in scr_src)
    check("scraper.py passes pages to batch_pause", "self.pacer.batch_pause(self._batch_pages)" in scr_src)
    check("scraper.py: no leftover old pause line", "pause_s = max(0, int(self.cfg.batch_pause_minutes))" not in scr_src)

# ---- 3. the modules import and behave
try:
    from amazon_reviews.config import Config, load_config
    from amazon_reviews.pacing import Pacer
    sig = inspect.signature(Pacer.product_pause)
    check("Pacer.product_pause accepts pages_used", "pages_used" in sig.parameters)
    check("Pacer.batch_pause accepts pages_in_batch", "pages_in_batch" in inspect.signature(Pacer.batch_pause).parameters)
    imported = True
except Exception as e:
    imported = False
    check("modules import without errors", False, type(e).__name__ + ": " + str(e)[:120])

# ---- 4. config.toml loads and the values do what you intend
if imported and (ROOT / "config.toml").exists():
    import logging
    warnings = []

    class _H(logging.Handler):
        def emit(self, record):
            warnings.append(record.getMessage())
    logging.getLogger().addHandler(_H())
    logging.getLogger().setLevel(logging.WARNING)
    try:
        cfg = load_config(ROOT / "config.toml")
        check("config.toml loads", True)
        check("config.toml has no unknown settings", not warnings, "; ".join(warnings)[:150])
        print()
        print("Active settings:")
        for k in ("product_delay_min", "product_delay_max", "product_delay_per_page", "product_delay_cap",
                  "max_products_per_session", "batch_pause_minutes", "batch_pause_max_minutes",
                  "batch_pause_full_pages", "max_pages_per_hour", "max_pages_per_day"):
            print("   %-26s %s" % (k, getattr(cfg, k)))
        print()
        if cfg.product_delay_per_page <= 0:
            note("product_delay_per_page is 0: every product gets one flat pause (the OLD behaviour).")
        if cfg.batch_pause_full_pages <= 0:
            note("batch_pause_full_pages is 0: every batch gets the FULL hold (the OLD behaviour).")
        if cfg.product_delay_per_page > 0 and cfg.batch_pause_full_pages > 0:
            note("cost-based pacing is ON.")

        # ---- 5. behaviour check with a recorded sleep (nothing waits)
        slept = []
        p = Pacer(cfg, None, sleep=slept.append, rng=random.Random(1))
        for _ in range(200):
            p.product_pause(1)
        lo, hi = min(slept), max(slept)
        want_lo, want_hi = cfg.product_delay_min, cfg.product_delay_max
        check("a 1-page product waits %g-%g s (measured %.1f-%.1f s)" % (want_lo, want_hi, lo, hi),
              want_lo - 0.01 <= lo and hi <= want_hi + 0.01)
        slept.clear()
        p.product_pause(1000)
        cap = max(cfg.product_delay_cap, cfg.product_delay_max) if cfg.product_delay_cap > 0 and cfg.product_delay_per_page > 0 else None
        if cap:
            check("a very heavy product is capped at %g s (measured %.1f s)" % (cap, slept[0]), slept[0] <= cap + 0.01)
        full_hold = cfg.batch_pause_minutes * 60
        h = Pacer(cfg, None, sleep=lambda s: None, rng=random.Random(1))
        if cfg.batch_pause_full_pages > 0 and cfg.batch_pause_max_minutes <= cfg.batch_pause_minutes:
            expect = int(full_hold * min(1, 30 / cfg.batch_pause_full_pages))
            check("a 30-page batch holds %d s (measured %d s)" % (expect, h.batch_pause(30)), h.batch_pause(30) == expect)
            check("a big batch holds the full %d s" % full_hold, h.batch_pause(10 ** 6) == full_hold)
    except Exception as e:
        check("config.toml loads", False, type(e).__name__ + ": " + str(e)[:150])

# ---- 6. old test file that would now fail
ui = read("tests/test_batch_ui.py")
if ui is not None:
    if re.search(r"Pacer\.product_pause\s*=\s*lambda self\s*:", ui):
        check("tests/test_batch_ui.py patched for the new product_pause", False,
              "change 'lambda self:' to 'lambda self, pages_used=None:' on the Pacer.product_pause line")
    else:
        check("tests/test_batch_ui.py is compatible", True)
else:
    note("tests/test_batch_ui.py not found (fine if you never added it).")

# ---- verdict
print()
bad = results.count(False)
print("RESULT: %d of %d checks passed" % (results.count(True), len(results)))
print("Everything is installed correctly." if not bad else "Fix the FAIL lines above, then run this again.")
sys.exit(1 if bad else 0)
