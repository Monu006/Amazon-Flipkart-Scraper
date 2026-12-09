"""Resolve Flipkart product links and provide a safe PID-only fallback.

Normal links keep using their real ``/<slug>/p/itm...`` address.  Links such
as ``/p/p/p?pid=...`` are opened once and resolved from the address bar,
canonical URL, or a review link on the page.  If Flipkart exposes none of
those even though the product page loaded normally, the scraper may use the
PID-only ``/product/product-reviews/itme`` endpoint.  That fallback is not
accepted until the first reviews page is validated.
"""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlencode, urlparse

from .core import ProductRef, parse_input


_ITEM = re.compile(r"/([^/]+)/(?:p|product-reviews)/(itm[0-9a-z]+)", re.I)
MIN_ITEM_LEN = 8  # real ids are 16 characters; "itme" (4) is a placeholder
MIN_PAGE_TEXT = 400
MIN_TITLE_LEN = 6
FALLBACK_SLUG = "product"
FALLBACK_ITEM_ID = "itme"

_BAD_TITLE = re.compile(
    r"access denied|captcha|are you a robot|not a robot|unusual traffic|verify you are|page not found|"
    r"404 not found|error 404|went wrong|oops",
    re.I,
)


def is_placeholder_item(item_id: str) -> bool:
    return len(item_id or "") < MIN_ITEM_LEN


def _flipkart_host(host: str) -> bool:
    host = (host or "").lower()
    return host == "flipkart.com" or host.endswith(".flipkart.com")


def _pid(url: str) -> str:
    try:
        parts = urlparse(url if "://" in (url or "") else "https://" + (url or ""))
    except (TypeError, ValueError):
        return ""
    return (parse_qs(parts.query).get("pid") or [""])[0].strip().upper()


def parse_link(raw: str) -> ProductRef:
    """Like :func:`parse_input`, but also accept links needing resolution."""
    ref = parse_input(raw)
    if ref.ok:
        if is_placeholder_item(ref.item_id):
            ref.item_id, ref.slug = "", ""
        return ref

    text = (raw or "").strip()
    if not text:
        return ref
    if "://" not in text:
        text = "https://" + text
    parts = urlparse(text)
    if not _flipkart_host(parts.hostname or ""):
        return ref
    pid = (parse_qs(parts.query).get("pid") or [""])[0].strip()
    if not pid:
        return ref
    return ProductRef(raw, pid=pid.upper())


def needs_resolve(ref: ProductRef) -> bool:
    return bool(ref.ok and ref.pid and not ref.item_id)


def ref_from_urls(urls, pid=None):
    """Return the best real Flipkart item address found in ``urls``.

    A candidate whose ``pid`` matches the requested product wins.  If a PID
    was requested, a candidate carrying a different PID is never returned.
    This prevents a generic/store page from resolving to an unrelated item.
    """
    want = (pid or "").strip().upper()
    first = None
    for url in urls or []:
        text = (url or "").strip()
        if not text:
            continue
        parts = urlparse(text if "://" in text else "https://" + text)
        if not _flipkart_host(parts.hostname or "") or (parts.hostname or "").lower().startswith("dl."):
            continue
        match = _ITEM.search(parts.path)
        if not match or is_placeholder_item(match.group(2)):
            continue
        got = (parse_qs(parts.query).get("pid") or [""])[0].strip().upper()
        candidate = (match.group(1), match.group(2).lower(), got)
        if want and got == want:
            return candidate
        if want and got and got != want:
            continue
        if first is None:
            first = candidate
    return first


def fallback_ref(ref: ProductRef) -> ProductRef:
    """Put the validated-later PID-only review route on ``ref`` in place."""
    ref.slug = FALLBACK_SLUG
    ref.item_id = FALLBACK_ITEM_ID
    setattr(ref, "fallback", True)
    return ref


def fallback_reviews_url(pid: str, sort_code: str, page: int = 1) -> str:
    """Build Flipkart's PID-only reviews address used as the last fallback."""
    query = {
        "pid": (pid or "").strip().upper(),
        "lid": "",
        "aid": "overall",
        "certifiedBuyer": "false",
        "sortOrder": sort_code,
    }
    if page > 1:
        query["page"] = page
    return (
        "https://www.flipkart.com/"
        + FALLBACK_SLUG
        + "/product-reviews/"
        + FALLBACK_ITEM_ID
        + "?"
        + urlencode(query)
    )


def looks_like_product_page(data) -> bool:
    """True when the browser clearly loaded an ordinary Flipkart page."""
    data = data or {}
    title = (data.get("title") or "").strip()
    if len(title) < MIN_TITLE_LEN or _BAD_TITLE.search(title):
        return False
    try:
        text_len = int(data.get("text_len") or 0)
    except (TypeError, ValueError):
        return False
    if text_len < MIN_PAGE_TEXT:
        return False
    host = urlparse(data.get("final_url") or "").hostname or ""
    return _flipkart_host(host) and not host.lower().startswith("dl.")


def reviews_page_matches(data, pid: str) -> bool:
    """Validate that a loaded fallback is usable for the requested product.

    The page must be a normal Flipkart page, must not expose a conflicting
    PID in its final/canonical/review URLs, and must contain either a ratings
    count or at least one review-card candidate.  A page with ``0 reviews``
    is valid; an empty, blocked, store, or unrelated page is not.
    """
    data = data or {}
    if not looks_like_product_page(data):
        return False

    want = (pid or "").strip().upper()
    urls = [data.get("final_url", "")]
    urls.extend(data.get("canonical") or [])
    urls.extend(data.get("review_links") or [])
    observed = {value for value in (_pid(url) for url in urls) if value}
    if observed and want not in observed:
        return False

    count_line = (data.get("count_line") or "").strip()
    cards = data.get("cards") or []
    return bool(count_line or cards)
