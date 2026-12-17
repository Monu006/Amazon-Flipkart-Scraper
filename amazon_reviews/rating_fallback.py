"""Fall back to the product's own accessible rating label, never review-card ratings."""
import re
_LABEL = re.compile(r"(\d(?:[.,]\d)?)\s+out of\s+5\s+stars?,\s*([\d,]+)\s+ratings?", re.I)
_CUSTOMER_REVIEWS = re.compile(r"([\d,]+)\s+customer\s+reviews?", re.I)
def rating_from_labels(soup):
    for el in soup.find_all(attrs={"aria-label": True}):
        if el.name == "a" or el.find_parent(attrs={"data-hook": "review"}) is not None or el.find_parent("li", id=re.compile(r"^customer_review-")) is not None:
            continue
        m = _LABEL.search(el.get("aria-label") or "")
        if m and 1 <= float(m.group(1).replace(",", ".")) <= 5:
            return float(m.group(1).replace(",", ".")), int(m.group(2).replace(",", ""))
    return None, None
def reviews_from_filter_text(soup):
    el = soup.select_one('[data-hook="cr-filter-info-review-rating-count"]')
    if el:
        match = _CUSTOMER_REVIEWS.search(el.get_text(" ", strip=True))
        if match:
            return int(match.group(1).replace(",", ""))
    return None
def fill_product_rating(soup, product):
    filled = []
    if product.total_reviews is None:
        n = reviews_from_filter_text(soup)
        if n is not None:
            product.total_reviews = n
            filled.append("total_reviews")
    if product.avg_rating is None or product.total_ratings is None:
        avg, total = rating_from_labels(soup)
        if product.total_reviews is not None and total is not None and total < product.total_reviews:
            avg = total = None
        if product.avg_rating is None and avg is not None:
            product.avg_rating = avg
            filled.append("avg_rating")
        if product.total_ratings is None and total is not None:
            product.total_ratings = total
            filled.append("total_ratings")
    return filled
