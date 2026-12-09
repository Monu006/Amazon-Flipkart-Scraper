"""Excel export for Flipkart: Reviews (unique), Products, Run log.

Changes in this version:
  * the Reviews sheet has three product-level columns next to each review's own Rating:
    "Product lifetime rating", "Total ratings (product)" and "Total reviews (product)";
  * the Products sheet has "Product lifetime rating";
  * (kept from the earlier version) the products of a run are loaded into a temporary table, so an export of
    1,000+ products does not hit SQLite's limit on placeholders; the Products sheet is built with one group-by;
    the Run log sheet lists only the products in the file.
A database made by an earlier version has no rating column: the cells are then simply blank.
"""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .core import SORT_LABELS


def _clean(v):
    return ILLEGAL_CHARACTERS_RE.sub("", v)[:32000] if isinstance(v, str) else v


def cutoff_for(months: int):
    """Reviews on or after this approximate date are kept. None = keep everything."""
    if not months:
        return None
    return (date.today() - timedelta(days=round(months * 30.44))).isoformat()


def build_frames(db_path, pids=None, months=0):
    con = sqlite3.connect(str(db_path))
    product_columns = {r[1] for r in con.execute("PRAGMA table_info(products)")}
    avg_sql = "p.avg_rating" if "avg_rating" in product_columns else "NULL"
    where, params = [], []
    if pids:
        con.execute("CREATE TEMP TABLE IF NOT EXISTS run_pids(pid TEXT PRIMARY KEY)")
        con.execute("DELETE FROM run_pids")
        con.executemany("INSERT OR IGNORE INTO run_pids VALUES(?)", [(p,) for p in pids])
        where.append("r.pid IN (SELECT pid FROM run_pids)")
    cut = cutoff_for(months)
    if cut:
        where.append("(r.approx_date IS NULL OR r.approx_date >= ?)")
        params.append(cut)
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""

    reviews = pd.read_sql_query(
        """SELECT 'Flipkart' AS "Platform", r.pid AS "Product code (PID)", p.name AS "Product name",
                  r.rating AS "Rating", """ + avg_sql + """ AS "Product lifetime rating",
                  p.total_ratings AS "Total ratings (product)", p.total_reviews AS "Total reviews (product)",
                  r.title AS "Review title", r.body AS "Review text",
                  CASE r.truncated WHEN 1 THEN 'Y' ELSE 'N' END AS "Text truncated",
                  r.variant AS "Variant", r.name AS "Reviewer", r.city AS "City",
                  CASE r.verified WHEN 1 THEN 'Y' ELSE 'N' END AS "Verified purchase",
                  r.helpful AS "Helpful votes", r.second_count AS "Second vote count (unconfirmed)",
                  r.date_text AS "Date as shown", r.age_days AS "Approx. age (days)",
                  r.approx_date AS "Approx. date",
                  r.sorts AS "Found in sorts",
                  (SELECT COUNT(*) FROM hits h WHERE h.pid=r.pid AND h.fp=r.fp) AS "Times seen",
                  r.first_sort || ' p' || r.first_page AS "First found (sort, page)",
                  r.first_seen AS "First scraped", r.last_seen AS "Last seen"
           FROM reviews r LEFT JOIN products p ON p.pid = r.pid """ + where_sql + """
           ORDER BY r.pid, COALESCE(r.approx_date, '0000') DESC""",
        con, params=params)
    reviews["Approx. date"] = pd.to_datetime(reviews["Approx. date"], errors="coerce").dt.date

    prods = pd.read_sql_query(
        "SELECT * FROM products" + (" WHERE pid IN (SELECT pid FROM run_pids)" if pids else "") + " ORDER BY pid", con)
    has_avg = "avg_rating" in prods.columns
    by_pid = {pid: sub for pid, sub in reviews.groupby("Product code (PID)")}
    empty = reviews.iloc[0:0]
    rows = []
    for _, p in prods.iterrows():
        sub = by_pid.get(p["pid"], empty)
        sorts_col = sub["Found in sorts"].fillna("")
        row = {"Platform": "Flipkart", "Product code (PID)": p["pid"], "Product name": p["name"],
               "Input URL": p["input_url"], "Total ratings": p["total_ratings"],
               "Product lifetime rating": p["avg_rating"] if has_avg else None,
               "Reviews claimed by Flipkart": p["total_reviews"],
               "Unique reviews in this export": len(sub)}
        for label in SORT_LABELS:
            row["Found by " + label] = int(sorts_col.str.contains(label, regex=False).sum())
        row["Months filter"] = ("last " + str(months) + " months (approx.)") if months else "all"
        row["Last scraped"] = p["last_scraped"]
        rows.append(row)
    products = pd.DataFrame(rows, columns=["Platform", "Product code (PID)", "Product name", "Input URL", "Total ratings",
                                           "Product lifetime rating", "Reviews claimed by Flipkart",
                                           "Unique reviews in this export"]
                            + ["Found by " + s for s in SORT_LABELS] + ["Months filter", "Last scraped"])
    runlog = pd.read_sql_query(
        """SELECT ts AS "Timestamp", input AS "Input", pid AS "Product code (PID)", status AS "Status",
                  new_reviews AS "New unique reviews", sightings AS "Reviews seen (incl. duplicates)",
                  pages AS "Pages fetched", message AS "Message" FROM runlog """
        + ("WHERE pid IN (SELECT pid FROM run_pids) " if pids else "") + "ORDER BY id DESC", con)
    con.close()
    return {"Reviews": reviews, "Products": products, "Run log": runlog}


def _style(ws, df):
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="2874F0")
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for idx, col in enumerate(df.columns, start=1):
        sample = [str(v) for v in df.iloc[:, idx - 1].head(200).tolist()]
        width = min(max([len(str(col))] + [len(s) for s in sample]) + 2, 60)
        ws.column_dimensions[get_column_letter(idx)].width = max(width, 10)
        if col in ("Review text", "Review title", "Message", "Product name"):
            for row in ws.iter_rows(min_row=2, min_col=idx, max_col=idx):
                row[0].alignment = Alignment(wrap_text=True, vertical="top")
        if col == "Approx. date":
            for row in ws.iter_rows(min_row=2, min_col=idx, max_col=idx):
                row[0].number_format = "dd-mmm-yyyy"


def export_excel(db_path, output_dir, pids=None, months=0, path=None) -> Path:
    frames = build_frames(db_path, pids, months)
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    if path is None:
        tag = ("_last" + str(months) + "m") if months else ""
        path = out / ("flipkart_reviews" + tag + "_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".xlsx")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        for name, df in frames.items():
            df = df.apply(lambda col: col.map(_clean) if col.dtype == object else col)
            df.to_excel(writer, sheet_name=name, index=False)
            _style(writer.sheets[name], df)
    return path
