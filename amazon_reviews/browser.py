"""Playwright wrapper: one persistent, logged-in browser profile on YOUR machine.  
You sign in manually (including OTP). The password is never typed or stored by  
this program; the session cookies stay in the local profile folder.  
"""  
from __future__ import annotations  
import logging  
import time  
from .config import Config  
from .parser import detect_state  
from .urls import asin_from_url  
log = logging.getLogger(__name__)  
class AmazonSession:  
    def __init__(self, cfg: Config):  
        self.cfg = cfg  
        self._pw = None  
        self.ctx = None  
        self.page = None  
        self.last_html = ""  
        self.stop_event = None  
        self.diagnostics = None  # supplied by Job for scrape runs only
        self._request_started = {}
        self._tab_names = {}
    def __enter__(self) -> "AmazonSession":  
        from playwright.sync_api import sync_playwright  
        self._pw = sync_playwright().start()  
        self._attached = bool(self.cfg.cdp_url)  
        if self._attached:  
            try:  
                browser = self._pw.chromium.connect_over_cdp(self.cfg.cdp_url)  
            except Exception as e:  
                self._pw.stop()  
                raise RuntimeError(  
                    f"Could not connect to Chrome at {self.cfg.cdp_url}. "  
                    "Start it with start_chrome.bat first and keep it open."  
                ) from e  
            self.ctx = browser.contexts[0] if browser.contexts else browser.new_context()  
            self.page = self.ctx.new_page()          # its own tab; your other tabs are left alone  
        else:  
            self.ctx = self._pw.chromium.launch_persistent_context(  
                user_data_dir=self.cfg.profile_dir,  
                headless=self.cfg.headless,  
                channel=self.cfg.browser_channel or None,  
                locale="en-IN",  
                timezone_id="Asia/Kolkata",  
                viewport={"width": 1280, "height": 900},  
            )  
            self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()  
        self._observe(self.page, "main")
        return self  
    def _observe(self, tab, name):
        self._tab_names[id(tab)] = name
        diag = self.diagnostics
        if diag is not None:
            tab.on("response", lambda response: diag.response(response, tab=name))
            tab.on("requestfailed", lambda request: diag.request_failed(request, tab=name))
    def attach_diagnostics(self, diagnostics):
        """Install observers after the context manager opened the first tab."""
        self.diagnostics = diagnostics
        if diagnostics is not None and self.page is not None:
            self._observe(self.page, "main")
    def _tab_name(self, tab):
        return self._tab_names.get(id(tab), "main")
    def _navigation_error(self, tab, phase, exc):
        if self.diagnostics is not None:
            self.diagnostics.event("browser_error", tab=self._tab_name(tab),
                                   phase=phase, exception_type=type(exc).__name__)
    def __exit__(self, *exc) -> None:  
        try:  
            for tab in list(getattr(self, "_extra_tabs", [])):
                try:
                    tab.close()
                except Exception:
                    pass
            if self._attached:  
                try:  
                    self.page.close()                # close only our tab, never your Chrome  
                except Exception:  
                    pass  
            elif self.ctx:  
                self.ctx.close()  
        finally:  
            if self._pw:  
                self._pw.stop()  
    def fetch(self, url: str) -> tuple[str, str]:  
        """Open a page and return (html, final_url)."""  
        from playwright.sync_api import TimeoutError as PWTimeout  
        try:
            self.page.goto(url, wait_until="domcontentloaded", timeout=45_000)
        except Exception as exc:
            self._navigation_error(self.page, "navigate", exc)
            raise
        try:  
            self.page.wait_for_selector(  
                '[data-hook="review"], li[id^="customer_review-"], form[action*="validateCaptcha"], #ap_email, #ap_password',  
                timeout=10_000,  
            )  
        except PWTimeout:  
            pass  
        self.last_html = self.page.content()  
        return self.last_html, self.page.url  
    def open_tab(self):
        """Create a separate tab in the same logged-in browser context."""
        tab = self.ctx.new_page()
        if not hasattr(self, "_extra_tabs"):
            self._extra_tabs = []
        self._extra_tabs.append(tab)
        self._observe(tab, f"tab-{len(self._extra_tabs)}")
        return tab
    def close_tab(self, tab):
        try:
            tab.close()
        finally:
            self._tab_names.pop(id(tab), None)
            self._request_started.pop(id(tab), None)
            self._extra_tabs.remove(tab)
    def start_fetch(self, tab, url):
        # Start navigation without waiting for every review card to render.
        self._request_started[id(tab)] = time.monotonic()
        try:
            tab.goto(url, wait_until="commit", timeout=45_000)
        except Exception as exc:
            self._navigation_error(tab, "navigate", exc)
            raise
    def finish_fetch(self, tab):
        from playwright.sync_api import TimeoutError as PWTimeout
        try:
            tab.wait_for_load_state("domcontentloaded", timeout=45_000)
            tab.wait_for_selector(
                '[data-hook="review"], li[id^="customer_review-"], form[action*="validateCaptcha"], #ap_email, #ap_password',
                timeout=10_000)
        except PWTimeout:
            pass
        html, url = tab.content(), tab.url
        if self.diagnostics is not None:
            started = self._request_started.pop(id(tab), time.monotonic())
            self.diagnostics.event("navigation_complete", tab=self._tab_name(tab),
                                   duration_ms=round((time.monotonic() - started) * 1000))
        return html, url
    def tab_reviews(self, tab):
        return tab.eval_on_selector_all(
            '[data-hook="review"], li[id^="customer_review-"]',
            "els => els.map(e => e.outerHTML)")
    def tab_more_available(self, tab):
        btn = tab.locator('a[data-hook="show-more-button"], button[data-testid="arp-load-more-reviews"]')
        return bool(btn.count() and btn.first.get_attribute("aria-disabled") != "true" and btn.first.is_enabled())
    def start_more(self, tab):
        """Click and return before waiting for card growth (other tabs can work)."""
        btn = tab.locator('a[data-hook="show-more-button"], button[data-testid="arp-load-more-reviews"]')
        cards = tab.locator('[data-hook="review"], li[id^="customer_review-"]')
        before = cards.count()
        ids = cards.evaluate_all("els => els.map(e=>e.id).join('|')")
        btn.first.scroll_into_view_if_needed(timeout=5000)
        try:
            btn.first.click(timeout=8000)
        except Exception as exc:
            self._navigation_error(tab, "load_more_click", exc)
            raise
        self._request_started[id(tab)] = time.monotonic()
        return before, ids
    def finish_more(self, tab, token):
        from playwright.sync_api import TimeoutError as PWTimeout
        try:
            tab.wait_for_function(
                """({n,ids}) => { const cards = [...document.querySelectorAll(
                  '[data-hook="review"], li[id^="customer_review-"]')];
                  return cards.length > n || cards.map(e=>e.id).join('|') !== ids; }""",
                arg={"n": token[0], "ids": token[1]}, timeout=15000)
        except PWTimeout:
            if self.diagnostics is not None:
                started = self._request_started.pop(id(tab), time.monotonic())
                self.diagnostics.event("load_more_result", tab=self._tab_name(tab),
                                       outcome="no_growth", duration_ms=round((time.monotonic() - started) * 1000))
            return "no_growth"
        if self.diagnostics is not None:
            started = self._request_started.pop(id(tab), time.monotonic())
            self.diagnostics.event("load_more_result", tab=self._tab_name(tab), outcome="clicked",
                                   duration_ms=round((time.monotonic() - started) * 1000))
        return "clicked"
    def tab_snapshot(self, tab):
        return tab.content(), tab.url
    def tab_wait_for_human(self, tab, reason):
        old_page = self.page
        try:
            self.page = tab
            return self.wait_for_human(reason)
        finally:
            self.page = old_page
    def resolve_short(self, url: str) -> str:  
        """Follow an amzn.in short link and return the ASIN found in the final URL ('' if none)."""  
        self.page.goto(url, wait_until="domcontentloaded", timeout=45_000)  
        return asin_from_url(self.page.url)  
    def wait_for_human(self, reason: str) -> bool:  
        """Wait while the user solves a CAPTCHA / OTP / sign-in in the open window."""  
        if self.cfg.headless:  
            log.error("%s page shown but the browser is headless. Set headless = false.", reason)  
            return False  
        log.warning(  
            ">>> Amazon asked for '%s'. Please complete it in the browser window. "  
            "Waiting up to %d minutes...", reason, self.cfg.captcha_wait_minutes,  
        )  
        deadline = time.time() + self.cfg.captcha_wait_minutes * 60  
        while time.time() < deadline:  
            if self.stop_event is not None and self.stop_event.is_set():  
                return False  
            time.sleep(3)  
            try:  
                if detect_state(self.page.content(), self.page.url) == "ok":  
                    return True  
            except Exception:       # page mid-navigation  
                continue  
        return False  
    def open_home(self) -> None:  
        self.page.goto(f"https://{self.cfg.marketplace_domain}/", wait_until="domcontentloaded")  
    def read_greeting(self) -> str:  
        """Return the 'Hello, <name>' text from the header ('' if not readable)."""  
        self.open_home()  
        try:  
            return self.page.inner_text("#nav-link-accountList-nav-line-1", timeout=5000).strip()  
        except Exception:  
            return ""  
    def interactive_login(self) -> str:  
        self.open_home()  
        print("\\nSign in to Amazon.in in the browser window (password / OTP yourself).")  
        input("When you can see your name at the top of the page, press Enter here... ")  
        return self.read_greeting()      
    def review_count(self) -> int:  
        return self.page.locator('[data-hook="review"], li[id^="customer_review-"]').count()  
    def reviews_html_from(self, start: int) -> list[str]:  
        """All current review blocks from index start (0 for replacement-style pages)."""  
        return self.page.eval_on_selector_all(  
            '[data-hook="review"], li[id^="customer_review-"]',  
            "(els, s) => els.slice(s).map(e => e.outerHTML)", start)  
    def snapshot(self) -> tuple[str, str]:  
        self.last_html = self.page.content()  
        return self.last_html, self.page.url  
    def show_more(self) -> str:  
        """Click either portal's load-more control; await new or changed cards."""  
        btn = self.page.locator('a[data-hook="show-more-button"], button[data-testid="arp-load-more-reviews"]')  
        if btn.count() == 0:  
            return "no_button"  
        if btn.first.get_attribute("aria-disabled") == "true" or not btn.first.is_enabled():  
            return "no_button"  
        before = self.review_count()  
        before_ids = self.page.locator('[data-hook="review"], li[id^="customer_review-"]').evaluate_all(  
            "els => els.map(e => e.id).join('|')")  
        try:  
            btn.first.scroll_into_view_if_needed(timeout=5000)  
            btn.first.click(timeout=8000)  
            self.page.wait_for_function(  
                """({n,ids}) => { const cards = [...document.querySelectorAll(  
                  '[data-hook="review"], li[id^="customer_review-"]')];  
                  return cards.length > n || cards.map(e=>e.id).join('|') !== ids; }""",  
                arg={"n": before, "ids": before_ids}, timeout=15000)  
        except Exception:  
            return "no_growth"  
        return "clicked"