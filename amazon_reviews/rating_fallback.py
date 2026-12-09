"""Read the product's own rating from an Amazon.in reviews page when the older markup is not there.  (NEW FILE)

Why: parse_review_page() reads the average rating from  [data-hook="rating-out-of-text"]  and the totals from the text
"N total ratings, M with reviews". The reviews page Amazon.in serves now has neither. On the three products you checked
(B0HKNPPJ9V, B0H5RF2HHT, B0H4V3W93D) the page instead carries

    <span class="aui-primitive ..." aria-label="4.2 out of 5 stars, 3,483 ratings">     <- the product's own rating
    <div data-hook="cr-filter-info-review-rating-count">784 customer reviews</div>      <- written reviews

and the product page showed the same rating and count for each of them. So:

    average rating  = X in "X out of 5 stars, N ratings" on the product's own element
    total ratings   = N in the same label
    total reviews   = N in "N customer reviews"

fill_product_rating() only FILLS a value that is still empty. It never replaces one the older markup already gave, so
pages that still use the old layout behave exactly as before.

Safeguards (a wrong rating is worse than a blank):
  * labels on <a> links are skipped: those are other products (recommendations, ads), and they can come first;
  * labels inside a review block are skipped;
  * the rating must be between 1 and 5;
  * if the page also says how many written reviews there are and that is MORE than the rating count, the label is not
    trusted (every written review is also a rating), and the rating and count stay blank.
"""
from __future__ import annotations

import re

_LABEL = re.compile(r"(\d(?:[.,]\d)?)\s+out of\s+5\s+stars?,\s*([\d,]+)\s+(?:global\s+)?ratings?", re.I)
_CUSTOMER_REVIEWS = re.compile(r"([\d,]+)\s+customer\s+reviews?", re.I)


def _to_int(text):
    return int(str(text).replace(",", "")) if text not in (None, "") else None


def rating_from_labels(soup):
    """(average rating, total ratings) from the page's own aria-label, or (None, None)."""
    for el in soup.find_all(attrs={"aria-label": True}):
        if el.name == "a":                                           # links to other products
            continue
        if el.find_parent(attrs={"data-hook": "review"}) is not None:   # a review's own stars
            continue
        m = _LABEL.search(el.get("aria-label") or "")
        if not m:
            continue
        avg = float(m.group(1).replace(",", "."))
        if 1.0 <= avg <= 5.0:
            return avg, _to_int(m.group(2))
    return None, None


def reviews_from_filter_text(soup):
    """Number of written reviews from "N customer reviews" (or "1 customer review"), or None."""
    el = soup.select_one('[data-hook="cr-filter-info-review-rating-count"]')
    if el is None:
        return None
    m = _CUSTOMER_REVIEWS.search(el.get_text(" ", strip=True))
    return _to_int(m.group(1)) if m else None


def fill_product_rating(soup, product):
    """Fill the empty avg_rating / total_ratings / total_reviews of `product` (a ProductInfo). Returns the names filled."""
    filled = []
    if product.total_reviews is None:
        n = reviews_from_filter_text(soup)
        if n is not None:
            product.total_reviews = n
            filled.append("total_reviews")
    if product.avg_rating is None or product.total_ratings is None:
        avg, total = rating_from_labels(soup)
        reviews = product.total_reviews
        if avg is not None and total is not None and reviews is not None and total < reviews:
            avg = total = None                                       # the label does not describe this product: leave blank
        if product.avg_rating is None and avg is not None:
            product.avg_rating = avg
            filled.append("avg_rating")
        if product.total_ratings is None and total is not None:
            product.total_ratings = total
            filled.append("total_ratings")
    return filled
