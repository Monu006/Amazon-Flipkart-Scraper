"""Add the rating fallback to amazon_reviews\\parser.py with two small edits. Makes a backup first, changes nothing else.

From the project folder:

    python apply_rating_patch.py              # makes amazon_reviews\\parser.py.bak, then edits parser.py
    python apply_rating_patch.py --check      # only says whether the edit is already there

The two edits:
  1. after the line  from bs4 import BeautifulSoup   add   from .rating_fallback import fill_product_rating
  2. just above the line  for node in soup.select('[data-hook="review"]'):   add   fill_product_rating(soup, page.product)

If either line is not found exactly, it changes nothing and prints what to do by hand.
"""
import argparse
import shutil
import sys
from pathlib import Path

IMPORT_ANCHOR = "from bs4 import BeautifulSoup"
IMPORT_LINE = "from .rating_fallback import fill_product_rating"
CALL_ANCHOR = "    for node in soup.select('[data-hook=\"review\"]'):"
CALL_LINES = ("    # fill the rating, totals and review count when the older markup did not have them (rating_fallback.py)\n"
              "    fill_product_rating(soup, page.product)\n\n")
CALL_MARK = "fill_product_rating(soup, page.product)"


def patch_text(text):
    """Returns (new_text, message). new_text is None when nothing should be written."""
    has_import = IMPORT_LINE in text
    has_call = CALL_MARK in text
    if has_import and has_call:
        return None, "already patched: parser.py already has both lines. Nothing to do."
    if has_import != has_call:
        return None, ("parser.py has only half of the edit (import: %s, call: %s). Fix it by hand: it needs both lines." %
                      ("yes" if has_import else "no", "yes" if has_call else "no"))
    if text.count(IMPORT_ANCHOR) != 1:
        return None, "could not find the line '%s' exactly once in parser.py (found %d)." % (IMPORT_ANCHOR, text.count(IMPORT_ANCHOR))
    if text.count(CALL_ANCHOR) != 1:
        return None, "could not find the line %s exactly once in parser.py (found %d)." % (CALL_ANCHOR.strip(), text.count(CALL_ANCHOR))
    text = text.replace(IMPORT_ANCHOR, IMPORT_ANCHOR + "\n" + IMPORT_LINE, 1)
    text = text.replace(CALL_ANCHOR, CALL_LINES + CALL_ANCHOR, 1)
    compile(text, "parser.py", "exec")                       # never write a file that does not even compile
    return text, "patched"


MANUAL = ("Do it by hand in amazon_reviews\\parser.py:\n"
          "  1. below the line  from bs4 import BeautifulSoup  add:\n       from .rating_fallback import fill_product_rating\n"
          "  2. in parse_review_page, just above the line  for node in soup.select('[data-hook=\"review\"]'):  add:\n"
          "       fill_product_rating(soup, page.product)\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Add the Amazon rating fallback to parser.py")
    ap.add_argument("--check", action="store_true", help="only report whether the edit is there")
    ap.add_argument("--parser", default="amazon_reviews/parser.py")
    args = ap.parse_args(argv)
    path = Path(args.parser)
    if not path.exists():
        print("File not found: %s (looking in %s). Run this from the project folder." % (path, Path.cwd()))
        return 2
    if not (path.parent / "rating_fallback.py").exists():
        print("amazon_reviews\\rating_fallback.py is missing. Copy it into %s first." % path.parent)
        return 2
    text = path.read_text(encoding="utf-8")
    new, message = patch_text(text)
    if args.check:
        if new is not None:
            print("parser.py: NOT patched yet. Run  python apply_rating_patch.py  to add the two lines.")
            return 1
        print("parser.py: " + message)
        return 0 if message.startswith("already") else 1
    if new is None:
        print(message)
        if not message.startswith("already"):
            print(MANUAL)
            return 1
        return 0
    backup = path.with_name(path.name + ".bak")
    if not backup.exists():
        shutil.copy2(path, backup)
    path.write_text(new, encoding="utf-8")
    print("Patched %s (backup: %s)." % (path, backup))
    return 0


if __name__ == "__main__":
    sys.exit(main())
