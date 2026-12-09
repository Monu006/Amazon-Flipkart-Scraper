import json, re, sys
from playwright.sync_api import sync_playwright

ASIN = sys.argv[1] if len(sys.argv) > 1 else "B09BL1CLYF"
URL = f"https://www.amazon.in/portal/customer-reviews/{ASIN}/?sortBy=recent"

JS = r"""
() => {
  const desc = e => ({tag: e.tagName, id: e.id,
      cls: (e.className && e.className.toString().slice(0, 120)) || '',
      data: [...e.attributes].filter(a => a.name.startsWith('data-')).map(a => a.name + '=' + a.value.slice(0, 40))});
  const dates = [...document.querySelectorAll('body *')].filter(e =>
      e.children.length === 0 && /^Reviewed in .+ on .+/.test((e.textContent || '').trim()));
  const cnt = n => dates.filter(x => n.contains(x)).length;
  const boxes = dates.map(e => { let c = e; while (c.parentElement && cnt(c.parentElement) === 1) c = c.parentElement; return c; });
  const btn = [...document.querySelectorAll('button, a, span, input')]
      .find(b => /show \d+ more reviews/i.test((b.textContent || b.value || '').trim()));
  const path = []; let c = dates[0]; for (let i = 0; i < 6 && c; i++) { path.push(desc(c)); c = c.parentElement; }
  return {url: location.href, title: document.title, date_nodes: dates.length,
          review_boxes: new Set(boxes).size,
          first_box: boxes[0] ? {info: desc(boxes[0]), html: boxes[0].outerHTML.slice(0, 7000)} : null,
          date_node_path: dates[0] ? path : null,
          more_button: btn ? {info: desc(btn), html: btn.outerHTML.slice(0, 800)} : null};
}
"""

with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
    page = browser.contexts[0].new_page()
    page.goto(URL, wait_until="domcontentloaded")
    page.wait_for_timeout(6000)
    before = page.evaluate(JS)
    after = None
    try:
        page.get_by_text(re.compile(r"Show \d+ more reviews", re.I)).first.click(timeout=5000)
        page.wait_for_timeout(5000)
        after = page.evaluate(JS)
    except Exception as e:
        after = {"click_error": str(e)[:300]}
    page.close()

report = {"before_click": before, "after_click": after}
json.dump(report, open("portal_inspect.json", "w", encoding="utf-8"), indent=1)
print("final URL:", before["url"])
print("reviews before click:", before["review_boxes"], "| after click:", (after or {}).get("review_boxes"))
print("button found:", bool(before["more_button"]))
print("Saved portal_inspect.json")
