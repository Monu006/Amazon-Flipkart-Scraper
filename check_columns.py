"""Show which rating and total columns an Excel export has, and how many rows have a value. Changes nothing.

From the project folder:

    python check_columns.py                                  # the newest export in output\\ (Amazon) and output_flipkart\\
    python check_columns.py "output\\Amazon run 2026-12-05 141705\\Amazon Batch 1_of_12.xlsx"
    python check_columns.py file1.xlsx file2.xlsx

It looks at the Reviews sheet (per-review rows) and the Products sheet (one row per product) and, for each of these
columns, says whether it exists and how many rows are filled:

    Product lifetime rating   the product's overall rating   (Products sheet: "Average rating" on Amazon)
    Total ratings             how many ratings the product has
    Total reviews             how many written reviews        (Amazon: "Total reviews (with text)", Flipkart: "Reviews claimed by Flipkart")

It needs no other file of the project.
"""
import sys
from pathlib import Path

# (label, accepted column names), per sheet
WANTED = {
    "Reviews": [
        ("Product lifetime rating", ("Product lifetime rating",)),
        ("Total ratings (product)", ("Total ratings (product)",)),
        ("Total reviews (product)", ("Total reviews (product)",)),
    ],
    "Products": [
        ("Product lifetime rating", ("Product lifetime rating", "Average rating")),
        ("Total ratings", ("Total ratings",)),
        ("Total reviews", ("Total reviews (with text)", "Reviews claimed by Flipkart")),
    ],
}


def _filled(value) -> bool:
    return value is not None and str(value).strip() != ""


def platform_of(header) -> str:
    names = {str(h).strip() for h in header if h is not None}
    if "Product code (ASIN)" in names:
        return "Amazon"
    if "Product code (PID)" in names:
        return "Flipkart"
    return "unknown"


def inspect_workbook(path) -> dict:
    """{"path", "platform", "sheets": {sheet: {"rows": n, "columns": [{"label", "found_as", "filled"}]}}, "other_sheets": [...]}."""
    from openpyxl import load_workbook

    wb = load_workbook(str(path), read_only=True, data_only=True)
    out = {"path": str(path), "platform": "unknown", "sheets": {}, "other_sheets": []}
    try:
        for name in wb.sheetnames:
            if name not in WANTED:
                out["other_sheets"].append(name)
                continue
            rows = wb[name].iter_rows(values_only=True)
            header = list(next(rows, None) or ())
            names = [str(h).strip() if h is not None else "" for h in header]
            if name == "Reviews" or out["platform"] == "unknown":
                p = platform_of(header)
                if p != "unknown":
                    out["platform"] = p
            wanted = []
            for label, accepted in WANTED[name]:
                col = next((names.index(a) for a in accepted if a in names), None)
                wanted.append({"label": label, "found_as": names[col] if col is not None else None, "col": col, "filled": 0})
            count = 0
            for r in rows:
                if not any(_filled(v) for v in r):
                    continue
                count += 1
                for w in wanted:
                    if w["col"] is not None and w["col"] < len(r) and _filled(r[w["col"]]):
                        w["filled"] += 1
            out["sheets"][name] = {"rows": count, "columns": [{k: v for k, v in w.items() if k != "col"} for w in wanted]}
    finally:
        wb.close()
    return out


def hints(info) -> list:
    """Plain-language next steps, only for what is actually missing."""
    out = []
    reviews = info["sheets"].get("Reviews")
    products = info["sheets"].get("Products")
    platform = info["platform"]
    if reviews:
        cols = {c["label"]: c for c in reviews["columns"]}
        if cols["Product lifetime rating"]["found_as"] is None:
            where = "amazon_reviews\\exporter.py" if platform == "Amazon" else "flipkart_reviews\\exporter.py"
            out.append("Reviews sheet has no 'Product lifetime rating': install the updated %s and export again." % where)
        missing_totals = [l for l in ("Total ratings (product)", "Total reviews (product)") if cols[l]["found_as"] is None]
        if missing_totals:
            if platform == "Amazon":
                out.append("Reviews sheet has no totals: tick 'Repeat total ratings/reviews on every review row' in the Amazon app's sidebar "
                           "(or set include_totals_in_reviews = true in config.toml), then export again.")
            else:
                out.append("Reviews sheet has no totals: install the updated flipkart_reviews\\exporter.py and export again.")
    if products:
        for c in products["columns"]:
            if c["found_as"] is not None and products["rows"] and c["filled"] == 0:
                out.append("Products sheet: '%s' exists but every row is blank. The page the app read did not show it, "
                           "so there was nothing to save." % c["found_as"])
            elif c["found_as"] is not None and products["rows"] and c["filled"] < products["rows"]:
                out.append("Products sheet: '%s' is blank for %d of %d products (the page showed nothing for those)."
                           % (c["found_as"], products["rows"] - c["filled"], products["rows"]))
    return out


def format_report(info) -> list:
    lines = ["File: %s" % info["path"]]
    if not info["sheets"]:
        lines.append("  This does not look like a review export (no Reviews or Products sheet; sheets: %s)." % (", ".join(info["other_sheets"]) or "none"))
        return lines
    lines.append("  %s export" % info["platform"] if info["platform"] != "unknown" else "  platform not recognised")
    for sheet in ("Reviews", "Products"):
        s = info["sheets"].get(sheet)
        if s is None:
            lines.append("  %s sheet: not in this file" % sheet)
            continue
        lines.append("  %s sheet: %s rows" % (sheet, format(s["rows"], ",")))
        for c in s["columns"]:
            if c["found_as"] is None:
                state = "MISSING"
            else:
                name = "" if c["found_as"] == c["label"] else "  (column name: %s)" % c["found_as"]
                state = "present, %s of %s rows filled%s" % (format(c["filled"], ","), format(s["rows"], ","), name)
            lines.append("    %-26s %s" % (c["label"], state))
    for h in hints(info):
        lines.append("  -> " + h)
    return lines


def newest_files(folders=("output", "output_flipkart")):
    found = []
    for folder in folders:
        p = Path(folder)
        if not p.exists():
            continue
        files = [f for f in p.rglob("*.xlsx") if not f.name.startswith("~")]
        if files:
            found.append(max(files, key=lambda f: f.stat().st_mtime))
    return found


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = list(sys.argv[1:] if argv is None else argv)
    files = [Path(a) for a in args] if args else newest_files()
    if not files:
        print("No Excel files found in output\\ or output_flipkart\\ in %s. Give the file name: python check_columns.py file.xlsx" % Path.cwd())
        return 2
    status = 0
    for f in files:
        print()
        if not f.exists():
            print("File not found: %s (looking in %s)" % (f, Path.cwd()))
            status = 2
            continue
        try:
            for line in format_report(inspect_workbook(f)):
                print(line)
        except Exception as e:                                   # a damaged or open-in-Excel file
            print("File: %s\n  could not be read: %s: %s" % (f, type(e).__name__, str(e)[:100]))
            status = 1
    return status


if __name__ == "__main__":
    sys.exit(main())
