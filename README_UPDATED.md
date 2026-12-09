# Flipkart review extractor — tested replacement files

## Replace these files

Copy the files from `flipkart_reviews/` into the existing project's `flipkart_reviews` folder:

- `browser.py`
- `core.py`
- `scraper.py`
- `links.py` (included unchanged from the preceding review-card-fix package for a compatible set)

Back up the existing folder first. Do **not** delete or replace `storage.py`, the SQLite database, the output folder, or the app/job files.

## What changed

- Extracts React-Native-Web review cards even when the rating is graphical and the legacy reader returns card text without a numeric rating.
- Recognizes both relative dates and month/year dates such as `Sep, 2024`.
- Validates every candidate's 1–5 rating, date, reviewer name, and review title/text before storage.
- Applies the selected month window to stored reviews for every sort. Older parsed reviews are classified as out of range rather than as parse failures.
- Treats a still-loading page with a positive written-review count as a retryable page problem, not as “no reviews in the timeframe.”
- Re-reads an empty/partial page twice. An empty later page before the claimed list is exhausted is a failure/retry item, not “end of list.”
- Detects repeated pagination and fails safely instead of marking the product complete.
- Saves the actual failing page number in diagnostics (`..._page2.html`, etc.).

## Preserved behavior

- Four sort orders
- Cross-sort fingerprint deduplication
- Existing `storage.py` / SQLite persistence
- Fast settled reads and pacing defaults
- Page/hour/day budgets
- Retry list behavior
- Batch and partial Excel backup callbacks
- PID-only fallback validation

## Validation

See `TEST_REPORT.md`. The regression suite extracted all 103 visible cards from the 12 supplied files, classified 28 as within the selected two-month window and 75 as older, and kept the one loading-only sample separate from out-of-range results.

## First live check

1. Replace the files and start Chrome with `start_chrome.bat`.
2. Run the two-month test on the same 12 product links.
3. Confirm recent products save eligible reviews and old products finish with an out-of-timeframe note.
4. If a later page fails to render, the product should now appear in the retry list with a diagnostic file for the actual page number; it should not be reported as “end of list.”
