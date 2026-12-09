# Flipkart Review Scraper

Scrapes all four Flipkart sort orders (Most Recent, Most Helpful, Positive First, Negative First),
keeps each review once, and lists in **Found in sorts** every sort that showed it.

## Run
1. Start Chrome with `start_chrome.bat` (no Flipkart login needed).
2. `python -m streamlit run app_flipkart.py --server.port 8502`
3. Paste product links (`/p/itm...?pid=...`), choose settings in the sidebar, click Start.

## What you get (Excel)
- **Reviews**: one row per unique review. Date as shown ("2 months ago"), approx. age and date,
  Found in sorts, Times seen, Text truncated (Y/N), Helpful votes, Second vote count (unconfirmed).
- **Products**: reviews Flipkart claims, unique reviews in the export, count found by each sort.
- **Run log**: per product, new unique reviews, reviews seen including duplicates, pages, why each sort stopped.

## Limits (from your tests)
- Flipkart shows only a few hundred reviews per product across all sorts, far below the number it claims.
- Dates are relative; the months filter and approx. date are estimates.
- Long reviews end in "... more" and cannot be expanded; they are marked Text truncated = Y.
- There is no review ID on Flipkart, so duplicates are matched on rating, title, variant, text, name and city.
