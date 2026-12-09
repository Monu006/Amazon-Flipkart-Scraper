"""Parse Amazon.in review markup (HTML string) into structured data.

Works for the portal reviews page (<li data-hook="review">) and the older
page (<div data-hook="review">). All Amazon-specific selectors live in this
file, so a layout change only needs fixes here.
"""
from __future__ import annotations
from .rating_fallback import fill_product_rating

import re
from dataclasses import dataclass, field
from datetime import date, datetime

from bs4 import BeautifulSoup
from .rating_fallback import fill_product_rating


@dataclass
class Review:
    review_id: str
    review_date: date | None
    review_date_text: str
    review_country: str
    country_flag: str          # "India" | "Other" | ""
    username: str
    rating: float | None
    title: str
    body: str
    review_url: str
    verified: bool
    helpful_votes: int
    variant: str


@dataclass
class ProductInfo:
    name: str = ""
    avg_rating: float | None = None
    total_ratings: int | None = None
    total_reviews: int | None = None


@dataclass
class ParsedPage:
    reviews: list[Review] = field(default_factory=list)
    product: ProductInfo = field(default_factory=ProductInfo)
    has_next: bool = False


# ---------------------------------------------------------------- page state
def detect_state(html: str, url: str) -> str:
    """Return ok | signin | verify | captcha | blocked | not_found."""
    u = (url or "").lower()
    low = (html or "").lower()
    if "/ap/signin" in u or "/ap/register" in u:
        return "signin"
    if "/ap/cvf" in u or "/ap/challenge" in u or "/ap/mfa" in u:
        return "verify"
    if (
        "validatecaptcha" in low
        or "enter the characters you see below" in low
        or "type the characters you see in this image" in low
    ):
        return "captcha"
    if "automated access to amazon data" in low or "api-services-support@amazon" in low:
        return "blocked"
    has_reviews = 'data-hook="review"' in low
    if not has_reviews and ("<title>page not found" in low or "looking for something?" in low):
        return "not_found"
    return "ok"


# ------------------------------------------------------------------- helpers
def _int(text):
    if not text:
        return None
    m = re.search(r"[\d,]+", text)
    return int(m.group(0).replace(",", "")) if m else None


def _float(text):
    if not text:
        return None
    m = re.search(r"\d+(?:[.,]\d+)?", text)
    return float(m.group(0).replace(",", ".")) if m else None


_DATE_RE = re.compile(r"Reviewed in (?:the )?(.*?)\s+on\s+(.+)$", re.I)
_DATE_FORMATS = ("%d %B %Y", "%d %b %Y", "%B %d, %Y", "%b %d, %Y")


def parse_review_date(text):
    """'Reviewed in India on 12 March 2025' -> (date, 'India', 'India')."""
    text = (text or "").strip()
    m = _DATE_RE.search(text)
    if not m:
        return None, "", ""
    country = re.sub(r"[^\w\s]", "", m.group(1)).strip()      # drops flag emoji
    raw_date = m.group(2).strip()
    parsed = None
    for fmt in _DATE_FORMATS:
        try:
            parsed = datetime.strptime(raw_date, fmt).date()
            break
        except ValueError:
            continue
    flag = "India" if country.lower() == "india" else "Other"
    return parsed, country, flag


def _helpful(el):
    if el is None:
        return 0
    text = el.get_text(" ", strip=True).lower()
    if text.startswith("one person"):
        return 1
    return _int(text) or 0


def _helpful_from_text(text):
    m = re.search(r"(\d[\d,]*|one)\s+(?:people|person)\s+found\s+this\s+helpful", text or "", re.I)
    if not m:
        return 0
    return 1 if m.group(1).lower() == "one" else int(m.group(1).replace(",", ""))


# Text injected by Amazon's image/video widgets inside the review body, e.g. "The media could not be loaded."
_MEDIA_NOISE = re.compile(r"The media could not be loaded\.?", re.I)


def _clean(text):
    return re.sub(r"[ \t]+", " ", text).strip()


def _permalink(domain, review_id, href):
    href = (href or "").split("?")[0]
    if href.startswith("/"):
        return "https://" + domain + href
    if href.startswith("http"):
        return href
    return "https://" + domain + "/gp/customer-reviews/" + review_id


# -------------------------------------------------------------------- parser
def parse_review_page(html, domain="www.amazon.in"):
    soup = BeautifulSoup(html, "lxml")
    page = ParsedPage()

    # --- product header (only present on the full page, not on review fragments)

    fill_product_rating(soup, page.product)
    link = soup.select_one('[data-hook="product-link"]')
    
    if link:
        page.product.name = _clean(link.get_text(" ", strip=True))
    avg_el = soup.select_one('[data-hook="rating-out-of-text"]')
    page.product.avg_rating = _float(avg_el.get_text(" ", strip=True)) if avg_el else None
    count_el = soup.select_one('[data-hook="cr-filter-info-review-rating-count"]')
    count_text = count_el.get_text(" ", strip=True) if count_el else ""
    m = re.search(r"([\d,]+)\s+total ratings?", count_text, re.I)
    if m:
        page.product.total_ratings = _int(m.group(1))
    m = re.search(r"([\d,]+)\s+with reviews?", count_text, re.I)
    if m:
        page.product.total_reviews = _int(m.group(1))
    if page.product.total_ratings is None:
        g = soup.select_one('[data-hook="total-review-count"]')
        if g:
            page.product.total_ratings = _int(g.get_text(" ", strip=True))

    # --- reviews: no tag name here, so <li> (portal page) and <div> (old page) both match
    # fill the rating, totals and review count when the older markup did not have them (rating_fallback.py)
    fill_product_rating(soup, page.product)

    for node in soup.select('[data-hook="review"]'):
        review_id = node.get("id", "").strip()
        if not review_id:
            continue
        rating_el = node.select_one(
            '[data-hook="review-star-rating"], [data-hook="cmps-review-star-rating"]'
        )
        rating = _float(rating_el.get_text(" ", strip=True)) if rating_el else None

        title_el = node.select_one('[data-hook="review-title"]')
        title, href = "", ""
        if title_el:
            href = title_el.get("href", "")
            for junk in title_el.select("i, .a-icon-alt"):
                junk.decompose()
            title = _clean(title_el.get_text(" ", strip=True))

        body_el = node.select_one('[data-hook="review-body"]')
        body = ""
        if body_el:
            for br in body_el.find_all("br"):
                br.replace_with("\n")
            for junk in body_el.select(".a-expander-prompt, .a-expander-header"):
                junk.decompose()
            for junk in body_el.select("script, style, noscript"):
                junk.decompose()
            raw_text = _MEDIA_NOISE.sub("", body_el.get_text())
            body = "\n".join(_clean(line) for line in raw_text.splitlines()).strip()
            body = re.sub(r"\n{3,}", "\n\n", body)

        date_el = node.select_one('[data-hook="review-date"]')
        date_text = date_el.get_text(" ", strip=True) if date_el else ""
        r_date, country, flag = parse_review_date(date_text)

        user_el = node.select_one(".a-profile-name")
        variant_el = node.select_one(
            '[data-hook="format-strip"], [data-hook="format-strip-linkless"]'
        )
        badge = node.select_one('[data-hook="avp-badge"], [data-hook="avp-badge-linkless"]')
        votes = _helpful(node.select_one('[data-hook="helpful-vote-statement"]'))
        if not votes:
            votes = _helpful_from_text(node.get_text(" ", strip=True))

        page.reviews.append(
            Review(
                review_id=review_id,
                review_date=r_date,
                review_date_text=date_text,
                review_country=country,
                country_flag=flag,
                username=_clean(user_el.get_text(" ", strip=True)) if user_el else "",
                rating=rating,
                title=title,
                body=body,
                review_url=_permalink(domain, review_id, href),
                verified=bool(badge and "verified" in badge.get_text(" ", strip=True).lower()),
                helpful_votes=votes,
                variant=_clean(variant_el.get_text(" ", strip=True)) if variant_el else "",
            )
        )

    # --- more reviews available? (portal "Show more" button, or old numbered pagination)
    nxt = soup.select_one("ul.a-pagination li.a-last")
    has_old_next = bool(nxt is not None and "a-disabled" not in (nxt.get("class") or []) and nxt.find("a"))
    page.has_next = bool(soup.select_one('[data-hook="show-more-button"]')) or has_old_next
    return page
