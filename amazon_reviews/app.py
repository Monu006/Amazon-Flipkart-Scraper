"""Streamlit UI for the Amazon.in review scraper."""
from __future__ import annotations

import dataclasses
from datetime import date
from pathlib import Path

import pandas as pd
import streamlit as st

from amazon_reviews.config import Config, load_config
from amazon_reviews.exporter import export_excel
from amazon_reviews.inputs import dedupe_keep_order, inputs_from_upload, split_lines
from amazon_reviews.job import Job
from amazon_reviews.urls import parse_input

BASE = Path(__file__).resolve().parent
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

st.set_page_config(page_title="Amazon.in Review Scraper", page_icon="🛒", layout="wide")


def show_table(df: pd.DataFrame, container=st) -> None:
    """st.dataframe needs pyarrow; fall back to plain text if it is broken on this machine."""
    try:
        container.dataframe(df, hide_index=True, use_container_width=True)
    except Exception:
        container.text(df.to_string(index=False))


class Holder:
    """Survives Streamlit reruns and browser refreshes (single local user)."""
    job: Job | None = None


@st.cache_resource
def holder() -> Holder:
    return Holder()


def clear_all() -> None:
    """Forget the last finished job and empty the link box. Runs before the page reruns."""
    h = holder()
    if h.job is not None and h.job.is_active():
        return                                   # never drop a job that is still running
    h.job = None
    st.session_state["links_text"] = ""
    st.session_state["uploader_n"] = st.session_state.get("uploader_n", 0) + 1
    st.session_state.pop("full_export", None)


def base_config() -> Config:
    cfg = load_config(BASE / "config.toml")
    for name in ("profile_dir", "db_path", "output_dir", "debug_dir"):
        p = Path(getattr(cfg, name))
        if not p.is_absolute():
            setattr(cfg, name, str(BASE / p))
    cfg.headless = False        # a visible window is needed for CAPTCHA / OTP
    return cfg


H = holder()
job: Job | None = H.job
active = bool(job and job.is_active())
date_error = ""


def sidebar_settings(defaults: Config) -> Config:
    global date_error
    s = st.sidebar
    s.header("Settings")
    s.caption("0 means no limit. Changes apply to the next run.")
    sort_by = s.selectbox("Sort reviews by", ["recent", "helpful"],
                          index=0 if defaults.sort_by == "recent" else 1,
                          help="'recent' lets re-runs stop as soon as they reach reviews you already have.")
    reviewer = s.selectbox("Reviews to collect", ["all_reviews", "avp_only_reviews"],
                           index=0 if defaults.reviewer_type == "all_reviews" else 1,
                           format_func=lambda v: "All reviews" if v == "all_reviews" else "Verified purchases only")
    max_reviews = s.number_input("Max reviews per product", 0, 1_000_000, defaults.max_reviews_per_product, step=100)
    max_pages = s.number_input("Max pages per product", 0, 100_000, defaults.max_pages_per_product, step=10)

    s.subheader("Date range")
    use_date = s.checkbox("Only collect reviews within a date range", value=bool(defaults.date_from or defaults.date_to))
    date_from = date_to = ""
    if use_date:
        d_from = s.date_input("From (oldest)", value=date.fromisoformat(defaults.date_from) if defaults.date_from
                              else date.today().replace(day=1), format="DD/MM/YYYY")
        d_to = s.date_input("To (newest)", value=date.fromisoformat(defaults.date_to) if defaults.date_to
                            else date.today(), format="DD/MM/YYYY")
        date_from, date_to = d_from.isoformat(), d_to.isoformat()
        if d_from > d_to:
            date_error = "'From' date is after 'To' date."
            s.error(date_error)
        else:
            s.caption("Reviews are read newest-first, so the app pages past anything newer than the 'To' date "
                      "before it reaches your range. Older ranges therefore need more pages. Sorting is forced to 'recent'.")
    stop_known = s.checkbox("Stop when caught up with stored reviews", value=defaults.stop_when_known,
                            help="Used for full-history runs only; ignored when a date range is set.")

    s.subheader("Pacing and budgets")
    delay = s.slider("Seconds between pages", 1.0, 60.0, (float(defaults.page_delay_min), float(defaults.page_delay_max)))
    hourly = s.number_input("Max pages per hour", 0, 10_000, defaults.max_pages_per_hour, step=10)
    daily = s.number_input("Max pages per day", 0, 100_000, defaults.max_pages_per_day, step=50)
    per_session = s.number_input(
        "Products per batch (0 = all in one batch)", 0, 1_000, defaults.max_products_per_session, step=5,
        help="After each batch the app saves an Excel backup, waits, and continues with the next products automatically.")
    batch_pause = s.number_input(
        "Pause between batches (minutes)", 0, 240, defaults.batch_pause_minutes, step=5,
        help="0 = continue straight away. You can press Stop during the wait.")
    if hourly == 0 or daily == 0:
        s.warning("No hourly/daily budget raises the chance of a block or account flag.")

    s.subheader("Output")
    totals = s.checkbox("Repeat total ratings/reviews on every review row", value=defaults.include_totals_in_reviews)

    return dataclasses.replace(
        defaults, sort_by="recent" if use_date else sort_by, reviewer_type=reviewer,
        max_reviews_per_product=int(max_reviews), max_pages_per_product=int(max_pages),
        date_from=date_from, date_to=date_to, stop_when_known=stop_known,
        page_delay_min=delay[0], page_delay_max=delay[1],
        max_pages_per_hour=int(hourly), max_pages_per_day=int(daily),
        max_products_per_session=int(per_session), batch_pause_minutes=int(batch_pause),
        include_totals_in_reviews=totals,
    )


cfg = sidebar_settings(base_config())

st.title("🛒 Amazon.in Review Scraper")
st.caption("Runs on your machine, in a visible browser, with your own manual login. "
           "It pauses and waits for you on CAPTCHA, OTP or sign-in pages.")

if job is not None:
    c_clear, c_note = st.columns([1, 4])
    c_clear.button("🧹 Clear / start new", on_click=clear_all, disabled=active)
    if active:
        c_note.caption("A run is in progress. Use Stop in the Status section; Clear unlocks as soon as it ends.")
    else:
        c_note.caption("Clears the last run's status and results and empties the link box. "
                       "Your stored reviews, Excel files and settings are not touched.")

attached = bool(cfg.cdp_url)
with st.expander("Step 1 · Sign in to Amazon.in (once)",
                 expanded=not attached and not Path(cfg.profile_dir).exists()):
    if attached:
        st.write("The app uses **your own Chrome** (started with start_chrome.bat). Sign in to amazon.in "
                 "directly in that Chrome. You can skip this step. The button below only opens a tab there, "
                 "reads the name Amazon shows at the top, and closes the tab.")
    else:
        st.write("A browser window opens. Sign in yourself, including any OTP. "
                 "The app never sees or stores your password; only the browser session is kept locally.")
    if st.button("Check sign-in" if attached else "Open browser to sign in", disabled=active):
        new_job = Job(cfg, [], mode="login")
        if attached:
            new_job.confirm_login()              # no manual confirm needed: just read the name and finish
        H.job = new_job.start()
        st.rerun()
    if job and job.mode == "login" and job.status == "finished" and not active:
        greeting = (job.greeting or "").strip()
        if not greeting:
            st.warning("Could not read a signed-in name. Check that you are signed in to amazon.in "
                       + ("in that Chrome." if attached else "before pressing the button."))
        elif "sign in" in greeting.lower():
            st.warning(f"Amazon shows \"{greeting}\", so you are NOT signed in. "
                       + ("Sign in in that Chrome, then check again." if attached else "Sign in and try again."))
        else:
            st.success(("Signed in. " if attached else "Session saved. ") + f"Amazon header shows: {greeting}")

st.subheader("Step 2 · Add product links")
col_a, col_b = st.columns([3, 2])
with col_a:
    pasted = st.text_area("Amazon.in product links or ASINs (one per line)", height=160, key="links_text",
                          placeholder="https://www.amazon.in/dp/B0XXXXXXXX\nB0YYYYYYYY")
with col_b:
    upload = st.file_uploader("…or upload a list (.txt, .csv, .xlsx)", type=["txt", "csv", "xlsx", "xls"],
                              key="upload_" + str(st.session_state.get("uploader_n", 0)))

raw_inputs = split_lines(pasted)
if upload is not None:
    try:
        raw_inputs += inputs_from_upload(upload.name, upload.getvalue())
    except Exception as e:
        st.error(f"Could not read {upload.name}: {e}")
raw_inputs = dedupe_keep_order(raw_inputs)

parsed = [parse_input(r) for r in raw_inputs]
valid = [p for p in parsed if p.kind != "error"]
if parsed:
    st.write(f"**{len(valid)}** usable of **{len(parsed)}** entries"
             + (f" · {len(parsed) - len(valid)} will be skipped" if len(valid) < len(parsed) else ""))
    with st.expander("Preview detected product codes"):
        show_table(pd.DataFrame([
            {"Input": p.raw, "Product code (ASIN)": p.asin or ("(resolved at run time)" if p.kind == "short" else ""),
             "Status": "OK" if p.kind != "error" else p.error} for p in parsed
        ]))

if cfg.date_from or cfg.date_to:
    st.info(f"Date range: **{cfg.date_from or 'earliest'}** to **{cfg.date_to or 'latest'}**")

if valid and cfg.max_products_per_session and len(valid) > cfg.max_products_per_session:
    n_batches = -(-len(valid) // cfg.max_products_per_session)
    st.info(f"{len(valid)} products → **{n_batches} batches** of up to {cfg.max_products_per_session}. "
            "After each batch an Excel backup is saved automatically, then the app waits "
            f"{cfg.batch_pause_minutes} minute(s) and continues with the next products.")

c1, c2 = st.columns([1, 5])
if c1.button("▶ Start scraping", type="primary", disabled=active or not valid or bool(date_error)):
    H.job = Job(cfg, raw_inputs, mode="scrape").start()
    st.rerun()
c2.caption("Tip: test with one product and 'Max pages per product' = 2 before a big run.")


@st.fragment(run_every=2 if active else None)
def status_panel() -> None:
    j = H.job
    if j is None:
        return
    st.subheader("Step 3 · Status")

    if j.mode == "login":
        if j.status == "login_wait":
            st.info("Sign in in the browser window. When you can see your name at the top of Amazon, click below.")
            if st.button("✅ I've signed in. Save session"):
                j.confirm_login()
        elif j.status == "starting":
            st.write("Opening browser…")
    else:
        if j.status == "waiting_human":
            st.warning(f"Amazon asked for **{j.waiting_reason}**. Complete it in the browser window; "
                       "the run continues automatically afterwards.")
        elif j.status == "holding":
            mins, secs = divmod(int(j.hold_remaining), 60)
            st.info(f"Batch {j.batch_no} of {j.batches_total} is finished and its Excel backup is saved. "
                    f"Batch {j.hold_next} starts in **{mins:02d}:{secs:02d}**. Stop works during the wait.")
        elif j.status == "running":
            st.write(f"Working on **{j.current_asin or '…'}** "
                     f"(product {j.product_index} of {j.product_total}), page {j.page}")
        if j.batches_total > 1:
            st.caption(f"Batch {j.batch_no} of {j.batches_total} · Excel backups saved: {len(j.batch_files)}")
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Products", f"{j.product_index}/{j.product_total}")
        m2.metric("Pages fetched", j.pages_fetched)
        m3.metric("New reviews", j.reviews_added)
        m4.metric("This product (stored)", j.current_asin_total)
        if j.total_ratings:
            st.caption(f"Amazon reports {j.total_ratings:,} total ratings for the current product "
                       "(ratings include star-only ratings without text).")
        if j.product_total:
            st.progress(min(j.product_index / j.product_total, 1.0))

    if j.is_active():
        if st.button("⏹ Stop (progress is saved)"):
            j.stop()
    if j.status == "error":
        st.error(j.error)
    if j.log:
        st.code("\n".join(list(j.log)[-25:]), language=None)

    if active and not j.is_active():
        st.rerun()          # job just ended: refresh the whole page (buttons, results)


status_panel()

if job and job.mode == "scrape" and not active and job.status in ("finished", "error"):
    st.subheader("Results")
    if job.status == "finished" and not (job.summary and job.summary.stopped_early):
        st.success("Run finished. Use \"Clear / start new\" at the top to reset the page.")
    summ = job.summary
    if summ:
        r1, r2, r3, r4 = st.columns(4)
        r1.metric("Products done", summ.products_ok)
        r2.metric("Failed", summ.products_failed)
        r3.metric("New reviews", summ.reviews_added)
        r4.metric("Pages", summ.pages)
        if summ.stopped_early:
            st.warning(summ.stopped_early)
        for d in summ.details:
            st.write("•", d)
        if summ.remaining:
            st.warning(f"{len(summ.remaining)} product(s) were not finished. Paste these links into Step 2 to continue "
                       "(reviews already stored are not duplicated):")
            st.code("\n".join(summ.remaining), language=None)
    if job.batch_files:
        st.markdown("**Automatic Excel backups**" + (f" · folder: `{job.run_dir}`" if job.run_dir else ""))
        for k, bf in enumerate(job.batch_files):
            if Path(bf).exists():
                st.download_button("⬇ " + Path(bf).name, Path(bf).read_bytes(), file_name=Path(bf).name,
                                   mime=XLSX_MIME, key=f"dl_batch_{k}")
    if job.excel_path and Path(job.excel_path).exists():
        st.download_button("⬇ Download Excel for this run · " + Path(job.excel_path).name, Path(job.excel_path).read_bytes(),
                           file_name=Path(job.excel_path).name, mime=XLSX_MIME, type="primary")
        try:
            sheets = pd.read_excel(job.excel_path, sheet_name=None)
            tab_p, tab_r, tab_l = st.tabs(["Products", "Reviews (first 200 rows)", "Run log"])
            show_table(sheets["Products"], tab_p)
            show_table(sheets["Reviews"].head(200), tab_r)
            show_table(sheets["Run log"].head(100), tab_l)
        except Exception as e:
            st.caption(f"Preview not available: {e}")

with st.expander("Export everything collected so far"):
    if Path(cfg.db_path).exists():
        if st.button("Prepare Excel of all stored reviews", disabled=active):
            p = export_excel(cfg)
            st.session_state["full_export"] = (p.name, p.read_bytes())
        if "full_export" in st.session_state:
            name, data = st.session_state["full_export"]
            st.download_button(f"⬇ Download {name}", data, file_name=name, mime=XLSX_MIME)
    else:
        st.caption("Nothing stored yet.")
