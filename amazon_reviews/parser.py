"""Extract reviews from Amazon's legacy and ARP/React review pages."""
from __future__ import annotations
import json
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
    country_flag: str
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
    selected_star: str = ""
    matching_reviews: int | None = None

def detect_state(html: str, url: str) -> str:
    u, low = (url or "").lower(), (html or "").lower()
    if "/ap/signin" in u or "/ap/register" in u:
        return "signin"
    if any(token in u for token in ("/ap/cvf", "/ap/challenge", "/ap/mfa")):
        return "verify"
    if any(token in low for token in ("validatecaptcha", "enter the characters you see below", "type the characters you see in this image")):
        return "captcha"
    if "automated access to amazon data" in low or "api-services-support@amazon" in low:
        return "blocked"
    if 'data-hook="review"' not in low and 'id="customer_review-' not in low and ("page not found" in low or "looking for something?" in low):
        return "not_found"
    return "ok"

def _int(text):
    m = re.search(r"[\d,]+", str(text or ""))
    return int(m.group(0).replace(",", "")) if m else None

def _float(text):
    m = re.search(r"\d+(?:[.,]\d+)?", str(text or ""))
    return float(m.group(0).replace(",", ".")) if m else None

_DATE_RE = re.compile(r"Reviewed in (?:the )?(.*?)\s+on\s+(.+)$", re.I)
_DATE_FORMATS = ("%d %B %Y", "%d %b %Y", "%B %d, %Y", "%b %d, %Y")

def parse_review_date(text):
    m = _DATE_RE.search((text or "").strip())
    if not m:
        return None, "", ""
    country = re.sub(r"[^\w\s]", "", m.group(1)).strip()
    parsed = None
    for fmt in _DATE_FORMATS:
        try:
            parsed = datetime.strptime(m.group(2).strip(), fmt).date()
            break
        except ValueError:
            pass
    return parsed, country, "India" if country.lower() == "india" else "Other"

_PLAYER_NOISE = re.compile(
    r"The video showcases the product in use\.?|Video Player is loading\.?|"
    r"This is a modal window\.?|The media could not be loaded\.?|"
    r"Beginning of dialog window\.?|End of dialog window\.?|"
    r"(?:Close|Play|Pause|Mute|Unmute|Fullscreen) (?:Video|Player)", re.I)

def _clean(text):
    return re.sub(r"[ \t]+", " ", text).strip()

def _review_body(el):
    if el is None:
        return ""
    # Work on a copy; avoid changing the original review DOM during parsing.
    body = BeautifulSoup(str(el), "lxml")
    for br in body.find_all("br"):
        br.replace_with("\n")
    for junk in body.select(
        ".a-expander-prompt, .a-expander-header, script, style, noscript, "
        "video, audio, iframe, .video-js, .vjs-modal-dialog, "
        "[class*='video-player'], [data-testid*='video-player'], [aria-label='Video Player']"
    ):
        junk.decompose()
    text = _PLAYER_NOISE.sub("", body.get_text())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(_clean(line) for line in text.splitlines()).strip())

def _permalink(domain, review_id, href):
    href = (href or "").split("?")[0]
    if href.startswith("/"):
        return "https://" + domain + href
    return href if href.startswith("http") else "https://" + domain + "/gp/customer-reviews/" + review_id

def _helpful(el):
    if el is None:
        return 0
    text = el.get_text(" ", strip=True).lower()
    return 1 if text.startswith("one person") else (_int(text) or 0)

def parse_review_page(html, domain="www.amazon.in"):
    soup = BeautifulSoup(html, "lxml")
    page = ParsedPage()
    bootstrap = soup.select_one("script#arp-bootstrap")
    if bootstrap and bootstrap.string:
        try:
            data = json.loads(bootstrap.string)
        except (ValueError, TypeError):
            data = {}
        product = data.get("product") or {}
        ratings = data.get("ratings") or {}
        page.product.name = product.get("productTitle") or ""
        page.product.avg_rating = ratings.get("rating")
        page.product.total_ratings = ratings.get("ratingCount")
        page.selected_star = (data.get("filters") or {}).get("filterByStar") or ""
        page.matching_reviews = _int((data.get("reviewList") or {}).get("reviewCountText"))
        # Only unfiltered lists provide a safe product-wide text-review count.
        # reviewCountText on a star/media/verified list is FILTERED and must not
        # be mistaken for a lifetime count.
        filters = data.get("filters") or {}
        if (filters.get("filterByStar") in (None, "", "all_stars")
                and filters.get("reviewerType", "all_reviews") == "all_reviews"
                and filters.get("mediaType", "all_contents") == "all_contents"):
            page.product.total_reviews = page.matching_reviews
    link = soup.select_one('[data-hook="product-link"]')
    if link:
        page.product.name = _clean(link.get_text(" ", strip=True))
    avg = soup.select_one('[data-hook="rating-out-of-text"]')
    if avg:
        page.product.avg_rating = _float(avg.get_text(" ", strip=True))
    count = soup.select_one('[data-hook="cr-filter-info-review-rating-count"]')
    count_text = count.get_text(" ", strip=True) if count else ""
    match = re.search(r"([\d,]+)\s+total ratings?", count_text, re.I)
    if match:
        page.product.total_ratings = _int(match.group(1))
    match = re.search(r"([\d,]+)\s+with reviews?", count_text, re.I)
    if match:
        page.product.total_reviews = _int(match.group(1))
    if page.product.total_ratings is None:
        count = soup.select_one('[data-hook="total-review-count"]')
        if count:
            page.product.total_ratings = _int(count.get_text(" ", strip=True))
    fill_product_rating(soup, page.product)
    if bootstrap and bootstrap.string and isinstance(data, dict):
        filters = data.get("filters") or {}
        if (filters.get("filterByStar") not in (None, "", "all_stars")
                or filters.get("reviewerType", "all_reviews") != "all_reviews"
                or filters.get("mediaType", "all_contents") != "all_contents"):
            # Legacy header fallbacks may describe the filtered result, not
            # lifetime product reviews; avoid exporting a misleading total.
            page.product.total_reviews = None
    nodes = soup.select('[data-hook="review"]') or soup.select('li[id^="customer_review-"]')
    for node in nodes:
        rid = node.get("id", "").strip()
        if rid.startswith("customer_review-"):
            rid = rid[len("customer_review-"):]
        if not rid:
            continue
        rating_el = node.select_one('[data-hook="review-star-rating"], [data-hook="cmps-review-star-rating"]')
        arp_star = node.select_one('[data-testid="arp-review-stars"] [aria-label]')
        rating = _float(rating_el.get_text(" ", strip=True)) if rating_el else (_float(arp_star.get("aria-label")) if arp_star else None)
        title_el = node.select_one('[data-hook="review-title"], [data-testid="arp-review-title-link"]')
        title, href = "", ""
        if title_el:
            href = title_el.get("href", "")
            for junk in title_el.select("i, .a-icon-alt"):
                junk.decompose()
            title = _clean(title_el.get_text(" ", strip=True))
        body_el = node.select_one('[data-hook="review-body"], [data-testid="arp-review-body"]')
        body = _review_body(body_el)
        date_el = node.select_one('[data-hook="review-date"], [data-testid="arp-review-date"]')
        date_text = date_el.get_text(" ", strip=True) if date_el else ""
        review_date, country, flag = parse_review_date(date_text)
        user = node.select_one(".a-profile-name")
        variant = node.select_one('[data-hook="format-strip"], [data-hook="format-strip-linkless"], [data-testid="arp-review-variation"]')
        badge = node.select_one('[data-hook="avp-badge"], [data-hook="avp-badge-linkless"], [data-testid="arp-review-verified"]')
        votes = _helpful(node.select_one('[data-hook="helpful-vote-statement"]'))
        if not votes:
            m = re.search(r"(\d[\d,]*|one)\s+(?:people|person)\s+found\s+this\s+helpful", node.get_text(" ", strip=True), re.I)
            if m:
                votes = 1 if m.group(1).lower() == "one" else int(m.group(1).replace(",", ""))
        page.reviews.append(Review(rid, review_date, date_text, country, flag,
            _clean(user.get_text(" ", strip=True)) if user else "", rating, title, body,
            _permalink(domain, rid, href), bool(badge and "verified" in badge.get_text(" ", strip=True).lower()),
            votes, _clean(variant.get_text(" ", strip=True)) if variant else ""))
    nxt = soup.select_one("ul.a-pagination li.a-last")
    old_next = bool(nxt and "a-disabled" not in (nxt.get("class") or []) and nxt.find("a"))
    page.has_next = bool(soup.select_one('[data-hook="show-more-button"], button[data-testid="arp-load-more-reviews"]')) or old_next
    return page
