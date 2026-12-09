"""Find out where the seconds go when a Flipkart short link is opened. Changes nothing, writes no files.

Start Chrome with start_chrome.bat first, then from the project folder:

    python time_links.py links.txt                        # 5 short links, in a fresh window (what the apps use)
    python time_links.py links.txt --n 6 --modes fresh,fresh-noimg,signed-in

Modes (each one gets its own window, opened once at the start):
    fresh         a new empty window inside your Chrome, no login, no cache. This is what the apps use.
    fresh-noimg   the same, but images, videos and fonts are not downloaded.
    signed-in     a new tab in your own Chrome window (your login and cache).

For every link it prints three times:
    page opens    how long the page takes to open (until its HTML is ready)
    link appears  how long after that until the "See all reviews" link shows up (blank = never, in 15 s)
    total         both together

With several modes the links are opened one by one in every mode, in a rotating order, so no mode is always
first. It waits a few seconds between links, like the apps do. Press Ctrl+C to stop; the results so far are shown.
It needs no other file of the project, so it works even if some files are out of date.
"""
import argparse
import statistics
import sys
import time
from pathlib import Path

MAX_WAIT_S = 15.0
POLL_S = 0.25
BLOCKED_TYPES = {"image", "media", "font"}
MODE_NAMES = ("fresh", "fresh-noimg", "signed-in")
QUOTES = "\"'\u201c\u201d\u2018\u2019`"

JS_LINKS = "() => document.querySelectorAll('a[href*=\"/product-reviews/\"]').length"
JS_INFO = "() => ({title: document.title || '', text_len: document.body ? (document.body.innerText || '').length : 0})"


# ------------------------------------------------------------------ links
def is_short_link(url):
    """True for a link that still needs a lookup: no /p/itm... and no /product-reviews/itm... part."""
    low = url.lower()
    return "flipkart.com" in low and "/product-reviews/itm" not in low and "/p/itm" not in low


def read_links(args, any_link=False):
    items = []
    for a in args:
        p = Path(a)
        if p.suffix.lower() in (".txt", ".csv") and p.exists():
            lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
        else:
            lines = [a]
        for ln in lines:
            ln = ln.strip().strip(QUOTES).strip().rstrip(",;").strip()
            if ln and not ln.startswith("#"):
                items.append(ln)
    return items if any_link else [x for x in items if is_short_link(x)]


# ------------------------------------------------------------------ one link
def media_blocker(route):
    """Route handler: do not download images, videos or fonts. Everything else goes through."""
    try:
        if route.request.resource_type in BLOCKED_TYPES:
            route.abort()
        else:
            route.continue_()
    except Exception:
        pass


def time_one(page, url, clock=None, sleep=None, max_wait=MAX_WAIT_S, poll=POLL_S):
    """Open `url` and time the page and the appearance of its "See all reviews" link."""
    clock, sleep = clock or time.monotonic, sleep or time.sleep          # looked up now, so they can be replaced in tests
    t0 = clock()
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    t1 = clock()
    link_s = None
    while True:
        try:
            found = page.evaluate(JS_LINKS)
        except Exception:
            found = 0
        now = clock()
        if found:
            link_s = now - t1
            break
        if now - t1 >= max_wait:
            break
        sleep(poll)
    title, text_len = "", 0
    try:
        info = page.evaluate(JS_INFO) or {}
        title, text_len = str(info.get("title") or ""), int(info.get("text_len") or 0)
    except Exception:
        pass
    return {"goto_s": t1 - t0, "link_s": link_s, "total_s": clock() - t0, "title": title, "text_len": text_len}


# ------------------------------------------------------------------ windows
class Opened:
    def __init__(self, mode, page, ctx, own_ctx, open_s):
        self.mode, self.page, self.ctx, self.own_ctx, self.open_s = mode, page, ctx, own_ctx, open_s

    def close(self):
        for thing in (self.page, self.ctx if self.own_ctx else None):
            try:
                if thing is not None:
                    thing.close()
            except Exception:
                pass


def open_mode(browser, mode, clock=None):
    """Open the window for one mode and time how long that takes."""
    clock = clock or time.monotonic
    t0 = clock()
    if mode == "signed-in":
        if not browser.contexts:
            raise RuntimeError("Chrome has no open window to use for 'signed-in'")
        ctx, own = browser.contexts[0], False
    else:
        ctx, own = browser.new_context(), True
        if mode == "fresh-noimg":
            ctx.route("**/*", media_blocker)
    page = ctx.new_page()
    return Opened(mode, page, ctx, own, clock() - t0)


def run_timing(browser, links, modes, pause=4.0, clock=None, sleep=None, log=lambda t: None,
               max_wait=MAX_WAIT_S):
    """Open every link in every mode. Returns (samples, opens): samples[mode] is a list of result dicts;
    opens[mode] is the seconds it took to open that mode's window (None if it could not be opened)."""
    clock, sleep = clock or time.monotonic, sleep or time.sleep
    samples = {m: [] for m in modes}
    opens, opened = {}, []
    try:
        for m in modes:
            try:
                o = open_mode(browser, m, clock)
                opened.append(o)
                opens[m] = o.open_s
            except Exception as e:
                opens[m] = None
                samples[m].append({"error": "could not open the window: " + str(e)[:100]})
                log("mode %s: %s" % (m, samples[m][-1]["error"]))
        live = [o for o in opened]
        for i, url in enumerate(links):
            if i:
                sleep(pause)
            order = live[i % max(1, len(live)):] + live[:i % max(1, len(live))]      # rotate, so no mode is always first
            for o in order:
                try:
                    res = time_one(o.page, url, clock, sleep, max_wait)
                except Exception as e:
                    res = {"error": type(e).__name__ + ": " + str(e)[:100]}
                res["link"] = url
                samples[o.mode].append(res)
                log(describe(i + 1, len(links), o.mode, res))
    except KeyboardInterrupt:
        log("Stopped by you (Ctrl+C). Showing what was measured.")
    finally:
        for o in opened:
            o.close()
    return samples, opens


def describe(i, n, mode, res):
    if "error" in res:
        return "[%d/%d] %-12s ERROR %s" % (i, n, mode, res["error"])
    link = ("%5.1f s" % res["link_s"]) if res["link_s"] is not None else "  never"
    return "[%d/%d] %-12s page opens %5.1f s | link appears %s | total %5.1f s | %d characters of text" % (
        i, n, mode, res["goto_s"], link, res["total_s"], res["text_len"])


# ------------------------------------------------------------------ results
def summarize(samples, opens):
    """Averages per mode (only the links that were measured without an error)."""
    out = {}
    for mode, rows in samples.items():
        good = [r for r in rows if "error" not in r]
        found = [r["link_s"] for r in good if r["link_s"] is not None]
        out[mode] = {
            "open_s": opens.get(mode),
            "n": len(good),
            "errors": len(rows) - len(good),
            "goto": statistics.mean(r["goto_s"] for r in good) if good else None,
            "link": statistics.mean(found) if found else None,
            "found": len(found),
            "never": len(good) - len(found),
            "total": statistics.mean(r["total_s"] for r in good) if good else None,
        }
    return out


def verdicts(summary):
    """Plain-language conclusions. Only says what the numbers support."""
    lines = []
    fresh = summary.get("fresh")
    if fresh and fresh["n"]:
        if fresh["open_s"] is not None and fresh["open_s"] > 3:
            lines.append("Opening the fresh window itself took %.1f s. The apps do this once per run, not per link." % fresh["open_s"])
        elif fresh["open_s"] is not None:
            lines.append("Opening the fresh window took only %.1f s, once per run. It is not what makes each link slow." % fresh["open_s"])
        if fresh["goto"] is not None and fresh["goto"] >= 8:
            lines.append("The page itself takes %.1f s to open. That is Flipkart's page and your connection: shorter pauses cannot "
                         "fix it, and neither can fewer links." % fresh["goto"])
        elif fresh["goto"] is not None:
            lines.append("The page opens in %.1f s. If your links take much longer than that, the pauses and waits are the rest." % fresh["goto"])
        if fresh["never"]:
            lines.append("%d of %d links never showed a 'See all reviews' link and waited the full %d s each. For those, about "
                         "%d s per link is spent waiting for something that does not come." % (
                             fresh["never"], fresh["n"], int(MAX_WAIT_S), int(MAX_WAIT_S)))
    signed = summary.get("signed-in")
    if fresh and signed and fresh["total"] and signed["total"] and fresh["n"] and signed["n"]:
        if signed["total"] < 0.7 * fresh["total"]:
            lines.append("Your own signed-in window is clearly faster (%.1f s against %.1f s per link). The fresh window IS slower here; "
                         "tell me and I can add an option to use your own window for the lookup." % (signed["total"], fresh["total"]))
        else:
            lines.append("Your own signed-in window is not meaningfully faster (%.1f s against %.1f s per link), so the fresh window "
                         "is not the cause." % (signed["total"], fresh["total"]))
    noimg = summary.get("fresh-noimg")
    if fresh and noimg and fresh["total"] and noimg["total"] and fresh["n"] and noimg["n"]:
        if noimg["total"] < 0.8 * fresh["total"]:
            lines.append("Not downloading images and videos makes each link faster (%.1f s against %.1f s). I can add that as an option." % (
                noimg["total"], fresh["total"]))
        else:
            lines.append("Not downloading images and videos does not help much (%.1f s against %.1f s)." % (noimg["total"], fresh["total"]))
    if not lines:
        lines.append("Nothing could be measured. Check that Chrome was started with start_chrome.bat.")
    return lines


def print_report(summary, out=print):
    out("")
    out("%-13s %-10s %-8s %-12s %-14s %-12s %-8s" % ("mode", "window", "links", "page opens", "link appears", "never", "total"))
    for mode, s in summary.items():
        def f(v):
            return "%.1f s" % v if v is not None else "-"
        out("%-13s %-10s %-8s %-12s %-14s %-12s %-8s" % (mode, f(s["open_s"]), s["n"], f(s["goto"]), f(s["link"]),
                                                         "%d of %d" % (s["never"], s["n"]) if s["n"] else "-", f(s["total"])))
    out("")
    out("What this means:")
    for line in verdicts(summary):
        out("  - " + line)
    out("")
    out("These are averages over a few links on one connection at one time. Run it again at another time if the numbers look odd.")


# ------------------------------------------------------------------ command line
def parse_modes(text):
    modes = [m.strip().lower() for m in text.split(",") if m.strip()]
    bad = [m for m in modes if m not in MODE_NAMES]
    if bad or not modes:
        raise ValueError("unknown mode %s. Choose from: %s" % (", ".join(bad) or "(none given)", ", ".join(MODE_NAMES)))
    return list(dict.fromkeys(modes))


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Time how Flipkart short links open in your Chrome")
    ap.add_argument("links", nargs="+", help="a .txt file with one link per line, or links")
    ap.add_argument("--n", type=int, default=5, help="how many links to open (default 5)")
    ap.add_argument("--modes", default="fresh", help="comma list of: " + ", ".join(MODE_NAMES) + " (default fresh)")
    ap.add_argument("--pause", type=float, default=4.0, help="seconds to wait between links (default 4)")
    ap.add_argument("--cdp", default="http://127.0.0.1:9222", help="Chrome's debugging address")
    ap.add_argument("--any", action="store_true", help="also use links that already have a full address")
    args = ap.parse_args(argv)
    try:
        modes = parse_modes(args.modes)
    except ValueError as e:
        print(str(e))
        return 2
    links = read_links(args.links, any_link=args.any)[: max(1, args.n)]
    if not links:
        print("No short links found (links with no /p/itm... or /product-reviews/itm... part). Use --any to try other links.")
        return 2
    print("%d link(s), modes: %s. About %d minute(s) at most." % (len(links), ", ".join(modes), max(1, int(len(links) * len(modes) * (MAX_WAIT_S + 12 + args.pause) / 60))), flush=True)

    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.connect_over_cdp(args.cdp)
        except Exception:
            print("Could not connect to Chrome at %s. Start it with start_chrome.bat and keep it open." % args.cdp)
            return 1
        samples, opens = run_timing(browser, links, modes, pause=args.pause, log=lambda t: print(t, flush=True))
    print_report(summarize(samples, opens))
    return 0


if __name__ == "__main__":
    sys.exit(main())
