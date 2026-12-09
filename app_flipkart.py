"""Streamlit UI for the Flipkart review scraper.

    python -m streamlit run app_flipkart.py --server.port 8502

Start Chrome with start_chrome.bat first. No Flipkart login is needed.
"""
from __future__ import annotations

import dataclasses
from pathlib import Path

import pandas as pd
import streamlit as st

from flipkart_reviews.collector import clean_link, links_from_upload
from flipkart_reviews.core import SORTS
from flipkart_reviews.exporter import export_excel
from flipkart_reviews.job import FlipkartJob
from flipkart_reviews.links import needs_resolve, parse_link
from flipkart_reviews.scraper import Settings

BASE = Path(__file__).resolve().parent
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PREVIEW_MAX_BYTES = 3_000_000          # do not re-read big workbooks on every page refresh

st.set_page_config(page_title="Flipkart Review Scraper", page_icon="🛍️", layout="wide")


def show_table(df, container=st):
    try:
        container.dataframe(df, hide_index=True, width="stretch")
    except Exception:
        container.text(df.to_string(index=False))


class Holder:
    job = None


@st.cache_resource
def holder():
    return Holder()


def clear_all():
    h = holder()
    if h.job is not None and h.job.is_active():
        return
    h.job = None
    st.session_state["fk_links"] = ""
    st.session_state["fk_upload_n"] = st.session_state.get("fk_upload_n", 0) + 1
    st.session_state.pop("fk_full_export", None)


H = holder()
job = H.job
active = bool(job and job.is_active())

# ---------------------------------------------------------------- sidebar
d = Settings(db_path=str(BASE / "output_flipkart" / "flipkart_reviews.db"),
             output_dir=str(BASE / "output_flipkart"), debug_dir=str(BASE / "debug_flipkart"))
sb = st.sidebar
sb.header("Settings")
sb.caption("0 means no limit / off. Changes apply to the next run.")
sorts = sb.multiselect("Sort orders to scrape", list(SORTS), default=list(SORTS),
                       format_func=lambda c: SORTS[c],
                       help="Each sort shows a different slice of reviews. Duplicates across sorts are "
                            "merged into one row, and 'Found in sorts' lists every sort that showed it. "
                            "For a long list, Most Recent + Negative First halves the pages.")
months = sb.number_input("Keep reviews from the last N months (0 = all)", 0, 120, d.months,
                         help="Uses Flipkart's relative dates ('2 months ago'), so it is approximate. "
                              "Most Recent also stops early once it reaches reviews older than this.")

sb.subheader("How deep to read")
max_pages = sb.number_input("Max pages per sort", 1, 300, d.max_pages_per_sort,
                            help="About 10 reviews per page. Your tests found reviews up to roughly page 16-30.")
dry = sb.number_input("Stop a sort after N pages with nothing new", 1, 20, d.stop_after_dry_pages)
age_stop = sb.checkbox("Most Recent: stop at reviews older than the months limit", value=d.stop_recent_by_age)
skip_sorts = sb.checkbox("Skip the other sorts once the first has every review", value=d.skip_sorts_when_complete,
                         help="Saves pages on small products, but 'Found in sorts' then lists only the first sort for them.")
fast = sb.checkbox("Read pages as soon as they appear", value=d.fast_page_read,
                   help="Off = always wait 4.5 seconds per page (slower, the old behaviour).")

sb.subheader("Pacing and budgets")
delay = sb.slider("Seconds between pages", 1.0, 60.0, (float(d.page_delay_min), float(d.page_delay_max)))
hourly = sb.number_input("Max pages per hour", 0, 5000, d.max_pages_per_hour, step=30,
                         help="When reached, the app waits. Untested on Flipkart above this default: watch the first run.")
daily = sb.number_input("Max pages per day", 0, 50000, d.max_pages_per_day, step=500,
                        help="When reached, the run stops, saves a backup, and lists what is left.")

sb.subheader("Batches and backups")
per_batch = sb.number_input("Products per batch (0 = all in one batch)", 0, 2000, d.products_per_batch, step=5,
                            help="After each batch an Excel backup is saved automatically, then the app waits and continues.")
hold_min = sb.number_input("Hold between batches (minutes)", 0, 240, d.batch_pause_minutes, step=1,
                           help="The full hold. It shrinks when the batch used few pages.")
hold_max = sb.number_input("Longest hold (minutes, 0 = same as above)", 0, 240, d.batch_pause_max_minutes, step=1,
                           help="Each hold is a random length between the two.")
full_pages = sb.number_input("Pages a batch needs for the full hold (0 = always full)", 0, 5000, d.batch_pause_full_pages, step=50)

sb.subheader("Resume after a crash")
skip_done = sb.number_input("Skip products finished in the last N hours (0 = off)", 0, 720, d.skip_done_within_hours, step=6,
                            help="Paste the same full list again and products that already finished are not re-scraped.")
signed_in = sb.checkbox("Use my signed-in Flipkart session", value=False,
                        help="Off = fresh browser context with no login. Your tests showed the same reviews either way.")
n_sorts = max(1, len(sorts))
sb.caption("Worst case per product: " + str(n_sorts * int(max_pages)) + " pages.")

cfg = dataclasses.replace(
    d, sorts=[c for c in SORTS if c in sorts], months=int(months), max_pages_per_sort=int(max_pages),
    stop_after_dry_pages=int(dry), stop_recent_by_age=age_stop, skip_sorts_when_complete=skip_sorts,
    fast_page_read=fast, page_delay_min=delay[0], page_delay_max=delay[1], max_pages_per_hour=int(hourly),
    max_pages_per_day=int(daily), products_per_batch=int(per_batch), batch_pause_minutes=int(hold_min),
    batch_pause_max_minutes=int(hold_max), batch_pause_full_pages=int(full_pages),
    skip_done_within_hours=int(skip_done), signed_in=signed_in)

# ---------------------------------------------------------------- main
st.title("🛍️ Flipkart Review Scraper")
st.caption("Uses your Chrome (start_chrome.bat). Scrapes every selected sort order, keeps each review once, "
           "and records which sorts showed it. Saves an Excel backup after every batch.")

if job is not None:
    c1, c2 = st.columns([1, 4])
    c1.button("🧹 Clear / start new", on_click=clear_all, disabled=active)
    if active:
        c2.caption("A run is in progress. Use Stop in the Status section; Clear unlocks as soon as it ends.")
    else:
        c2.caption("Clears the last run from the page. Stored reviews and Excel files are kept.")

st.subheader("Product links")
col_a, col_b = st.columns([3, 2])
with col_a:
    links = st.text_area("Flipkart product or reviews links (one per line)", height=150, key="fk_links",
                         placeholder="https://www.flipkart.com/.../product-reviews/itm...?pid=...\nhttps://www.flipkart.com/p/p/p?pid=...")
with col_b:
    upload = st.file_uploader("…or upload the file made by collect_review_links.py (.xlsx, .csv, .txt)",
                              type=["xlsx", "xls", "csv", "txt"], key="fk_upload_" + str(st.session_state.get("fk_upload_n", 0)),
                              help="The 'Reviews URL' column is used. Rows without an address (no reviews link, failed) are left out.")
raw, seen = [], set()
from_file = 0
for ln in (links or "").splitlines():
    ln = clean_link(ln)
    if ln and ln not in seen:
        seen.add(ln)
        raw.append(ln)
if upload is not None:
    try:
        for ln in links_from_upload(upload.name, upload.getvalue()):
            if ln and ln not in seen:
                seen.add(ln)
                raw.append(ln)
                from_file += 1
    except Exception as e:
        st.error("Could not read " + upload.name + ": " + str(e))
if from_file:
    st.caption(str(from_file) + " link(s) read from " + upload.name + ".")
refs = [parse_link(r) for r in raw]
valid = [r for r in refs if r.ok]
bad = [r for r in refs if not r.ok]
to_find = [r for r in valid if needs_resolve(r)]
if refs:
    st.write("**" + str(len(valid)) + "** usable of **" + str(len(refs)) + "** links"
             + ((" · " + str(len(bad)) + " will be skipped") if bad else ""))
    if bad:
        show_table(pd.DataFrame([{"Input": r.raw[:90], "Problem": r.error} for r in bad[:100]]))
    if to_find:
        st.info(str(len(to_find)) + " link(s) have no product-page address (the .../p/p/p?pid=... kind). The app opens each "
                "one once to find it, which costs one extra page per product. To do that step first and keep the result, "
                "run collect_review_links.py and upload the Excel file it makes.")
    with st.expander("Preview the first 30 links"):
        show_table(pd.DataFrame([{"Input": r.raw[:90], "PID": r.pid,
                                  "Status": ("address found when scraped" if needs_resolve(r) else "OK") if r.ok else r.error}
                                 for r in refs[:30]]))

if valid and cfg.products_per_batch and len(valid) > cfg.products_per_batch:
    n_batches = -(-len(valid) // cfg.products_per_batch)
    st.info(str(len(valid)) + " products → **" + str(n_batches) + " batches** of up to " + str(cfg.products_per_batch)
            + ". After each batch an Excel backup is saved automatically, then the app holds up to "
            + str(cfg.batch_pause_minutes) + " minute(s) and continues with the next products.")

start_disabled = active or not valid or not sorts
if st.button("▶ Start scraping", type="primary", disabled=start_disabled):
    H.job = FlipkartJob(cfg, raw).start()
    st.rerun()
if not sorts:
    st.warning("Pick at least one sort order in the sidebar.")


@st.fragment(run_every=2 if active else None)
def status_panel():
    j = H.job
    if j is None:
        return
    st.subheader("Status")
    if j.status == "holding":
        mins, secs = divmod(int(j.hold_remaining), 60)
        st.info("Batch " + str(j.batch_no) + " of " + str(j.batches_total) + " is finished and its Excel backup is saved. "
                "Batch " + str(j.hold_next) + " starts in **" + format(mins, "02d") + ":" + format(secs, "02d")
                + "**. Stop works during the wait.")
    elif j.status == "running":
        st.write("Product **" + (j.current_pid or "…") + "** (" + str(j.product_index) + " of "
                 + str(j.product_total) + ") · " + (j.current_sort or "…") + " · page " + str(j.page))
    if j.batches_total > 1:
        st.caption("Batch " + str(j.batch_no) + " of " + str(j.batches_total) + " · Excel backups saved: " + str(len(j.batch_files)))
    if j.skipped:
        st.caption(str(j.skipped) + " product(s) skipped because they finished recently.")
    m = st.columns(4)
    m[0].metric("Products", str(j.product_index) + "/" + str(j.product_total))
    m[1].metric("Pages fetched", j.pages_fetched)
    m[2].metric("New unique reviews", j.new_reviews)
    m[3].metric("Unique for this product", j.unique_total)
    if j.product_total:
        st.progress(min(j.product_index / j.product_total, 1.0))
    if j.is_active() and st.button("⏹ Stop (saved reviews are kept)"):
        j.stop()
    if j.status == "error":
        st.error(j.error)
    if j.log:
        st.code("\n".join(list(j.log)[-25:]), language=None)
    if active and not j.is_active():
        st.rerun()


status_panel()

if job and not active and job.status in ("finished", "error"):
    st.subheader("Results")
    s = job.summary
    if job.status == "finished" and not (s and s.stopped_early):
        st.success("Run finished. Use \"Clear / start new\" at the top to reset the page.")
    if s:
        r = st.columns(5)
        r[0].metric("Products done", s.products_ok)
        r[1].metric("Failed", s.products_failed)
        r[2].metric("Skipped (done recently)", s.products_skipped)
        r[3].metric("New unique reviews", s.new_reviews)
        r[4].metric("Pages", s.pages)
        if s.stopped_early:
            st.warning(s.stopped_early)
        for line in s.details[:50]:
            st.write("•", line)
        if len(s.details) > 50:
            st.caption("… and " + str(len(s.details) - 50) + " more. They are in the Run log sheet of the Excel files.")
    if job.retry:
        st.warning(str(len(job.retry)) + " link(s) failed or were not finished. Paste these into the box above to continue "
                   "(reviews already stored are not duplicated):")
        st.code("\n".join(job.retry[:200]) + ("\n…" if len(job.retry) > 200 else ""), language=None)
        st.download_button("⬇ Download these links (.txt)", "\n".join(job.retry), file_name="Flipkart links to retry.txt",
                           key="dl_retry")
    existing = [Path(p) for p in job.batch_files if Path(p).exists()]
    if existing:
        st.markdown("**Automatic Excel backups** (" + str(len(existing)) + ") · folder: `" + str(job.run_dir) + "`")
        pick = st.selectbox("Backup file", [p.name for p in existing], index=len(existing) - 1, key="pick_batch")
        chosen = next(p for p in existing if p.name == pick)
        st.download_button("⬇ " + chosen.name, chosen.read_bytes(), file_name=chosen.name, mime=XLSX, key="dl_batch")
    if job.excel_path and Path(job.excel_path).exists():
        big = Path(job.excel_path).stat().st_size
        st.download_button("⬇ Download Excel for this run · " + Path(job.excel_path).name, Path(job.excel_path).read_bytes(),
                           file_name=Path(job.excel_path).name, mime=XLSX, type="primary", key="dl_run")
        if big <= PREVIEW_MAX_BYTES:
            try:
                sheets = pd.read_excel(job.excel_path, sheet_name=None)
                t1, t2, t3 = st.tabs(["Products", "Reviews (first 200)", "Run log"])
                show_table(sheets["Products"], t1)
                show_table(sheets["Reviews"].head(200), t2)
                show_table(sheets["Run log"].head(100), t3)
            except Exception as e:
                st.caption("Preview not available: " + str(e))
        else:
            st.caption("Preview skipped: the file is large (" + str(round(big / 1e6, 1)) + " MB). Open it in Excel.")

with st.expander("Export everything stored so far"):
    if Path(cfg.db_path).exists():
        if st.button("Prepare Excel of all stored Flipkart reviews", disabled=active):
            p = export_excel(cfg.db_path, cfg.output_dir, None, cfg.months)
            st.session_state["fk_full_export"] = (p.name, p.read_bytes())
        if "fk_full_export" in st.session_state:
            name, data = st.session_state["fk_full_export"]
            st.download_button("⬇ Download " + name, data, file_name=name, mime=XLSX)
    else:
        st.caption("Nothing stored yet.")
