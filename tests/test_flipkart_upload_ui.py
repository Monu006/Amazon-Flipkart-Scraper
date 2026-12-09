"""The Flipkart page's upload box for the file made by collect_review_links.py (offline).
    python -m unittest discover -s tests -p "test_flipkart_upload_ui.py" -v
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import streamlit as st
from streamlit.testing.v1 import AppTest

from flipkart_reviews import collector as C
from test_flipkart_collector import COMPLETE, FakeSession, GOOD_TITLE, pids, real, short

import random


class FakeUpload:
    def __init__(self, name, data):
        self.name, self._data = name, data

    def getvalue(self):
        return self._data


def load(upload=None):
    st.cache_resource.clear()
    with mock.patch("streamlit.file_uploader", return_value=upload):
        return AppTest.from_file(str(ROOT / "app_flipkart.py"), default_timeout=30).run()


def with_text(upload, text):
    st.cache_resource.clear()
    with mock.patch("streamlit.file_uploader", return_value=upload):
        at = AppTest.from_file(str(ROOT / "app_flipkart.py"), default_timeout=30).run()
        at.text_area[0].set_value(text).run()
        return at


def counts_line(at):
    return next((m.value for m in at.markdown if "usable of" in m.value), "")


def collector_file(t):
    ids = pids(5)
    session = FakeSession(mode={ids[3]: "no_link", ids[4]: "blank"})
    out = Path(t) / "links.xlsx"
    C.collect([COMPLETE] + [short(p) for p in ids], session, out, sleep=lambda s: None, rng=random.Random(1))
    return out


class UploadBox(unittest.TestCase):
    def test_the_page_renders_with_no_upload(self):
        at = load()
        self.assertFalse(at.exception, [e.value for e in at.exception])
        self.assertTrue(next(b for b in at.button if "Start scraping" in b.label).disabled)
        self.assertIn("/p/p/p?pid=", at.text_area[0].placeholder)

    def test_a_collector_file_supplies_only_the_rows_with_an_address(self):
        with tempfile.TemporaryDirectory() as t:
            out = collector_file(t)                              # 6 rows: 1 complete, 3 found, 1 no reviews link, 1 failed
            at = with_text(FakeUpload("links.xlsx", out.read_bytes()), "")
            self.assertFalse(at.exception, [e.value for e in at.exception])
            self.assertEqual(counts_line(at), "**4** usable of **4** links")
            self.assertTrue(any("4 link(s) read from links.xlsx." in c.value for c in at.caption), [c.value for c in at.caption])
            self.assertFalse([i for i in at.info if "no product-page address" in i.value])      # every address is already complete
            self.assertFalse(next(b for b in at.button if "Start scraping" in b.label).disabled)

    def test_pasted_links_and_the_file_are_combined_without_repeats(self):
        with tempfile.TemporaryDirectory() as t:
            out = collector_file(t)
            extra = '"%s"\n%s\n%s' % ("https://www.flipkart.com/abc-product/product-reviews/itm0123456789ab?pid=ZZZ0000000000001", COMPLETE, "")
            at = with_text(FakeUpload("links.xlsx", out.read_bytes()), extra)
            self.assertEqual(counts_line(at), "**5** usable of **5** links")                    # 4 from the file + 1 new; COMPLETE was in both
            self.assertTrue(any("3 link(s) read from links.xlsx." in c.value for c in at.caption))

    def test_quotes_around_pasted_links_are_removed(self):
        at = with_text(None, '"%s"\n"%s",' % (COMPLETE, real("TWN0000000000001")))
        self.assertEqual(counts_line(at), "**2** usable of **2** links")

    def test_a_plain_list_of_short_links_still_works_and_points_to_the_collector(self):
        content = ("\n".join(short(p) for p in pids(7)) + "\n").encode("utf-8")
        at = with_text(FakeUpload("links.txt", content), "")
        self.assertEqual(counts_line(at), "**7** usable of **7** links")
        note = [i.value for i in at.info if "no product-page address" in i.value]
        self.assertTrue(note and note[0].startswith("7 link(s)") and "collect_review_links.py" in note[0], note)

    def test_a_file_that_cannot_be_read_shows_a_message_and_the_page_still_works(self):
        at = with_text(FakeUpload("broken.xlsx", b"this is not an excel file"), COMPLETE)
        self.assertFalse(at.exception, [e.value for e in at.exception])
        self.assertTrue(any("Could not read broken.xlsx" in e.value for e in at.error), [e.value for e in at.error])
        self.assertEqual(counts_line(at), "**1** usable of **1** links")                         # the pasted link is still counted


if __name__ == "__main__":
    unittest.main(verbosity=1)
