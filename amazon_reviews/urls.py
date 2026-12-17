"""Turn whatever the user pastes (full URL, short link, bare ASIN) into an ASIN."""  
from __future__ import annotations  
import re  
from dataclasses import dataclass  
from urllib.parse import urlencode, urlparse  
from .config import Config  
_ASIN = re.compile(r"^[A-Z0-9]{10}$", re.I)  
_PATH = re.compile(  
        r"/(?:dp|gp/product|product-reviews|portal/customer-reviews|gp/aw/d|gp/aw/cr|exec/obidos/ASIN|d)/([A-Z0-9]{10})(?:[/?#]|$)",  
)  
_SHORT_HOSTS = {"amzn.in", "amzn.to", "a.co", "amzn.eu"}  
STAR_SLICES = ("five_star", "four_star", "three_star", "two_star", "one_star")  
def parse_star_slices(value: str) -> tuple[str, ...]:  
    names = [v.strip().lower() for v in value.split(",") if v.strip()]  
    if not names or any(n not in STAR_SLICES for n in names):  
        raise ValueError("star_slices must contain one or more of: " + ", ".join(STAR_SLICES))  
    return tuple(dict.fromkeys(names))  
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
def review_page_url(cfg: Config, asin: str, page: int, *, star: str = "",  
                    media_type: str = "all_contents", reviewer_type: str | None = None,  
                    sort_by: str | None = None) -> str:  
    """Build one filtered portal list. UI 'Load more' handles subsequent pages.  
    pageNumber is retained for URL-based diagnostic/compatibility purposes;  
    the scraper normally requests page 1 and uses the in-page button thereafter.  
    """  
    params = {"ie": "UTF8", "reviewerType": reviewer_type or cfg.reviewer_type,  
              "sortBy": sort_by or cfg.sort_by, "mediaType": media_type}  
    if star:  
        if star not in STAR_SLICES:  
            raise ValueError(f"Unsupported filterByStar: {star}")  
        params["filterByStar"] = star  
    if page > 1:  
        params["pageNumber"] = page  
    return f"https://{cfg.marketplace_domain}/portal/customer-reviews/{asin}/?{urlencode(params)}"