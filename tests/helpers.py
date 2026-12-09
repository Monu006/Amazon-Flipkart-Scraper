"""Synthetic Amazon.in-style pages for offline tests (NOT real Amazon HTML)."""
from __future__ import annotations


def review_html(rid, stars="5.0", title="Great", body="Nice product", date="Reviewed in India on 12 March 2025",
                user="Asha", verified=True, helpful="12 people found this helpful", variant="Colour: Blue"):
    return f"""
<div id="{rid}" data-hook="review" class="a-section review aok-relative">
  <div class="a-profile-content"><span class="a-profile-name">{user}</span></div>
  <a data-hook="review-title"><i data-hook="review-star-rating" class="a-icon"><span class="a-icon-alt">{stars} out of 5 stars</span></i>
     <span>{title}</span></a>
  <span data-hook="review-date">{date}</span>
  <a data-hook="format-strip">{variant}</a>
  {'<span data-hook="avp-badge">Verified Purchase</span>' if verified else ''}
  <span data-hook="review-body"><span>{body}<br>second line</span></span>
  <span data-hook="helpful-vote-statement">{helpful}</span>
</div>"""


def page_html(reviews_html, has_next=True, header=True):
    head = """
<a data-hook="product-link">Dabur Honey 500g</a>
<span data-hook="rating-out-of-text">4.3 out of 5</span>
<div data-hook="cr-filter-info-review-rating-count">12,345 total ratings, 2,345 with reviews</div>""" if header else ""
    nxt = '<li class="a-last"><a href="#">Next page</a></li>' if has_next else '<li class="a-disabled a-last">Next page</li>'
    return f"<html><body>{head}<div id='cm_cr-review_list'>{''.join(reviews_html)}</div><ul class='a-pagination'>{nxt}</ul></body></html>"


CAPTCHA = "<html><body><form action='/errors/validateCaptcha'>Enter the characters you see below</form></body></html>"
SIGNIN = "<html><body>Sign in</body></html>"


class FakeSession:
    """Serves pre-built pages by page number; records calls."""

    def __init__(self, pages: dict, script=None):
        self.pages, self.script = pages, list(script or [])
        self.calls = []
        self.human_calls = 0
        self.last_html = ""

    def fetch(self, url):
        self.calls.append(url)
        if self.script:
            html, final = self.script.pop(0)
            self.last_html = html
            return html, final
        n = int(url.split("pageNumber=")[1])
        self.last_html = self.pages.get(n, page_html([], has_next=False))
        return self.last_html, url

    def wait_for_human(self, reason):
        self.human_calls += 1
        return True

    def resolve_short(self, url):
        return "B0SHORT123"
