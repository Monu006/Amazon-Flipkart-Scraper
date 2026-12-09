# Amazon.in & Flipkart Review Scraper

A local Streamlit-based review collection toolkit for **Amazon.in** and **Flipkart**.

The project runs on your own Windows machine using a visible Chrome browser. It supports multi-product collection, persistent SQLite storage, deduplication, Excel exports, pacing controls, and platform-specific review collection logic.

The repository contains two separate Streamlit applications:

- **Amazon.in Review Scraper**
- **Flipkart Review Scraper**

---

# Project Structure

```text
Amazon-Flipkart-Review-Scraper/
│
├── app.py
├── app_flipkart.py
├── main.py
├── config.toml
├── requirements.txt
├── start_chrome.bat
│
├── amazon_reviews/
│   └── Amazon-specific scraper modules
│
├── flipkart_reviews/
│   └── Flipkart-specific scraper modules
│
├── tests/
│
├── output/
│   └── Amazon database and Excel exports
│
├── output_flipkart/
│   └── Flipkart database and Excel exports
│
├── debug/
│   └── Amazon diagnostic HTML
│
└── debug_flipkart/
    └── Flipkart diagnostic HTML
```

The `output`, `output_flipkart`, `debug`, browser-profile and virtual-environment folders should remain excluded from Git.

---

# 1. Setup

Python **3.11+** is required.

Create a virtual environment:

```powershell
py -m venv .venv
```

Activate it:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned
.\.venv\Scripts\Activate.ps1
```

Install dependencies:

```powershell
python -m pip install -r requirements.txt
```

The scrapers connect to your installed Chrome browser through Chrome DevTools Protocol.

The project therefore normally does **not** require Playwright's bundled Chromium.

---

# 2. Start the Dedicated Chrome Session

Before running either scraper, start Chrome using:

```text
start_chrome.bat
```

The batch file launches Chrome with a dedicated profile and:

```text
--remote-debugging-port=9222
```

The Streamlit applications connect to:

```text
http://127.0.0.1:9222
```

This dedicated Chrome profile should be used only for the scraping applications.

Do not close the Chrome window while a scraper is running.

---

# 3. Amazon.in Review Scraper

Run:

```powershell
python -m streamlit run app.py
```

The Amazon Streamlit interface normally opens at:

```text
http://localhost:8501
```

## Amazon Login

Amazon collection uses the dedicated Chrome profile.

Sign in to **Amazon.in** manually inside the Chrome window started with `start_chrome.bat`.

The application then opens its own tab inside that Chrome session.

The scraper never receives or stores your Amazon password.

OTP, CAPTCHA, device verification and other authentication steps must always be completed manually.

---

# 4. Amazon Input

The Amazon application accepts:

- Amazon.in product URLs
- Amazon review URLs
- Bare 10-character ASINs
- Lists of products
- TXT / CSV / Excel inputs where supported

Example:

```text
https://www.amazon.in/dp/B09BL1CLYF/
```

or:

```text
B09BL1CLYF
```

The ASIN is used as the unique product identifier.

---

# 5. Amazon Review Collection

Amazon's current review interface uses:

```text
/portal/customer-reviews/<ASIN>/
```

Reviews are loaded using the page's:

```text
Show 10 more reviews
```

behavior.

The scraper continuously reads newly appended review blocks and stores only reviews it has not already stored.

Typical extracted fields include:

- Platform
- Marketplace
- ASIN
- Review ID
- Review date
- Username
- Rating
- Review title
- Review text
- Review URL
- Verified purchase
- Helpful votes
- Variant
- Reviewed in India / Other
- Review country
- Scrape timestamp

---

# 6. Amazon Sorting

Amazon supports:

```text
sortBy=recent
```

and:

```text
sortBy=helpful
```

For monitoring and date-range collection, use:

```text
recent
```

Date-range runs automatically force newest-first sorting.

---

# 7. Amazon Date Range

Enable:

```text
Only collect reviews within a date range
```

Then select:

- **From (oldest)**
- **To (newest)**

Both boundaries are inclusive.

Example:

```text
From: 01/09/2026
To:   30/09/2026
```

The scraper:

1. Starts from the newest reviews.
2. Skips reviews newer than the To date.
3. Stores reviews inside the requested range.
4. Continues toward older reviews.
5. Stops when the requested range has been passed.

A date-range run starts from the beginning rather than using the full-history checkpoint.

---

# 8. Important Amazon Limitation

During live testing, Amazon was found to expose only roughly the first **100 written reviews** for some products through its review interface, even when the product page displayed hundreds or thousands of customer reviews.

For example, a product may display:

```text
1,590 customer reviews
```

while only around:

```text
100 reviews
```

can actually be reached through the review interface.

This is an Amazon-side availability limitation.

Therefore:

**The scraper can only collect the reviews Amazon makes accessible through the interface.**

Total ratings should not be treated as the number of written reviews because ratings include star-only ratings.

---

# 9. Amazon Persistent Storage

Amazon data is stored in:

```text
output/reviews.db
```

The database is the master copy.

Excel files are exports generated from this database.

A review already in the database is not inserted a second time.

This enables incremental monitoring.

---

# 10. Amazon Re-runs

For a product whose accessible review history has already been completed, future runs can stop when they reach reviews already stored.

This makes regular monitoring much cheaper than repeatedly collecting the entire accessible history.

For example:

```text
10 reviews on page
0 new
10 already stored
```

indicates that the scraper has reached previously collected reviews.

---

# 11. Amazon Excel Output

Amazon exports contain:

### Reviews
One row per unique review.

### Products
Product-level information such as:

- ASIN
- Product name
- Average rating
- Total ratings
- Reviews collected
- India / Other counts
- Collection status
- Last scraped time

### Run log
Records:

- Timestamp
- Input
- ASIN
- Status
- Reviews added
- Pages fetched
- Stop reason / message

Date-range exports contain only reviews matching the requested range.

---

# 12. Flipkart Review Scraper

Run:

```powershell
python -m streamlit run app_flipkart.py --server.port 8502
```

The Flipkart interface normally opens at:

```text
http://localhost:8502
```

Amazon and Flipkart therefore remain separate Streamlit applications while sharing the same repository.

---

# 13. Flipkart Login

A Flipkart login is normally **not required**.

Testing showed that signed-in and signed-out sessions returned the same review data for the products tested.

The Flipkart scraper therefore defaults to a fresh unsigned browser context.

A signed-in mode is available for testing if required.

---

# 14. Flipkart Input

Use the full Flipkart product URL or review URL containing:

```text
pid=
```

Example:

```text
https://www.flipkart.com/.../p/itm...?pid=MOBXXXXXXXXXXXX
```

Flipkart's PID is used as the product identifier.

---

# 15. Flipkart Review Sorts

Flipkart exposes four major review sort orders:

```text
MOST_RECENT
MOST_HELPFUL
POSITIVE_FIRST
NEGATIVE_FIRST
```

The application can scrape all four.

These are shown in the Streamlit UI as:

- Most Recent
- Most Helpful
- Positive First
- Negative First

Live testing showed that the four sort orders expose significantly different sets of reviews.

Therefore, collecting multiple sorts improves coverage.

---

# 16. Flipkart Duplicate Handling

The same review can appear under multiple sort orders.

The scraper intentionally allows the review to be encountered multiple times but stores only **one unique review**.

The Excel output includes:

```text
Found in sorts
```

Example:

```text
Most Recent, Negative First
```

This means the same review was encountered through both sorts.

The export also includes:

```text
Times seen
```

so repeated appearances remain measurable.

---

# 17. Flipkart Review Identity

Flipkart's review cards currently do not expose a stable review ID or individual review URL.

Duplicate detection therefore uses a fingerprint based on review content such as:

- Rating
- Title
- Variant
- Review text
- Reviewer
- City

Relative date text and vote counts are intentionally excluded from identity matching because both can change over time.

---

# 18. Flipkart Review Dates

Flipkart displays relative dates such as:

```text
Today
1 day ago
12 days ago
1 month ago
3 months ago
```

The scraper stores:

- Original date text
- Approximate age in days
- Approximate calculated date

For example:

```text
Date as shown: 2 months ago
Approx. age:   60 days
```

These dates are approximate by design.

For older analysis, the original Flipkart date text should remain the authoritative value.

---

# 19. Flipkart Month Filter

The sidebar provides:

```text
Keep reviews from the last N months
```

Example:

```text
12
```

keeps approximately the last 12 months of scraped reviews in the run export.

Use:

```text
0
```

to export all stored reviews.

This setting filters the exported data. It does not make Flipkart expose reviews that the website itself does not make accessible.

---

# 20. Flipkart Review Fields

Typical Flipkart fields include:

- Platform
- Product PID
- Product name
- Rating
- Review title
- Review text
- Variant
- Reviewer name
- City
- Verified purchase
- Helpful votes
- Second vote count
- Date as shown
- Approximate age
- Approximate date
- Found in sorts
- Times seen
- First sort/page where found
- First scraped timestamp
- Last seen timestamp

---

# 21. Truncated Flipkart Reviews

Some Flipkart reviews appear with text ending in:

```text
... more
```

The native page does not always allow this text to be expanded reliably.

Such reviews are stored with:

```text
Text truncated = Y
```

This makes incomplete text identifiable during analysis.

---

# 22. Flipkart Coverage Limitation

Flipkart may display thousands of reviews while only exposing a much smaller subset through accessible review pages.

Live tests showed that:

- Most Recent exposes one subset
- Most Helpful exposes a different subset
- Positive First exposes another subset
- Negative First exposes another subset

Combining all four sorts significantly increases coverage, but it still does **not** guarantee collection of every review displayed in Flipkart's total review count.

The application therefore distinguishes between:

```text
Reviews claimed by Flipkart
```

and:

```text
Unique reviews collected
```

---

# 23. Flipkart Persistent Storage

Flipkart data is stored separately from Amazon:

```text
output_flipkart/flipkart_reviews.db
```

Amazon and Flipkart databases are intentionally independent.

This avoids schema conflicts between:

```text
Amazon ASIN
```

and:

```text
Flipkart PID
```

---

# 24. Flipkart Excel Output

Flipkart exports contain:

### Reviews
One row per unique review.

### Products
Includes:

- PID
- Product name
- Input URL
- Total ratings
- Reviews claimed by Flipkart
- Unique reviews collected
- Count found through Most Recent
- Count found through Most Helpful
- Count found through Positive First
- Count found through Negative First
- Month filter
- Last scraped timestamp

### Run log
Includes:

- Timestamp
- Input
- PID
- Status
- New unique reviews
- Reviews seen including duplicates
- Pages fetched
- Stop reason

---

# 25. Export All Stored Flipkart Reviews

Set:

```text
Keep reviews from the last N months = 0
```

Then use:

```text
Export everything stored so far
```

in the Streamlit application.

This creates an Excel export containing all unique Flipkart reviews currently stored in the database.

---

# 26. Pacing and Budgets

Both applications use conservative request pacing.

Typical controls include:

- Seconds between pages
- Maximum pages per product / sort
- Maximum pages per hour
- Maximum pages per day
- Maximum products per session
- Additional pauses between products

The goal is low-and-slow collection rather than high-speed scraping.

Do not run multiple scraper instances against the same site in parallel.

---

# 27. Stop Button

Both Streamlit applications provide a Stop button.

Stopping a run keeps reviews already written to the database.

A later run can continue collecting without duplicating reviews already stored.

---

# 28. Clear / Start New

After a Streamlit job finishes, use:

```text
Clear / start new
```

to remove the previous run's status and results from the UI.

This does **not** delete:

- SQLite databases
- Previously collected reviews
- Excel exports
- Browser sessions
- Settings

---

# 29. Debugging

Amazon diagnostic pages are stored in:

```text
debug/
```

Flipkart diagnostic pages are stored in:

```text
debug_flipkart/
```

If a product suddenly returns no reviews, inspect the saved HTML before changing selectors.

Amazon selectors primarily live in:

```text
amazon_reviews/parser.py
```

Flipkart extraction logic primarily lives in:

```text
flipkart_reviews/core.py
```

---

# 30. Git Safety

Never commit local browser sessions or scraped databases.

Recommended `.gitignore` entries:

```gitignore
# Python
.venv/
__pycache__/
*.pyc

# Browser sessions
chrome_profile/
browser_profile/
browser_profile_chrome/

# Amazon data
output/
debug/

# Flipkart data
output_flipkart/
debug_flipkart/

# Generated files
*.db
*.db.bak
*.xlsx
*.log

# Diagnostic files
portal_inspect.json
diagnose_report.txt
flipkart_inspect*.json
sort_*.json
```

The Chrome profile may contain active login cookies and must never be committed.

---

# 31. Tests

Run offline tests with:

```powershell
python -m unittest discover -s tests -v
```

Tests use synthetic pages and fake browser sessions wherever possible.

They do not guarantee that Amazon or Flipkart have not changed their live page structure.

Always validate a new scraper version on one product with a small page limit before starting a large batch.

---

# 32. Important Disclaimer

Amazon and Flipkart may restrict automated access, limit accessible review history, change page structures, or introduce additional verification.

The number of reviews shown by a marketplace does not guarantee that every review is available through its public review interface.

Use conservative limits, monitor browser behavior during runs, and comply with the platform's applicable terms and policies.

This project does not solve CAPTCHAs, OTPs or other authentication challenges automatically.
