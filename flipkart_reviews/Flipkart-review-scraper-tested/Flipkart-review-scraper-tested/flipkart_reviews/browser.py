"""Attach to Chrome and read Flipkart product/review pages.

Chrome must be started with ``start_chrome.bat``.  The reader waits for real
review cards when a page reports written reviews, and returns enough page
metadata for the scraper to validate PID-only fallback URLs.
"""
from __future__ import annotations

import re

from .core import JS_PAGE as JS_PAGE_LEGACY


JS_CANONICAL = r"""
() => [document.querySelector('link[rel="canonical"]'), document.querySelector('meta[property="og:url"]')]
  .map(e => e ? (e.href || e.content || '') : '').filter(Boolean)
"""

# Include ordinary /product-reviews/ anchors and review-labelled anchors that
# Flipkart sometimes routes through a generated URL.
JS_REVIEW_LINKS = r"""
() => [...document.querySelectorAll('a[href]')]
  .filter(a => /\/product-reviews\//i.test(a.href || '') ||
               /^(?:(?:see|view|read)\s+)?all(?:\s+[\d,]+)?\s+reviews?$/i.test((a.innerText || '').trim()))
  .map(a => a.href).filter(Boolean).slice(0, 50)
"""

JS_PAGE_INFO = r"""
() => ({
  title: document.title || '',
  text_len: document.body ? (document.body.innerText || '').length : 0
})
"""


# Flipkart's newer review page uses React-Native-Web markup.  Its date text
# starts with a middle dot (for example, "· 3 days ago") and its star rating
# is graphical.  The older reader finds the text roots but cannot add the
# numeric rating required by core.parse_card().  The structured reader below
# emits the same newline-delimited card contract, including a validated rating
# on line one.
JS_MODERN_REVIEW_FALLBACK = r"""
() => {
  const clean = value => String(value || '').replace(/\u00a0/g, ' ').replace(/[ \t]+/g, ' ').trim();
  const linesOf = element => clean(element && (element.innerText || element.textContent || ''))
    .split(/\r?\n/).map(clean).filter(Boolean);
  // Saved Flipkart pages use both "8 days ago" and "Sep, 2024".  The
  // previous fallback accepted only absolute dates with a day number, which
  // made an entirely visible old-review page look empty.
  const datePattern = /^(?:[·•\-–—]?\s*)?(?:today|yesterday|just now|(?:\d+|a|an)\s+(?:second|minute|hour|day|week|month|year)s?\s+ago|(?:\d{1,2}\s+)?[A-Za-z]{3,9},?\s+\d{4})$/i;
  const countPattern = /[\d,]+\s+ratings?\s+and\s+[\d,]+\s+reviews?/i;

  const ratingTitles = new Map();
  const addTitles = (rating, titles) => titles.forEach(title => ratingTitles.set(title.toLowerCase(), rating));
  addTitles(5, [
    'Fabulous!', 'Terrific', 'Just wow!', 'Mind-blowing purchase', 'Must buy!',
    'Brilliant', 'Classy product', 'Highly recommended', 'Perfect product!',
    'Excellent', 'Simply awesome', 'Awesome', 'Best in the market!', 'Great product',
    'Super!', 'Wonderful', 'Terrific purchase', 'Worth every penny', 'Liked',
    'Loved it', 'Great'
  ]);
  addTitles(4, [
    'Good choice', 'Delightful', 'Nice product', 'Really Nice', 'Worth the money',
    'Pretty good', 'Very Good', 'Good quality product', 'Value-for-money'
  ]);
  addTitles(3, [
    'Fair', 'Nice', 'Good', 'Does the job', 'Decent product', 'Just okay',
    'Met Expectations'
  ]);
  addTitles(2, [
    'Not good', 'Bad quality', 'Could be way better', 'Slightly disappointed',
    'Expected a better product', 'Did not meet expectations', 'Moderate'
  ]);
  addTitles(1, [
    'Terrible product', 'Absolute rubbish!', 'Utterly Disappointed', 'Very poor',
    'Waste of money!', 'Hated it!', "Don't waste your money", 'Unsatisfactory',
    'Worthless', 'Useless product', 'Not recommended at all', 'Horrible',
    'Waste product', 'Worst experience ever'
  ]);

  const directRating = root => {
    const attributes = ['aria-label', 'title', 'data-rating', 'data-value'];
    for (const element of [root, ...root.querySelectorAll('*')]) {
      for (const attribute of attributes) {
        const value = clean(element.getAttribute && element.getAttribute(attribute));
        const match = value.match(/(?:^|\b)([1-5](?:\.0)?)\s*(?:out of 5|stars?|rating)(?:\b|$)/i)
          || value.match(/^(?:rating\s*[:=-]?\s*)?([1-5](?:\.0)?)$/i);
        if (match) return Math.round(Number(match[1]));
      }
    }
    return null;
  };

  const renderedStarRating = root => {
    const full = /(?:251\s*,\s*188\s*,\s*5|#fbbc05)/i;
    const empty = /(?:204\s*,\s*204\s*,\s*204|#ccc(?:ccc)?)/i;
    for (const row of root.querySelectorAll('div')) {
      const stars = [...row.children];
      if (stars.length !== 5) continue;
      const looksLikeStarRow = stars.every(star => {
        const style = getComputedStyle(star);
        const width = parseFloat(style.width || '0');
        const height = parseFloat(style.height || '0');
        return (width > 0 && width <= 24 && height > 0 && height <= 24)
          || /(?:star|rating)/i.test((star.className || '') + ' ' + (star.getAttribute('aria-label') || ''));
      });
      if (!looksLikeStarRow) continue;

      let filled = 0;
      let recognized = 0;
      for (const star of stars) {
        const parts = [star, ...star.querySelectorAll('*')];
        const styles = [];
        for (const part of parts) {
          for (const pseudo of [null, '::before', '::after']) {
            const style = getComputedStyle(part, pseudo);
            styles.push([style.color, style.backgroundColor, style.backgroundImage, style.borderColor, style.content].join(' '));
          }
        }
        const joined = styles.join(' ');
        if (full.test(joined)) {
          filled += 1;
          recognized += 1;
        } else if (empty.test(joined)) {
          recognized += 1;
        }
      }
      if (recognized && filled >= 1 && filled <= 5) return filled;
    }
    return null;
  };

  // React keeps the source rating in component props even when the rendered
  // stars contain no readable text.  Inspect only the review subtree, cap the
  // traversal, and accept numbers attached to rating/star-named keys.
  const reactRating = root => {
    const seen = new WeakSet();
    let visited = 0;
    const walk = (value, depth) => {
      if (value == null || depth > 5 || visited > 700) return null;
      if (typeof value !== 'object' && typeof value !== 'function') return null;
      if (seen.has(value)) return null;
      seen.add(value);
      visited += 1;
      let keys;
      try { keys = Object.keys(value); } catch (_) { return null; }
      for (const key of keys) {
        let child;
        try { child = value[key]; } catch (_) { continue; }
        if (/(?:^|_)(?:review)?(?:star)?rating(?:value)?(?:$|_)/i.test(key)
            || /^(?:stars?|reviewRating)$/i.test(key)) {
          const number = Number(child);
          if (Number.isFinite(number) && number >= 1 && number <= 5) return Math.round(number);
        }
      }
      for (const key of keys) {
        if (/^(?:return|sibling|stateNode|_owner)$/i.test(key)) continue;
        let found;
        try { found = walk(value[key], depth + 1); } catch (_) { found = null; }
        if (found) return found;
      }
      return null;
    };

    const elements = [root, ...root.querySelectorAll('*')].slice(0, 80);
    for (const element of elements) {
      let keys = [];
      try { keys = Object.getOwnPropertyNames(element); } catch (_) {}
      for (const key of keys) {
        if (!/^__react(?:Props|Fiber)\$/i.test(key)) continue;
        let found;
        try { found = walk(element[key], 0); } catch (_) { found = null; }
        if (found) return found;
      }
    }
    return null;
  };

  const titleRating = root => {
    const first = root.firstElementChild;
    const candidates = [
      clean(first && (first.innerText || first.textContent)),
      ...linesOf(root).slice(0, 3)
    ];
    for (const candidate of candidates) {
      const rating = ratingTitles.get(candidate.toLowerCase());
      if (rating) return rating;
    }
    return null;
  };

  const findCardRoot = dateElement => {
    let node = dateElement;
    let fallback = null;
    for (let depth = 0; node && depth < 10; depth += 1, node = node.parentElement) {
      const lines = linesOf(node);
      const text = lines.join('\n');
      if (text.length > 5000) break;
      const hasDate = lines.some(line => datePattern.test(line));
      if (!hasDate) continue;
      if ((/Verified Purchase/i.test(text) || /Review for:/i.test(text)) && lines.length >= 5) {
        fallback = node;
      }
      if (/Review for:/i.test(text) && lines.length >= 6) return node;
    }
    return fallback;
  };

  const dateElements = [...document.querySelectorAll('div[dir="auto"], span[dir="auto"], time, span')]
    .filter(element => {
      const text = clean(element.innerText || element.textContent);
      return text.length <= 80 && datePattern.test(text);
    });

  const roots = [];
  const seenRoots = new Set();
  for (const dateElement of dateElements) {
    const root = findCardRoot(dateElement);
    if (root && !seenRoots.has(root)) {
      seenRoots.add(root);
      roots.push(root);
    }
  }

  const cards = [];
  for (const root of roots) {
    const lines = linesOf(root);
    if (lines.length < 5) continue;
    const rating = directRating(root) || renderedStarRating(root) || reactRating(root) || titleRating(root);
    if (!rating) continue;
    if (/^[1-5](?:\.0)?(?:\s|$)/.test(lines[0])) cards.push(lines.join('\n'));
    else cards.push(String(rating) + '\n' + lines.join('\n'));
  }

  const bodyLines = linesOf(document.body);
  const countLine = bodyLines.find(line => countPattern.test(line)) || '';
   return {
    cards,
     candidate_count: roots.length,
     date_anchor_count: dateElements.length,
     loading: /(?:hang on|please wait)[,\s]+loading content/i.test(bodyLines.join(' ')),
    count_line: countLine,
    summary_lines: bodyLines.slice(0, 120),
    title: document.title || ''
  };
}
"""


# Run both readers.  Legacy remains the candidate-count safety net while the
# structured reader supplies parseable React-Native-Web cards.  Retain the
# established output shape so scraper.py, storage.py, and Excel export callers
# remain compatible.
JS_PAGE = r"""
() => {
  const legacyReader = (%s);
  const modernReader = (%s);
  const legacy = legacyReader() || {};
  const modern = modernReader() || {};
  const legacyCards = Array.isArray(legacy.cards) ? legacy.cards : [];
  const modernCards = Array.isArray(modern.cards) ? modern.cards : [];
  const legacyUsable = legacyCards.filter(text => /^[1-5](?:\.\d)?(?:\s|$)/.test(String(text || '').trim()));
  // Legacy extraction is date-rooted and is still useful for counting card
  // candidates, but React-Native-Web cards have graphical ratings and the
  // legacy strings therefore fail core.parse_card().  Prefer the structured
  // fallback whenever it recovered at least as many cards as legacy found.
  const cards = modernCards.length >= legacyCards.length && modernCards.length
    ? modernCards
    : (legacyUsable.length === legacyCards.length ? legacyUsable : modernCards);
  return {
    ...legacy,
    cards,
    candidate_count: Math.max(Number(modern.candidate_count || 0), legacyCards.length),
    date_anchor_count: Number(modern.date_anchor_count || 0),
    loading: Boolean(modern.loading) && cards.length === 0,
    count_line: legacy.count_line || modern.count_line || '',
    summary_lines: legacy.summary_lines || modern.summary_lines || [],
    title: legacy.title || modern.title || document.title || ''
  };
}
""" % (JS_PAGE_LEGACY, JS_MODERN_REVIEW_FALLBACK)

_REAL_ADDRESS = re.compile(r"/(?:p|product-reviews)/itm[0-9a-z]{6,}", re.I)
_COUNT = re.compile(r"[\d,]+\s+ratings?\s+and\s+([\d,]+)\s+reviews?", re.I)


def _written_reviews(count_line):
    match = _COUNT.search(count_line or "")
    if not match:
        return None
    return int(match.group(1).replace(",", ""))


def settled_read(page, js, poll_ms=500, empty_after_ms=3500, settle_ms=700, max_ms=12000):
    """Wait for cards to appear and stop when their count settles.

    A positive ``N reviews`` line is not treated as an empty result.  In that
    case the full wait is used so a slow dynamic render cannot be mistaken
    for a product with no reviews.  A confirmed zero-review page may return
    after ``empty_after_ms``.
    """
    waited = 0
    latest = {}
    while True:
        latest = page.evaluate(js) or {}
        cards = latest.get("cards") or []
        if cards:
            n = len(cards)
            for _ in range(3):
                page.wait_for_timeout(settle_ms)
                again = page.evaluate(js) or {}
                m = len(again.get("cards") or [])
                if m < n:
                    break
                grew = m > n
                latest, n = again, m
                if not grew:
                    break
            return latest

        written = _written_reviews(latest.get("count_line", ""))
        if waited >= max_ms:
            return latest
        if written == 0 and waited >= empty_after_ms:
            return latest

        page.wait_for_timeout(poll_ms)
        waited += poll_ms


class FlipkartSession:
    def __init__(self, settings):
        self.s = settings
        self._pw = None
        self.ctx = None
        self.page = None
        self._own_ctx = False

    def __enter__(self):
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        try:
            browser = self._pw.chromium.connect_over_cdp(self.s.cdp_url)
        except Exception as exc:
            self._pw.stop()
            raise RuntimeError(
                "Could not connect to Chrome at "
                + self.s.cdp_url
                + ". Start it with start_chrome.bat and keep it open."
            ) from exc
        if self.s.signed_in and browser.contexts:
            self.ctx = browser.contexts[0]
        else:
            self.ctx = browser.new_context()
            self._own_ctx = True
        self.page = self.ctx.new_page()
        return self

    def __exit__(self, *exc):
        try:
            if self.page is not None and not self.page.is_closed():
                self.page.close()
        except Exception:
            pass
        try:
            if self._own_ctx and self.ctx is not None:
                self.ctx.close()
        except Exception:
            pass
        try:
            if self._pw:
                self._pw.stop()
        except Exception:
            pass

    def _ensure_page(self):
        if self.page is None or self.page.is_closed():
            self.page = self.ctx.new_page()

    def _canonical(self):
        try:
            return [url for url in (self.page.evaluate(JS_CANONICAL) or []) if url]
        except Exception:
            return []

    def _review_links(self):
        try:
            return list(dict.fromkeys(url for url in (self.page.evaluate(JS_REVIEW_LINKS) or []) if url))
        except Exception:
            return []

    def _page_info(self):
        try:
            info = self.page.evaluate(JS_PAGE_INFO) or {}
            return str(info.get("title") or ""), int(info.get("text_len") or 0)
        except Exception:
            return "", 0

    def _enrich(self, data, requested_url=""):
        """Add navigation metadata without changing the JS_PAGE contract."""
        result = dict(data or {})
        title, text_len = self._page_info()
        result["title"] = str(result.get("title") or title)
        result["text_len"] = text_len
        result["requested_url"] = requested_url
        result["final_url"] = self.page.url
        result["canonical"] = self._canonical()
        result["review_links"] = self._review_links()
        return result

    def read_page(self, url: str) -> dict:
        self._ensure_page()
        self.page.goto(url, wait_until="domcontentloaded", timeout=60000)
        if getattr(self.s, "fast_page_read", True):
            data = settled_read(self.page, JS_PAGE)
        else:
            self.page.wait_for_timeout(4500)
            data = self.page.evaluate(JS_PAGE) or {}
        return self._enrich(data, requested_url=url)

    def resolve_link(self, url: str) -> dict:
        """Open a PID-only input and collect every usable address source."""
        self._ensure_page()
        self.page.goto(url, wait_until="domcontentloaded", timeout=60000)

        waited = 0
        last_signature = None
        stable = 0
        canonical = []
        review_links = []
        title, text_len = "", 0
        while waited <= 8000:
            canonical = self._canonical()
            review_links = self._review_links()
            title, text_len = self._page_info()
            addresses = [self.page.url] + canonical + review_links
            if any(_REAL_ADDRESS.search(value or "") for value in addresses):
                break

            signature = (self.page.url, tuple(canonical), tuple(review_links), text_len)
            stable = stable + 1 if signature == last_signature else 0
            last_signature = signature
            # A normal, stable product page with no address can move directly
            # to the validated PID-only fallback instead of wasting 8 seconds.
            if waited >= 3500 and text_len >= 400 and stable >= 2:
                break
            self.page.wait_for_timeout(500)
            waited += 500

        return {
            "final_url": self.page.url,
            "canonical": canonical,
            "review_links": review_links,
            "title": title,
            "text_len": text_len,
        }

    def page_html(self) -> str:
        try:
            return self.page.content()
        except Exception:
            return ""
