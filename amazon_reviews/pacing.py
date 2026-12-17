"""Human-like pacing and hourly/daily page budgets.  
Pauses are tied to how much work was done: a product that cost one page load (for example one  
with no reviews in your date range) gets a short pause; a product that needed many "Show more"  
clicks gets a longer one. The hourly and daily page budgets still apply on top.  
"""  
from __future__ import annotations  
import logging  
import random  
import time  
from .config import Config  
from .storage import Storage  
log = logging.getLogger(__name__)  
class DailyLimitReached(Exception):  
    pass  
class Pacer:  
    def __init__(self, cfg: Config, storage: Storage, sleep=time.sleep, rng=random, now=time.time, diagnostics=None):
        self.cfg, self.storage = cfg, storage  
        self._sleep, self._rng, self._now = sleep, rng, now  
        self.diagnostics = diagnostics
    def sleep(self, seconds: float, why: str = "") -> None:  
        if seconds <= 0:  
            return  
        if seconds >= 20:  
            log.info("Pausing %.0fs %s", seconds, why)  
        if self.diagnostics is not None:
            self.diagnostics.event("pause", seconds=round(seconds, 2),
                                   reason_code=("hourly_budget" if "hourly" in why else
                                                "batch" if "batch" in why else
                                                "product" if "product" in why else
                                                "long_break" if "long" in why else
                                                "page" if "page" in why or "tab" in why else
                                                "other"))
        self._sleep(seconds)  
    def wait_for_budget(self) -> None:  
        """Call before every page request."""  
        c = self.cfg
        while True:
            now = self._now()
            if c.max_pages_per_day and self.storage.pages_since(86400, now) >= c.max_pages_per_day:
                if self.diagnostics is not None:
                    self.diagnostics.event("daily_limit", pages=self.storage.pages_since(86400, now),
                                           limit=c.max_pages_per_day)
                raise DailyLimitReached(
                    f"Daily budget of {c.max_pages_per_day} pages reached. Run again later; progress is saved."
                )
            if not c.max_pages_per_hour or self.storage.pages_since(3600, now) < c.max_pages_per_hour:
                return
            oldest = self.storage.oldest_page_since(3600, now)
            wait = max(1.0, (oldest if oldest is not None else now) + 3600 - now + 1)
            log.info("Hourly budget of %d pages reached.", c.max_pages_per_hour)
            if self.diagnostics is not None:
                self.diagnostics.event("hourly_limit", pages=self.storage.pages_since(3600, now),
                                       limit=c.max_pages_per_hour, wait_s=round(wait))
            self.sleep(wait, "(waiting for the hourly budget to free up)")
    def page_pause(self, pages_done_in_product: int) -> None:  
        c = self.cfg  
        delay = self._rng.uniform(c.page_delay_min, c.page_delay_max)  
        if c.long_break_every_pages and pages_done_in_product % c.long_break_every_pages == 0:  
            delay += self._rng.uniform(c.long_break_min, c.long_break_max)  
        self.sleep(delay, "(page pacing)")  
    def product_pause(self, pages_used: int | None = None) -> None:  
        """Pause between two products. pages_used = page loads / clicks the product just cost.  
        product_delay_min..max is the pause after a product that cost ONE page. Each extra page adds  
        product_delay_per_page seconds, up to product_delay_cap. With product_delay_per_page = 0  
        (or pages_used = None) every product gets the same flat random pause, as before.  
        """  
        c = self.cfg  
        pause = self._rng.uniform(c.product_delay_min, c.product_delay_max)  
        if pages_used is not None and c.product_delay_per_page > 0:  
            pause += c.product_delay_per_page * max(0, pages_used - 1)  
            if c.product_delay_cap > 0:  
                pause = min(pause, max(c.product_delay_cap, c.product_delay_max))  
        self.sleep(pause, "(between products)")  
    def batch_pause(self, pages_in_batch: int | None = None) -> int:  
        """Seconds to hold between two batches. A fresh value every time.  
        batch_pause_minutes..batch_pause_max_minutes is the FULL hold (max 0 = always the minimum).  
        If batch_pause_full_pages > 0 the hold shrinks in proportion to the pages the batch used,  
        so a batch of light products does not earn a full 10-minute rest.  
        """  
        c = self.cfg  
        lo = max(0, int(c.batch_pause_minutes)) * 60  
        hi = max(lo, int(c.batch_pause_max_minutes) * 60)  
        seconds = self._rng.uniform(lo, hi) if hi > lo else float(lo)  
        full = int(c.batch_pause_full_pages)  
        if pages_in_batch is not None and full > 0:  
            seconds *= min(1.0, max(0, pages_in_batch) / full)  
        return int(seconds)