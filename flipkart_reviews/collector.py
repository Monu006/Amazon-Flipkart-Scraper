"""Collect the complete reviews address of every Flipkart link and save it in an Excel file.

Why: a short link such as  https://www.flipkart.com/p/p/p?pid=TWNHKNS8A6ZCGZSY  has no product name or item id, so
the reviews address cannot be built from it. You get it by hand by opening the link and copying the address behind
"See all reviews", for example
  https://www.flipkart.com/perfora-teeth-whitening-combo-purple-serum-toothpaste-kit/product-reviews/itm2190554b82e02?pid=TWNHKNS8A6ZCGZSY&lid&marketplace=FLIPKART

collect() does that for the whole list, one link at a time, in your own Chrome, and writes one row per link:

    Input link | Product code (PID) | Reviews URL | Status | Note | Page title | Collected at

Status:
    Complete link    the link you gave already had the full address; copied as it is, no page opened
    Found            the page's "See all reviews" link (or its real address) was read from the page
    No reviews link  the page loaded normally but has no "See all reviews" link: the product seems to have no reviews
    Needs check      the page only showed a reviews link for a DIFFERENT product code; nothing is guessed
    Failed           the page did not load properly (blank, blocked, error, browser problem): run again to retry
    Invalid link     not a usable Flipkart link (the Note says why)

The run never stops by itself because several links in a row failed. It saves the Excel file every few links and
when you press Ctrl+C, and running it again skips the rows that are already done and retries the failed ones.
The Flipkart app can read the finished file (upload it; the "Reviews URL" column is used).
"""
from __future__ import annotations

import io
import os
import random
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .links import is_placeholder_item, looks_like_product_page, needs_resolve, parse_link

COLUMNS = ["Input link", "Product code (PID)", "Reviews URL", "Status", "Note", "Page title", "Collected at"]
FOUND, COMPLETE, NO_LINK = "Found", "Complete link", "No reviews link"
FAILED, NEEDS_CHECK, INVALID = "Failed", "Needs check", "Invalid link"
DONE_STATUSES = (FOUND, COMPLETE, NO_LINK, INVALID)
SHEET = "Review links"

_ITEM = re.compile(r"/([^/]+)/(p|product-reviews)/(itm[0-9a-z]+)", re.I)
_QUOTES = "\"'\u201c\u201d\u2018\u2019`"
_LINK_COLUMN_NAMES = ("input link", "link", "links", "url", "urls", "product link", "product url", "flipkart link",
                      "flipkart url", "product links")


# ------------------------------------------------------------------ reading a link
def clean_link(text) -> str:
    """Trim spaces, surrounding quotes (a pasted "https://..." line) and a trailing comma or semicolon."""
    s = str(text if text is not None else "").strip()
    previous = None
    while s != previous:                       # e.g.  "https://...",   needs the comma and the quote removed in turn
        previous = s
        s = s.strip(_QUOTES + " \t").rstrip(",;").strip()
    return s


def _item_parts(url):
    text = clean_link(url)
    if not text:
        return None
    parts = urlparse(text if "://" in text else "https://" + text)
    host = (parts.hostname or "").lower()
    if not (host == "flipkart.com" or host.endswith(".flipkart.com")) or host.startswith("dl."):
        return None
    m = _ITEM.search(parts.path)
    if not m or is_placeholder_item(m.group(3)):
        return None
    pid = (parse_qs(parts.query).get("pid") or [""])[0].strip().upper()
    return {"slug": m.group(1), "kind": m.group(2).lower(), "item": m.group(3).lower(), "pid": pid, "url": text}


def build_reviews_url(slug, item, pid) -> str:
    """The same shape as the address behind 'See all reviews'."""
    return "https://www.flipkart.com/%s/product-reviews/%s?pid=%s&lid&marketplace=FLIPKART" % (slug, item, pid)


@dataclass
class Pick:
    url: str = ""
    source: str = ""
    mismatch_pid: str = ""
    mismatch_url: str = ""


def pick_reviews_url(data, pid) -> Pick:
    """Choose the reviews address for product code `pid` from what resolve_link() saw on the page.

    Order: the page's own reviews link for this product code (used exactly as the page gives it), then the address
    bar, then the canonical address. A link for a different product code is never used; it is only reported.
    """
    want = (pid or "").strip().upper()
    data = data or {}
    mismatch = None
    pidless = None
    for u in data.get("review_links") or []:
        p = _item_parts(u)
        if not p or p["kind"] != "product-reviews":
            continue
        if p["pid"] == want:
            return Pick(url=p["url"], source="reviews link on the page")
        if not p["pid"]:
            pidless = pidless or p
        elif mismatch is None:
            mismatch = p
    if pidless:
        return Pick(url=build_reviews_url(pidless["slug"], pidless["item"], want),
                    source="reviews link on the page (product code added)")
    candidates = [("address bar", data.get("final_url"))] + [("canonical address", c) for c in (data.get("canonical") or [])]
    for source, u in candidates:
        p = _item_parts(u)
        if not p:
            continue
        if p["pid"] and p["pid"] != want:
            mismatch = mismatch or p
            continue
        return Pick(url=build_reviews_url(p["slug"], p["item"], want), source=source)
    if mismatch:
        return Pick(mismatch_pid=mismatch["pid"], mismatch_url=mismatch["url"])
    return Pick()


# ------------------------------------------------------------------ one link
def _now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _record(raw, pid, url, status, note, title="", when=None):
    return {"Input link": raw, "Product code (PID)": pid, "Reviews URL": url, "Status": status, "Note": note,
            "Page title": (title or "")[:150], "Collected at": when or _now_text()}


def record_key(rec) -> str:
    return (rec.get("Product code (PID)") or "").strip().upper() or (rec.get("Input link") or "").strip()


def collect_one(session, raw, when=None):
    """Handle one link. `session` needs resolve_link(url) only for links without a full address."""
    raw = clean_link(raw)
    ref = parse_link(raw)
    if not ref.ok:
        return _record(raw, "", "", INVALID, ref.error, when=when)
    if not needs_resolve(ref):
        return _record(raw, ref.pid, raw, COMPLETE, "the link already has the full address", when=when)
    try:
        data = session.resolve_link(raw) or {}
    except Exception as e:                                   # one bad link must not stop the list
        return _record(raw, ref.pid, "", FAILED, "browser error: %s: %s" % (type(e).__name__, str(e)[:150]), when=when)
    title = str(data.get("title") or "")
    pick = pick_reviews_url(data, ref.pid)
    if pick.url:
        return _record(raw, ref.pid, pick.url, FOUND, pick.source, title, when)
    if pick.mismatch_pid:
        return _record(raw, ref.pid, "", NEEDS_CHECK,
                       "the page only showed a reviews link for product code %s: %s" % (pick.mismatch_pid, pick.mismatch_url[:200]),
                       title, when)
    if looks_like_product_page(data):
        return _record(raw, ref.pid, "", NO_LINK,
                       "the product page has no 'See all reviews' link, so the product seems to have no reviews", title, when)
    return _record(raw, ref.pid, "", FAILED,
                   "the page did not load properly (title %r, %s characters of text, ended at %s)"
                   % (title[:60], data.get("text_len") or 0, (data.get("final_url") or "no address")[:100]), title, when)


# ------------------------------------------------------------------ the Excel file
def read_records(path) -> dict:
    """{key: record} from an earlier output file, in sheet order. {} if the file does not exist."""
    path = Path(path)
    if not path.exists():
        return {}
    from openpyxl import load_workbook
    wb = load_workbook(str(path), read_only=True, data_only=True)
    try:
        ws = wb[SHEET] if SHEET in wb.sheetnames else wb.worksheets[0]
        rows = ws.iter_rows(values_only=True)
        header = next(rows, None) or ()
        idx = {str(h).strip(): i for i, h in enumerate(header) if h is not None}
        if "Input link" not in idx or "Status" not in idx:
            raise ValueError(str(path) + " is not a file made by this program (no 'Input link' and 'Status' columns). "
                             "Move or rename it, or use --out with another file name.")

        def cell(r, name):
            i = idx.get(name)
            return "" if i is None or i >= len(r) or r[i] is None else str(r[i]).strip()
        out = {}
        for r in rows:
            rec = {c: cell(r, c) for c in COLUMNS}
            if rec["Input link"]:
                out[record_key(rec)] = rec
        return out
    finally:
        wb.close()


def _build_workbook(df):
    """The styled workbook, built in memory first, so a problem here never touches the disk."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = SHEET
    ws.append(COLUMNS)
    for row in df.itertuples(index=False):
        ws.append([("" if v is None else v) for v in row])
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="2874F0")
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    widths = {"Input link": 55, "Product code (PID)": 20, "Reviews URL": 70, "Status": 16, "Note": 55, "Page title": 40,
              "Collected at": 20}
    for i, c in enumerate(COLUMNS, start=1):
        ws.column_dimensions[get_column_letter(i)].width = widths[c]
    bad = PatternFill("solid", fgColor="FDE9E7")
    for n, status in enumerate(df["Status"], start=2):
        if status in (FAILED, NEEDS_CHECK):
            for i in range(1, len(COLUMNS) + 1):
                ws.cell(row=n, column=i).fill = bad
    return wb


def _try_write(df, target):
    """Write the sheet to `target` through a temporary file next to it.

    Raises PermissionError / OSError when the folder or file cannot be written. The workbook is built in memory and
    saved with a single call, so the real error is never hidden by a second one, and no half-written file is left.
    """
    wb = _build_workbook(df)
    tmp = target.with_name("~" + target.name)
    try:
        wb.save(str(tmp))
        os.replace(tmp, target)
    except BaseException:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def write_records(path, rows):
    """Write the rows to `path`. Returns (path_written, used_backup).

    The file is written next to the target first and then swapped in, so a crash cannot leave half a file.
    If the target cannot be replaced (for example it is open in Excel) the rows go to "<name> (backup).xlsx".
    If that fails too, a PermissionError that names the folder is raised; the caller keeps the rows in memory.
    """
    import pandas as pd

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame([[r.get(c, "") for c in COLUMNS] for r in rows], columns=COLUMNS)
    try:
        _try_write(df, path)
        return path, False
    except PermissionError:
        alt = path.with_name("%s (backup)%s" % (path.stem, path.suffix))
        try:
            _try_write(df, alt)
            return alt, True
        except PermissionError as e:
            raise PermissionError("Windows does not allow writing in the folder %s (%s). Use --out with a file inside "
                                  "your project folder, for example --out flipkart_review_links.xlsx" % (path.parent, e)) from e


def write_txt(path, rows) -> Path:
    """One reviews address per line, ready to paste into the app. Rows without an address are left out."""
    path = Path(path)
    path.write_text("".join(r["Reviews URL"] + "\n" for r in rows if r.get("Reviews URL")), encoding="utf-8")
    return path


# ------------------------------------------------------------------ the whole list
@dataclass
class CollectSummary:
    counts: dict = field(default_factory=dict)       # status -> number of rows in the file now
    looked_up: int = 0                                # pages opened in this run
    processed: int = 0                                # links handled in this run
    skipped_done: int = 0                             # rows already done in an earlier run
    interrupted: bool = False
    out_path: str = ""
    txt_path: str = ""
    used_backup: bool = False
    warnings: list = field(default_factory=list)
    total_links: int = 0
    save_failed: bool = False                         # the last attempt to write the Excel file did not work


def _is_done(rec, retry_no_link) -> bool:
    status = rec.get("Status")
    if status == NO_LINK and retry_no_link:
        return False
    return status in DONE_STATUSES


def collect(inputs, session, out_path, *, pause=(3.0, 6.0), break_every=100, break_secs=(20.0, 40.0), save_every=10,
            retry_no_link=False, limit=0, sleep=time.sleep, rng=random, log=None, write_txt_file=True) -> CollectSummary:
    """Collect the reviews address of every link in `inputs` and keep `out_path` up to date.

    pause        seconds to wait between two page openings (random in the range)
    break_every  a longer break after this many page openings (0 = none)
    save_every   save the file after this many handled links (it is also saved at the end and on Ctrl+C)
    retry_no_link  look the 'No reviews link' rows up again
    limit        stop after handling this many links that still needed work (0 = no limit). For a quick trial.
    """
    log = log or (lambda text: None)
    out_path = Path(out_path).expanduser().resolve()         # always a full path: the folder is printed, never guessed
    existing = read_records(out_path)
    summary = CollectSummary(out_path=str(out_path))

    plan, seen = [], set()
    for raw in inputs:
        raw = clean_link(raw)
        if not raw:
            continue
        ref = parse_link(raw)
        key = ref.pid if ref.ok else raw
        if key in seen:
            continue
        seen.add(key)
        plan.append((key, raw, bool(ref.ok and needs_resolve(ref))))
    summary.total_links = len(plan)
    records = dict(existing)

    def ordered_rows():
        rows = [records[k] for k, _, _ in plan if k in records]
        in_plan = {k for k, _, _ in plan}
        rows += [r for k, r in existing.items() if k not in in_plan]      # an earlier row is never dropped
        return rows

    def save():
        rows = ordered_rows()
        try:
            path, backup = write_records(out_path, rows)
        except OSError as e:                                  # the folder cannot be written: keep going, keep the rows in memory
            summary.save_failed = True
            note = "could not save the Excel file: %s" % e
            if note not in summary.warnings:
                summary.warnings.append(note)
                log("WARNING: " + note)
            return rows
        summary.save_failed = False
        summary.out_path = str(path)
        if backup and not summary.used_backup:
            summary.warnings.append("%s could not be replaced (is it open in Excel?). The rows were saved to %s instead. "
                                    "Close the file and run again to carry on." % (out_path.name, path.name))
            log("WARNING: " + summary.warnings[-1])
        summary.used_backup = summary.used_backup or backup
        if write_txt_file:
            try:
                summary.txt_path = str(write_txt(out_path.with_suffix(".txt"), rows))
            except OSError as e:
                summary.warnings.append("could not save the .txt file: %s" % e)
        return rows

    since_save = 0
    try:
        for i, (key, raw, will_lookup) in enumerate(plan, start=1):
            old = existing.get(key)
            if old and _is_done(old, retry_no_link):
                summary.skipped_done += 1
                continue
            if limit and summary.processed >= limit:
                break
            if will_lookup:
                if summary.looked_up > 0:
                    sleep(rng.uniform(pause[0], max(pause[0], pause[1])))
                    if break_every and summary.looked_up % break_every == 0:
                        log("   (a short break after %d pages)" % summary.looked_up)
                        sleep(rng.uniform(break_secs[0], max(break_secs[0], break_secs[1])))
                summary.looked_up += 1
            rec = collect_one(session, raw)
            records[key] = rec
            summary.processed += 1
            since_save += 1
            log("[%d/%d] %s -> %s%s" % (i, len(plan), rec["Product code (PID)"] or raw[:40], rec["Status"],
                                        ("  (" + rec["Note"][:90] + ")") if rec["Status"] in (FAILED, NEEDS_CHECK, INVALID) else ""))
            if save_every and since_save >= save_every:
                save()
                since_save = 0
    except KeyboardInterrupt:
        summary.interrupted = True
        log("Stopped by you (Ctrl+C). Saving what has been collected.")
    finally:
        rows = save()
    counts = {}
    for r in rows:
        counts[r["Status"]] = counts.get(r["Status"], 0) + 1
    summary.counts = counts
    return summary


# ------------------------------------------------------------------ reading link lists
def _lines(text):
    return [clean_link(ln) for ln in text.splitlines() if clean_link(ln) and not clean_link(ln).startswith("#")]


def _frame(name, data):
    import pandas as pd
    suffix = Path(name).suffix.lower()
    buf = io.BytesIO(data)
    if suffix == ".csv":
        return pd.read_csv(buf, dtype=str, keep_default_na=False)
    return pd.read_excel(buf, sheet_name=0, dtype=str, keep_default_na=False)


def _pick_column(df, names):
    lowered = {str(c).strip().lower(): c for c in df.columns}
    for n in names:
        if n in lowered:
            return lowered[n]
    return None


def links_from_bytes(name, data, prefer_reviews_url=True):
    """Links from an uploaded .txt / .csv / .xlsx. If it has a 'Reviews URL' column (the file made by the collector)
    only the rows that have an address are returned; otherwise the link column (or the first column) is read."""
    suffix = Path(name).suffix.lower()
    if suffix not in (".csv", ".xlsx", ".xls"):
        return _lines(data.decode("utf-8", errors="ignore"))
    df = _frame(name, data)
    if df.empty:
        return []
    if prefer_reviews_url:
        col = _pick_column(df, ("reviews url",))
        if col is not None:
            return [clean_link(v) for v in df[col] if clean_link(v)]
    col = _pick_column(df, _LINK_COLUMN_NAMES)
    if col is None:
        col = df.columns[0]
    return [clean_link(v) for v in df[col] if clean_link(v)]


def links_from_upload(name, data):
    """For the app: the addresses a finished collector file holds, or the links of a plain list."""
    return links_from_bytes(name, data, prefer_reviews_url=True)


def inputs_from_file(path):
    """For the collector: the links to look up. A file made by this program is read by its 'Input link' column."""
    p = Path(path)
    return links_from_bytes(p.name, p.read_bytes(), prefer_reviews_url=False)


FILE_SUFFIXES = (".txt", ".csv", ".xlsx", ".xls")


def looks_like_file_name(arg) -> bool:
    """True for something like all_links.txt or D:\\lists\\links.xlsx, which is a file name and not a web link."""
    text = clean_link(arg)
    return bool(text) and "://" not in text and "flipkart.com" not in text.lower() and Path(text).suffix.lower() in FILE_SUFFIXES


def split_args(args):
    """(items, missing_files): links read from files and from the arguments, and the file names that do not exist."""
    items, missing = [], []
    for a in args:
        if looks_like_file_name(a):
            p = Path(clean_link(a)).expanduser()
            if p.exists():
                items += inputs_from_file(p)
            else:
                missing.append(str(p))
        elif clean_link(a):
            items.append(clean_link(a))
    return items, missing


def inputs_from_args(args):
    return split_args(args)[0]
