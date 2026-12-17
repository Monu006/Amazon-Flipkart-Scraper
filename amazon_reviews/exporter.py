"""Write the Excel workbook: Reviews, Products, Run log.  (Your current exporter.py, reproduced so the change can be tested.)"""  
from __future__ import annotations  
import sqlite3  
from datetime import date, datetime  
from pathlib import Path  
import pandas as pd  
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE  
from openpyxl.styles import Alignment, Font, PatternFill  
from openpyxl.utils import get_column_letter  
from .config import Config  
MAX_CELL = 32000  
def _clean(value):  
    if isinstance(value, str):  
        return ILLEGAL_CHARACTERS_RE.sub("", value)[:MAX_CELL]  
    return value  
def _nice(iso: str) -> str:  
    return date.fromisoformat(iso).strftime("%d-%b-%Y")  
def _range_sql(cfg: Config, asins):  
    if not asins:  
        return "", {}  
    parts, params = [], {}  
    if cfg.date_from:  
        parts.append("r.review_date >= :dfrom")  
        params["dfrom"] = cfg.date_from  
    if cfg.date_to:  
        parts.append("r.review_date <= :dto")  
        params["dto"] = cfg.date_to  
    if not parts:  
        return "", {}  
    return "(r.review_date IS NULL OR (" + " AND ".join(parts) + "))", params  
def build_frames(cfg: Config, asins=None) -> dict:  
    con = sqlite3.connect(cfg.db_path)  
    params = {}  
    asin_names = []  
    for i, a in enumerate(asins or []):  
        params["a" + str(i)] = a  
        asin_names.append(":a" + str(i))  
    range_sql, range_params = _range_sql(cfg, asins)  
    params.update(range_params)  
    where = []  
    if asin_names:  
        where.append("r.asin IN (" + ",".join(asin_names) + ")")  
    if range_sql:  
        where.append(range_sql)  
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""  
    reviews = pd.read_sql_query(  
        f"""SELECT 'Amazon' AS "Platform", r.marketplace AS "Marketplace", r.asin AS "Product code (ASIN)",  
                   r.review_id AS "Review ID", r.review_date AS "Review date", r.username AS "Username",  
                   r.rating AS "Rating", p.avg_rating AS "Product lifetime rating",  
                   r.title AS "Review title", r.body AS "Review text",  
                   r.review_url AS "Review URL", CASE r.verified WHEN 1 THEN 'Y' ELSE 'N' END AS "Verified purchase",  
                   r.helpful_votes AS "Helpful votes", r.variant AS "Variant",  
                   r.country_flag AS "Reviewed in (India/Other)", r.review_country AS "Review country",  
                   r.scraped_at AS "Scrape timestamp",  
                   p.total_ratings AS "Total ratings (product)", p.total_reviews AS "Total reviews (product)"  
            FROM reviews r LEFT JOIN products p ON p.asin = r.asin  
            {where_sql}  
            ORDER BY r.asin, r.review_date DESC, r.review_id""",  
        con, params=params)  
    reviews["Review date"] = pd.to_datetime(reviews["Review date"], errors="coerce").dt.date  
    if not cfg.include_totals_in_reviews:  
        reviews = reviews.drop(columns=["Total ratings (product)", "Total reviews (product)"])  
    where_p = ("WHERE p.asin IN (" + ",".join(asin_names) + ")") if asin_names else ""  
    and_range = (" AND " + range_sql) if range_sql else ""  
    if range_sql:  
        label_from = _nice(cfg.date_from) if cfg.date_from else "earliest"  
        label_to = _nice(cfg.date_to) if cfg.date_to else "latest"  
        range_label = label_from + " to " + label_to  
    else:  
        range_label = "All stored reviews"  
    params["scope_key"] = f"{cfg.marketplace_domain}|{cfg.date_from}|{cfg.date_to}"
    products = pd.read_sql_query(  
        f"""SELECT 'Amazon' AS "Platform", 'Amazon.in' AS "Marketplace", p.asin AS "Product code (ASIN)",  
                   p.input_url AS "Input URL", p.name AS "Product name", p.avg_rating AS "Average rating",  
                   p.total_ratings AS "Total ratings", p.total_reviews AS "Total reviews (with text)",  
                   :range_label AS "Date range in this export",  
                   (SELECT COUNT(*) FROM reviews r WHERE r.asin = p.asin{and_range}) AS "Reviews collected",  
                   (SELECT COUNT(*) FROM reviews r WHERE r.asin = p.asin AND r.country_flag='India'{and_range}) AS "Collected: India",  
                   (SELECT COUNT(*) FROM reviews r WHERE r.asin = p.asin AND r.country_flag='Other'{and_range}) AS "Collected: other countries",  
                   (SELECT COUNT(*) FROM slice_progress sp WHERE sp.asin=p.asin AND sp.scope_key=:scope_key AND sp.complete=1) AS "Slices completed",  
                   (SELECT COUNT(*) FROM slice_progress sp WHERE sp.asin=p.asin AND sp.scope_key=:scope_key AND sp.complete=0) AS "Slices partial (resumable)",  
                   CASE WHEN EXISTS (SELECT 1 FROM slice_progress sp WHERE sp.asin=p.asin AND sp.scope_key=:scope_key)  
                        THEN 'See per-slice progress' ELSE 'Legacy progress only' END AS "Collection status",  
                   (SELECT COUNT(*) FROM slice_progress sp WHERE sp.asin=p.asin AND sp.scope_key=:scope_key
                    AND sp.complete=1 AND sp.finish_reason LIKE 'Reached date_from%') AS "Slices range boundary reached",
                   p.last_scraped_at AS "Last scraped"  
            FROM products p  
            {where_p} ORDER BY p.asin""",  
        con, params=dict(params, range_label=range_label))  
    runlog = pd.read_sql_query(  
        """SELECT ts AS "Timestamp", input AS "Input", asin AS "Product code (ASIN)", status AS "Status",  
                  reviews_added AS "Reviews added", pages AS "Pages fetched", message AS "Message"  
           FROM runlog ORDER BY id DESC""", con)  
    where_s = ("WHERE s.asin IN (" + ",".join(asin_names) + ")") if asin_names else ""  
    slices = pd.read_sql_query(  
        f"""SELECT s.asin AS "Product code (ASIN)", s.slice_key AS "Filter slice",  
                   s.scope_key AS "Collection scope", s.last_page AS "Last page fetched",
                   CASE WHEN s.finish_reason LIKE 'Reached date_from%' AND s.complete=1
                            THEN 'Range boundary reached (coverage unverified)'
                        WHEN s.complete=1 THEN 'Complete (listing traversed)'
                        ELSE 'Partial (resumable)' END AS "Status",
                   s.matching_reviews AS "Listed reviews in slice",
                   s.finish_reason AS "Finish reason",
                   s.updated_at AS "Updated at"  
            FROM slice_progress s {where_s} ORDER BY s.asin, s.slice_key""",  
        con, params=params)  
    # Only comparable base-star list counts contribute; never sum media/helpful
    # passes, which overlap. These counts are indicative, not a guarantee that
    # Amazon exposed a complete lifetime listing.
    base = slices[(slices["Filter slice"].astype(str).str.contains("|base|", regex=False)) &
                  (slices["Collection scope"] == params["scope_key"])].copy()
    base["Star"] = base["Filter slice"].str.split("|").str[0]
    base = base[base["Star"].isin(("one_star", "two_star", "three_star", "four_star", "five_star"))]
    if not base.empty:
        base = base.sort_values("Updated at").drop_duplicates(["Product code (ASIN)", "Star"], keep="last")
        totals = base.groupby("Product code (ASIN)").agg(
            star_count=("Star", "nunique"),
            seen=("Listed reviews in slice", lambda values: values.notna().sum()),
            total=("Listed reviews in slice", "sum"))
        estimates = totals[(totals.star_count == 5) & (totals.seen == 5)]["total"]
    else:
        estimates = pd.Series(dtype=float)
    products["Total reviews count source"] = products["Total reviews (with text)"].map(
        lambda value: "Amazon unfiltered listing" if pd.notna(value) else "Unavailable on filtered lists")
    for idx, row in products.iterrows():
        asin = row["Product code (ASIN)"]
        if pd.isna(row["Total reviews (with text)"]) and asin in estimates.index:
            products.at[idx, "Total reviews (with text)"] = int(estimates[asin])
            products.at[idx, "Total reviews count source"] = "Sum of five star-list counts (estimate)"
    products["Total reviews (with text)"] = products["Total reviews (with text)"].astype("Int64")
    con.close()
    return {"Reviews": reviews, "Products": products, "Slices": slices, "Run log": runlog}  
def _style(ws, df: pd.DataFrame) -> None:  
    header_fill = PatternFill("solid", fgColor="1F4E78")  
    for cell in ws[1]:  
        cell.font = Font(bold=True, color="FFFFFF")  
        cell.fill = header_fill  
        cell.alignment = Alignment(vertical="center", wrap_text=True)  
    ws.freeze_panes = "A2"  
    if ws.max_row >= 1 and ws.max_column >= 1:  
        ws.auto_filter.ref = ws.dimensions  
    for idx, col in enumerate(df.columns, start=1):  
        sample = [str(v) for v in df.iloc[:, idx - 1].head(200).tolist()]  
        width = min(max([len(str(col))] + [len(s) for s in sample]) + 2, 60)  
        ws.column_dimensions[get_column_letter(idx)].width = max(width, 10)  
        if col in ("Review text", "Review title", "Message", "Product name"):  
            for row in ws.iter_rows(min_row=2, min_col=idx, max_col=idx):  
                row[0].alignment = Alignment(wrap_text=True, vertical="top")  
        if col == "Review date":  
            for row in ws.iter_rows(min_row=2, min_col=idx, max_col=idx):  
                row[0].number_format = "dd-mmm-yyyy"  
def export_excel(cfg: Config, asins=None, path=None) -> Path:  
    frames = build_frames(cfg, asins)  
    out_dir = Path(cfg.output_dir)  
    out_dir.mkdir(parents=True, exist_ok=True)  
    if path is None:  
        suffix = ""  
        if asins and (cfg.date_from or cfg.date_to):  
            suffix = "_" + (cfg.date_from or "start") + "_to_" + (cfg.date_to or "now")  
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")  
        path = out_dir / ("amazon_in_reviews" + suffix + "_" + stamp + ".xlsx")  
    path = Path(path)  
    with pd.ExcelWriter(path, engine="openpyxl") as writer:  
        for name, df in frames.items():  
            df = df.apply(lambda col: col.map(_clean) if col.dtype == object else col)  
            df.to_excel(writer, sheet_name=name, index=False)  
            _style(writer.sheets[name], df)  
    return path