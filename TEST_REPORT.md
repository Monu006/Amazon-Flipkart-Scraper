# Flipkart extractor regression report

Tested against the 12 supplied `MOST_RECENT_page1.html` diagnostics. The selected two-month window uses the scraper's existing approximation: `round(2 × 30.44) = 61 days`. Relative dates are interpreted from the capture/run date; `2 months ago` qualifies and `3 months ago` does not.

| PID | Visible cards | Extracted and validated | In two months | Out of range | Page state |
|---|---:|---:|---:|---:|---|
| CBKHMVVXTYRZJCE4 | 10 | 10 | 10 | 0 | Reviews visible |
| TPSGAW9PPZJRZZFW | 10 | 10 | 5 | 5 | Reviews visible |
| TPSGEUHSM4SHN63M | 10 | 10 | 1 | 9 | Reviews visible |
| TPSGEWK9PZDVG5FF | 10 | 10 | 0 | 10 | Reviews visible; all old |
| TPSGH6B4GNUFG5WJ | 7 | 7 | 0 | 7 | Reviews visible; all old |
| TPSGJNW53GBEPBGN | 9 | 9 | 0 | 9 | Reviews visible; all old |
| TPSGJT936XF9MPFZ | 10 | 10 | 8 | 2 | Reviews visible |
| TPSGPW5925ZWD7UG | 10 | 10 | 0 | 10 | Reviews visible; all old |
| TPSGPW5P65THG6BG | 10 | 10 | 0 | 10 | Reviews visible; all old |
| TPSGPW7FDME7AJG3 | 7 | 7 | 1 | 6 | Reviews visible |
| TPSGPW83EHDQVT8V | 0 | 0 | 0 | 0 | Loading placeholder only; parsing/render failure, not out of range |
| TPSGR4U3YDZXFCKM | 10 | 10 | 3 | 7 | Reviews visible |
| **Total** | **103** | **103** | **28** | **75** | **11 review pages + 1 loading-only page** |

## Field validation

Every one of the 103 extracted cards passed these checks:

- rating is numeric and from 1 through 5;
- date text is recognized and converted to an approximate age;
- reviewer name is present;
- review title or review body is present;
- fingerprint is generated for deduplication.

Representative exact checks also passed:

| PID | Rating | Title | Review text | Reviewer | Date |
|---|---:|---|---|---|---|
| CBKHMVVXTYRZJCE4 | 5 | Liked | Liked this by Perfora | Sagar Garg | Today |
| TPSGEUHSM4SHN63M | 2 | Bad quality | Not good | Avijit Das | 20 days ago |
| TPSGR4U3YDZXFCKM | 1 | Not recommended at all | Not upto the level of hype waste of money | Vijay Kumar | 8 days ago |

The live extractor first tries explicit rating attributes, rendered star styles, and React rating properties. Standard Flipkart review-title mapping is the final fallback needed by saved static HTML, where graphical-star state is not always retained.

## Control-flow tests

Seven automated tests passed:

1. all 12 diagnostics and exact two-month classification;
2. representative rating/date/name/text fields;
3. page 2 empty after retries raises an incomplete-page failure rather than “end of list”;
4. parsed old reviews are excluded without being called parse failures;
5. all four sort orders still run and cross-sort dedup keeps one unique review;
6. batch backup callback remains active;
7. existing four-sort, fast-read, pacing, and batch-size defaults remain unchanged.

Python compilation passed for all replacement modules. `links.py` is unchanged from the preceding package. `storage.py`, job/app files, database schema, and SQLite data were not replaced.
