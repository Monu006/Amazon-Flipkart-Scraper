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
        return self

    def __exit__(self, *exc) -> None:
        try:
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

        self.page.goto(url, wait_until="domcontentloaded", timeout=45_000)
        try:
            self.page.wait_for_selector(
                '[data-hook="review"], form[action*="validateCaptcha"], #ap_email, #ap_password',
                timeout=10_000,
            )
        except PWTimeout:
            pass
        self.last_html = self.page.content()
        return self.last_html, self.page.url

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
        print("\nSign in to Amazon.in in the browser window (password / OTP yourself).")
        input("When you can see your name at the top of the page, press Enter here... ")
        return self.read_greeting()
    
    def review_count(self) -> int:
        return self.page.locator('[data-hook="review"]').count()

    def reviews_html_from(self, start: int) -> list[str]:
        """HTML of the review blocks that appeared after the first `start` blocks."""
        return self.page.eval_on_selector_all(
            '[data-hook="review"]', "(els, s) => els.slice(s).map(e => e.outerHTML)", start)

    def snapshot(self) -> tuple[str, str]:
        self.last_html = self.page.content()
        return self.last_html, self.page.url

    def show_more(self) -> str:
        """Click 'Show N more reviews'. Returns 'clicked', 'no_button' or 'no_growth'."""
        btn = self.page.locator('a[data-hook="show-more-button"]')
        if btn.count() == 0:
            return "no_button"
        before = self.review_count()
        try:
            btn.first.scroll_into_view_if_needed(timeout=5000)
            btn.first.click(timeout=8000)
            self.page.wait_for_function(
                "n => document.querySelectorAll('[data-hook=\"review\"]').length > n",
                arg=before, timeout=15000)
        except Exception:
            return "no_growth"
        return "clicked"