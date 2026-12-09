"""Turn whatever the user pastes (full URL, short link, bare ASIN) into an ASIN."""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse

from .config import Config

_ASIN = re.compile(r"^[A-Z0-9]{10}$", re.I)
_PATH = re.compile(
        r"/(?:dp|gp/product|product-reviews|portal/customer-reviews|gp/aw/d|gp/aw/cr|exec/obidos/ASIN|d)/([A-Z0-9]{10})(?:[/?#]|$)",
)
_SHORT_HOSTS = {"amzn.in", "amzn.to", "a.co", "amzn.eu"}


@dataclass
class ParsedInput:
    raw: str
    kind: str          # "asin" | "short" | "error"
    asin: str = ""
    error: str = ""


def asin_from_url(url: str) -> str:
    m = _PATH.search(urlparse(url).path + "/")
    return m.group(1).upper() if m else ""


def parse_input(raw: str) -> ParsedInput:
    text = (raw or "").strip()
    if not text:
        return ParsedInput(raw, "error", error="empty line")
    if _ASIN.match(text):
        return ParsedInput(raw, "asin", asin=text.upper())
    if "://" not in text:
        text = "https://" + text
    host = (urlparse(text).hostname or "").lower()
    if host in _SHORT_HOSTS:
        return ParsedInput(raw, "short")
    if not (host == "amazon.in" or host.endswith(".amazon.in")):
        return ParsedInput(raw, "error", error=f"not an Amazon.in link ({host or 'no host'})")
    asin = asin_from_url(text)
    if not asin:
        return ParsedInput(raw, "error", error="could not find a 10-character product code (ASIN) in the link")
    return ParsedInput(raw, "asin", asin=asin)


def review_page_url(cfg: Config, asin: str, page: int) -> str:
    return (
        f"https://{cfg.marketplace_domain}/portal/customer-reviews/{asin}/"
        f"?ie=UTF8&reviewerType={cfg.reviewer_type}&sortBy={cfg.sort_by}"
        )