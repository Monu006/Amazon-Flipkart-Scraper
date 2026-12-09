import contextlib, io, os, sys, tempfile, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from openpyxl import Workbook
import check_columns as C

def book(path, reviews, products, extra=None):
    wb = Workbook(); ws = wb.active; ws.title = "Reviews"
    for r in reviews: ws.append(r)
    pw = wb.create_sheet("Products")
    for r in products: pw.append(r)
    for name in (extra or []): wb.create_sheet(name)
    wb.save(path)

AMAZON_REV = [["Platform", "Product code (ASIN)", "Rating", "Review title"], ["Amazon", "A1", 5, "t"], ["Amazon", "A1", 4, "t"], ["Amazon", "A2", 3, "t"]]
AMAZON_PROD = [["Platform", "Product code (ASIN)", "Average rating", "Total ratings", "Total reviews (with text)"], ["Amazon", "A1", 4.4, 3156, None], ["Amazon", "A2", 3.6, 162, None]]
NEW_AMAZON_REV = [["Platform", "Product code (ASIN)", "Rating", "Product lifetime rating", "Total ratings (product)", "Total reviews (product)"],
                  ["Amazon", "A1", 5, 4.4, 3156, 900], ["Amazon", "A1", 4, 4.4, 3156, 900], ["Amazon", "A2", 3, None, 162, ""]]
FK_REV = [["Platform", "Product code (PID)", "Rating", "Product lifetime rating", "Total ratings (product)", "Total reviews (product)"], ["Flipkart", "P1", 4, 4.23, 1355, 119]]
FK_PROD = [["Platform", "Product code (PID)", "Total ratings", "Product lifetime rating", "Reviews claimed by Flipkart"], ["Flipkart", "P1", 1355, 4.23, 119]]

class T(unittest.TestCase):
    def info(self, rev, prod, **kw):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "x.xlsx"; book(f, rev, prod, **kw)
            return C.inspect_workbook(f)
    def col(self, info, sheet, label):
        return next(c for c in info["sheets"][sheet]["columns"] if c["label"] == label)

    def test_an_amazon_export_as_it_is_today(self):
        i = self.info(AMAZON_REV, AMAZON_PROD)                        # shaped like the pen file you opened
        self.assertEqual(i["platform"], "Amazon")
        self.assertEqual(i["sheets"]["Reviews"]["rows"], 3)
        for l in ("Product lifetime rating", "Total ratings (product)", "Total reviews (product)"):
            self.assertIsNone(self.col(i, "Reviews", l)["found_as"])
        a = self.col(i, "Products", "Product lifetime rating"); self.assertEqual((a["found_as"], a["filled"]), ("Average rating", 2))
        self.assertEqual(self.col(i, "Products", "Total ratings")["filled"], 2)
        r = self.col(i, "Products", "Total reviews"); self.assertEqual((r["found_as"], r["filled"]), ("Total reviews (with text)", 0))
        text = "\n".join(C.format_report(i))
        self.assertIn("Amazon export", text); self.assertIn("MISSING", text)
        self.assertIn("(column name: Average rating)", text)
        self.assertIn("tick 'Repeat total ratings/reviews on every review row'", text)
        self.assertIn("amazon_reviews\\exporter.py", text)
        self.assertIn("'Total reviews (with text)' exists but every row is blank", text)

    def test_an_amazon_export_after_the_update_with_totals_ticked(self):
        i = self.info(NEW_AMAZON_REV, AMAZON_PROD)
        self.assertEqual(self.col(i, "Reviews", "Product lifetime rating")["filled"], 2)          # one review row has no rating
        self.assertEqual(self.col(i, "Reviews", "Total ratings (product)")["filled"], 3)
        self.assertEqual(self.col(i, "Reviews", "Total reviews (product)")["filled"], 2)          # an empty string counts as blank
        text = "\n".join(C.format_report(i))
        self.assertNotIn("MISSING", text); self.assertNotIn("tick 'Repeat", text)
        self.assertIn("present, 2 of 3 rows filled", text)

    def test_a_flipkart_export(self):
        i = self.info(FK_REV, FK_PROD)
        self.assertEqual(i["platform"], "Flipkart")
        text = "\n".join(C.format_report(i))
        self.assertNotIn("MISSING", text); self.assertNotIn("->", text)
        self.assertEqual(self.col(i, "Products", "Total reviews")["found_as"], "Reviews claimed by Flipkart")
        old = self.info([["Platform", "Product code (PID)", "Rating"], ["Flipkart", "P1", 4]], FK_PROD)
        self.assertIn("flipkart_reviews\\exporter.py", "\n".join(C.format_report(old)))

    def test_some_products_blank(self):
        i = self.info(FK_REV, [FK_PROD[0], ["Flipkart", "P1", 10, 4.0, 5], ["Flipkart", "P2", 20, None, 6]])
        self.assertIn("'Product lifetime rating' is blank for 1 of 2 products", "\n".join(C.format_report(i)))

    def test_a_file_that_is_not_an_export(self):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "l.xlsx"; wb = Workbook(); wb.active.title = "Review links"; wb.save(f)
            text = "\n".join(C.format_report(C.inspect_workbook(f)))
            self.assertIn("does not look like a review export", text); self.assertIn("Review links", text)

    def test_the_command_line(self):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "x.xlsx"; book(f, NEW_AMAZON_REV, AMAZON_PROD)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(C.main([str(f), str(Path(t) / "nope.xlsx")]), 2)
            out = buf.getvalue()
            self.assertIn("Reviews sheet: 3 rows", out); self.assertIn("File not found:", out)
            bad = Path(t) / "bad.xlsx"; bad.write_bytes(b"not excel")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(C.main([str(bad)]), 1)
            self.assertIn("could not be read", buf.getvalue())

    def test_no_arguments_use_the_newest_file_in_each_output_folder(self):
        with tempfile.TemporaryDirectory() as t:
            old = os.getcwd(); os.chdir(t)
            try:
                for folder, name, rows in (("output/Amazon run 1", "a.xlsx", AMAZON_REV), ("output_flipkart", "f.xlsx", FK_REV)):
                    Path(folder).mkdir(parents=True); book(Path(folder) / name, rows, AMAZON_PROD if "Amazon" in folder else FK_PROD)
                book(Path("output/Amazon run 1") / "~lock.xlsx", AMAZON_REV, AMAZON_PROD)
                os.utime("output/Amazon run 1/~lock.xlsx", (4e9, 4e9))               # a newer Excel lock file must be ignored
                self.assertEqual(sorted(f.name for f in C.newest_files()), ["a.xlsx", "f.xlsx"])
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    self.assertEqual(C.main([]), 0)
                self.assertIn("Amazon export", buf.getvalue()); self.assertIn("Flipkart export", buf.getvalue())
            finally:
                os.chdir(old)
            os.makedirs("empty_dir_test", exist_ok=True)
            os.chdir(t); os.rename("output", "o2"); os.rename("output_flipkart", "f2")
            try:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    self.assertEqual(C.main([]), 2)
                self.assertIn("No Excel files found", buf.getvalue())
            finally:
                os.chdir(old)

unittest.main(verbosity=1)
