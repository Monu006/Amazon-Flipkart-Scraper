"""Interleaved star tabs, driven entirely from ONE Playwright sync thread.

Browser calls are never made from a Python worker thread. Navigations and AJAX
loads are started on different pages before waiting for them to complete, so
requests can overlap while SQLite writes and budget reservations stay serialized.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from .parser import detect_state, parse_review_page
from .urls import review_page_url
from .scraper import BlockedError, ProductNotFound

log = logging.getLogger(__name__)
_STARS = {"five_star": 5, "four_star": 4, "three_star": 3, "two_star": 2, "one_star": 1}

@dataclass
class SliceTask:
    star: str
    variant: str = "base"
    tab: object = None
    phase: str = "new"              # new, fetch_pending, read, more_pending, done
    token: object = None
    pages: int = 0
    added: int = 0
    seen: set[str] = field(default_factory=set)
    product_info: object = None
    known_complete: bool = False
    previously_capped: bool = False
    key: str = ""
    scope: str = ""
    reviewer: str = ""
    media: str = ""
    sort: str = ""
    reason: str = ""
    capped: bool = False
    misses: int = 0
    interventions: int = 0

class ParallelStars:
    def __init__(self, scraper):
        self.s = scraper
        self.cfg = scraper.cfg
        self.st = scraper.storage
        self.sess = scraper.session
        self.pacer = scraper.pacer
        self.pending: list[SliceTask] = []
        self.active: list[SliceTask] = []
        self.done: list[SliceTask] = []
        self.tabs: list[object] = []
        self.asin = self.raw = ""
        self.ranged = bool(scraper._date_from or scraper._date_to)
        self.stop_due_to_cap = False

    def scrape(self, asin: str, raw: str, stars: tuple[str, ...]):
        self.asin, self.raw = asin, raw
        self.pending = [self._make(star, "base") for star in stars]
        limit = min(self.cfg.parallel_tabs, len(stars))
        log.info("%s: %d parallel tabs for %d selected stars (one Playwright thread, shared budgets)",
                 asin, limit, len(stars))
        try:
            while self.pending or self.active:
                self.s._check_stop()
                # The cap check is global; a tab is not permitted to start an
                # additional request once another tab used the last allowance.
                if self.s._product_limit_reached(asin):
                    self.stop_due_to_cap = True
                    break
                while self.pending and len(self.active) < limit:
                    task = self.pending.pop(0)
                    task.tab = self.sess.open_tab()
                    tab_name = self.sess._tab_name(task.tab) if hasattr(self.sess, "_tab_name") else task.star
                    self.s._diagnostic("tab_assigned", asin=self.asin, slice=task.key, tab=tab_name)
                    self.tabs.append(task.tab)
                    self.active.append(task)
                # Stage ALL outstanding first loads, then collect them. Browser
                # I/O is interleaved rather than thread-unsafe Playwright calls.
                launched = False
                for task in list(self.active):
                    if task.phase == "new":
                        self._start_fetch(task)
                        launched = True
                        if self.s._product_limit_reached(asin):
                            break
                for task in list(self.active):
                    if task.phase == "fetch_pending":
                        self._finish_fetch(task)
                for task in list(self.active):
                    if task.phase == "read":
                        self._consume(task)
                # Issue the next wave of clicks across different tabs before
                # waiting on any of the AJAX responses.
                for task in list(self.active):
                    if task.phase == "ready_more" and not self.s._product_limit_reached(asin):
                        self._start_more(task)
                        launched = True
                for task in list(self.active):
                    if task.phase == "more_pending":
                        self._finish_more(task)
                for task in list(self.active):
                    if task.phase == "done":
                        self._finish_task(task)
                if self.s._product_limit_reached(asin):
                    self.stop_due_to_cap = True
                    break
                if not launched and not self.active and not self.pending:
                    break
            if self.stop_due_to_cap:
                for task in self.active:
                    self._save_progress(task, False)
        finally:
            for tab in self.tabs:
                try:
                    self.sess.close_tab(tab)
                except Exception:
                    log.exception("Closing a star tab failed")
        results = self.done + self.active
        msg = "; ".join(f"{t.star}/{t.variant}: {t.reason or 'Partial (resume available)'}" for t in results)
        if self.stop_due_to_cap:
            msg += "; Product-level page/review cap reached (resume available)"
        return sum(t.added for t in results), self.s._product_pages, "ok", msg

    def _make(self, star, variant):
        cfg = self.cfg
        t = SliceTask(star=star, variant=variant)
        t.reviewer = "avp_only_reviews" if variant == "verified" else cfg.reviewer_type
        t.media = "media_reviews_only" if variant == "media" else "all_contents"
        t.sort = "helpful" if variant == "helpful" else cfg.sort_by
        t.key = f"{star}|{variant}|{t.reviewer}|{t.media}|{t.sort}"
        t.scope = f"{cfg.marketplace_domain}|{cfg.date_from}|{cfg.date_to}"
        prog = self.st.get_slice_progress(self.asin, t.key, t.scope)
        t.known_complete = bool(prog and prog.complete and not self.ranged and t.sort == "recent")
        t.previously_capped = self.st.count_slice_reviews(self.asin, t.key, t.scope) >= cfg.slice_cap_threshold
        self.s._emit("slice_start", asin=self.asin, slice=t.key, last_page=prog.last_page if prog else 0)
        log.info("%s slice %s (checkpoint %s)", self.asin, t.key, prog.last_page if prog else "new")
        return t

    def _reserve(self, task):
        """Budget check + durable reservation BEFORE any navigation/click.

        This is serialized for all tabs, so even concurrent in-flight requests
        cannot bypass hourly/daily or product-level page caps.
        """
        self.s._check_stop()
        if self.s._product_limit_reached(self.asin):
            return False
        self.pacer.wait_for_budget()
        self.s._check_stop()
        # Recheck both windows: hourly wait may have crossed a daily boundary.
        if self.cfg.max_pages_per_day and self.st.pages_since(86400) >= self.cfg.max_pages_per_day:
            from .pacing import DailyLimitReached
            raise DailyLimitReached("Daily page budget reached; slice checkpoints saved")
        self.st.record_page()
        task.pages += 1
        self.s._product_pages += 1
        self.s._diagnostic("page_reserved", asin=self.asin, slice=task.key,
                           page=task.pages, product_pages=self.s._product_pages,
                           hour_pages=self.st.pages_since(3600), day_pages=self.st.pages_since(86400))
        # One shared request clock across all star tabs.
        import time
        self._last_request_at = time.monotonic()
        self._save_progress(task, False)
        return True

    def _pace(self):
        # Global pacing, not five independent streams: check time since the
        # preceding request regardless of which tab issued it.
        if self.s._product_pages:
            import time
            delay = self.pacer._rng.uniform(self.cfg.page_delay_min, self.cfg.page_delay_max)
            remaining = self._last_request_at + delay - time.monotonic()
            if remaining > 0:
                self.pacer.sleep(remaining, "(shared tab pacing)")
            if (self.cfg.long_break_every_pages and
                    self.s._product_pages % self.cfg.long_break_every_pages == 0):
                self.pacer.sleep(self.pacer._rng.uniform(
                    self.cfg.long_break_min, self.cfg.long_break_max), "(shared long break)")
        self.s._check_stop()

    def _start_fetch(self, task):
        self._pace()
        if not self._reserve(task):
            return
        url = review_page_url(self.cfg, self.asin, 1, star=task.star,
                              media_type=task.media, reviewer_type=task.reviewer, sort_by=task.sort)
        task.phase = "fetch_pending"
        self.sess.start_fetch(task.tab, url)

    def _finish_fetch(self, task):
        html, url = self.sess.finish_fetch(task.tab)
        state = detect_state(html, url)
        self.s._diagnostic_state("navigation", self.asin, task.key, state, html, url, task.pages,
                                 tab=(self.sess._tab_name(task.tab) if hasattr(self.sess, "_tab_name") else task.star))
        if state != "ok":
            self._handle_block(task, state)
            return
        parsed = parse_review_page(html, self.cfg.marketplace_domain)
        task.product_info = parsed.product
        self.st.upsert_product(self.asin, self.raw, parsed.product)
        if parsed.selected_star and parsed.selected_star != task.star:
            self._finish(task, f"Filter mismatch: returned {parsed.selected_star}", False)
            return
        task.matching_reviews = parsed.matching_reviews
        self.st.set_slice_listing(self.asin, task.key, task.scope, parsed.matching_reviews)
        task.phase = "read"

    def _handle_block(self, task, state):
        self.s._consecutive_blocks += 1
        self.s._diagnostic("intervention", asin=self.asin, slice=task.key, state=state,
                           consecutive_blocks=self.s._consecutive_blocks)
        if state == "not_found":
            raise ProductNotFound(f"Amazon.in has no product/review page for {self.asin}")
        if state == "blocked" or self.s._consecutive_blocks > self.cfg.max_consecutive_blocks:
            raise BlockedError(f"Amazon showed '{state}' in {task.star}; all star tabs stopped. Stored reviews retained.")
        if task.interventions >= 2:
            raise BlockedError(f"Repeated '{state}' in {task.star}; all tabs stopped with progress saved.")
        task.interventions += 1
        if not self.sess.tab_wait_for_human(task.tab, state):
            raise BlockedError(f"'{state}' not resolved in {task.star}; all star tabs stopped.")
        self.pacer.sleep(5, "(settling after verification)")
        task.phase = "new"

    def _consume(self, task):
        cfg = self.cfg
        if (self.s._effective_review_cap() and
                self.st.count_reviews(self.asin) >= self.s._effective_review_cap()):
            self._finish(task, "Product review cap", False)
            return
        blocks = self.sess.tab_reviews(task.tab)
        batch = parse_review_page("<ul>" + "".join(blocks) + "</ul>", cfg.marketplace_domain).reviews
        if any(r.rating is not None and round(r.rating) != _STARS[task.star] for r in batch):
            self._finish(task, "Amazon did not apply the star filter; slice left partial", False)
            return
        reviews = [r for r in batch if r.review_id not in task.seen]
        task.seen.update(r.review_id for r in reviews)
        if task.pages == 1 and not batch:
            if getattr(task, "matching_reviews", None) == 0:
                self._finish(task, "No matching reviews", True)
            else:
                from pathlib import Path
                out = Path(cfg.debug_dir)
                out.mkdir(parents=True, exist_ok=True)
                path = out / f"{self.asin}_{task.star}_{task.variant}_page1.html"
                path.write_text(self.sess.tab_snapshot(task.tab)[0], encoding="utf-8")
                self._finish(task, "No parseable reviews (slice left partial)", False)
            return
        if not reviews:
            task.misses += 1
            if task.misses >= 3:
                self._finish(task, "No new review cards after 3 loads (partial)", False)
                return
        else:
            task.misses = 0
        dated = [r.review_date for r in reviews if r.review_date]
        stop_date = bool(self.s._date_from and dated and max(dated) < self.s._date_from and task.sort == "recent")
        if self.ranged:
            reviews = [r for r in reviews if self.s._in_range(r.review_date)]
        truncated = False
        cap = self.s._effective_review_cap()
        if cap:
            remaining = max(0, cap - self.st.count_reviews(self.asin))
            # Globally known reviews do not consume the review cap. Keep new
            # IDs to the remaining allowance while still tracking membership.
            new_ids = {r.review_id for r in reviews if not self.st.db.execute(
                "SELECT 1 FROM reviews WHERE asin=? AND review_id=?",
                (self.asin, r.review_id)).fetchone()}
            if len(new_ids) > remaining:
                allowed = {r.review_id for r in reviews if r.review_id in new_ids}
                allowed = set([r.review_id for r in reviews if r.review_id in allowed][:remaining])
                reviews = [r for r in reviews if r.review_id in allowed or r.review_id not in new_ids]
                truncated = True
        added, known = self.st.insert_slice_reviews(self.asin, task.key, task.scope, reviews)
        task.added += added
        self.s._consecutive_blocks = 0
        log.info("%s %s/%s load %d: %d unique seen, %d new globally, %d known in slice",
                 self.asin, task.star, task.variant, task.pages, len(reviews), added, known)
        self.s._emit("page", asin=self.asin, slice=task.key, page=task.pages,
                     added=added, known=known, total_for_asin=self.st.count_reviews(self.asin),
                     total_ratings=getattr(task.product_info, "total_ratings", None),
                     total_reviews=getattr(task.product_info, "total_reviews", None))
        self._save_progress(task, False)
        if stop_date:
            self._finish(task, f"Reached date_from {self.s._date_from} (date-range endpoint; full history unverified)", True)
        elif cfg.stop_when_known and task.known_complete and reviews and known == len(reviews):
            task.capped = task.previously_capped
            self._finish(task, "Caught up within this slice", True)
        elif truncated or self.s._product_limit_reached(self.asin):
            self._finish(task, "Product page/review cap", False)
        else:
            task.phase = "ready_more"

    def _start_more(self, task):
        if not self.sess.tab_more_available(task.tab):
            self.s._diagnostic("load_more_unavailable", asin=self.asin, slice=task.key,
                               page=task.pages)
            task.capped = len(task.seen) >= self.cfg.slice_cap_threshold
            self._finish(task,
                         "List cap suspected (~100 cards)" if task.capped else "Reached the end of the reviews",
                         not task.capped)
            return
        self._pace()
        if not self._reserve(task):
            self._finish(task, "Product page/review cap", False)
            return
        try:
            task.token = self.sess.start_more(task.tab)
            task.phase = "more_pending"
        except Exception:
            html, url = self.sess.tab_snapshot(task.tab)
            state = detect_state(html, url)
            if state != "ok":
                self._handle_block(task, state)
            else:
                raise

    def _finish_more(self, task):
        outcome = self.sess.finish_more(task.tab, task.token)
        html, url = self.sess.tab_snapshot(task.tab)
        state = detect_state(html, url)
        self.s._diagnostic_state("load_more", self.asin, task.key, state, html, url, task.pages,
                                 tab=(self.sess._tab_name(task.tab) if hasattr(self.sess, "_tab_name") else task.star))
        if state != "ok":
            self._handle_block(task, state)
            return
        if outcome == "clicked":
            task.phase = "read"
        else:
            task.misses += 1
            if task.misses >= 3:
                self._finish(task, "More reviews did not load after 3 tries", False)
            else:
                self.pacer.sleep(3, "(waiting for more reviews to load)")
                task.phase = "ready_more"

    def _save_progress(self, task, complete):
        if task.pages:
            prior = self.st.get_slice_progress(self.asin, task.key, task.scope)
            # Replaying the first page to resume must not silently clear a
            # previously completed checkpoint before it is actually examined.
            if task.phase != "done" and prior and prior.complete:
                return
            self.st.set_slice_progress(self.asin, task.key, task.scope,
                                       max(task.pages, prior.last_page if prior else 0), complete,
                                       task.reason if task.phase == "done" else "")

    def _finish(self, task, reason, complete):
        task.reason = reason
        task.phase = "done"
        self._save_progress(task, complete)
        self.s._diagnostic("slice_finished", asin=self.asin, slice=task.key,
                           pages=task.pages, added=task.added, complete=bool(complete),
                           reason_code=("complete" if complete else "partial"))

    def _finish_task(self, task):
        self.active.remove(task)
        self.done.append(task)
        try:
            self.sess.close_tab(task.tab)
            self.tabs.remove(task.tab)
        except Exception:
            log.exception("Could not close finished tab %s", task.star)
        if (task.variant == "base" and (task.capped or (task.star == "one_star" and self.s._date_from is not None))
                and self.cfg.expand_capped_slices and not self.s._product_limit_reached(self.asin)):
            # Extra lists stay on the same star; they overlap and are deduped.
            # Helpful order is not safe for a date-filtered run.
            # Media and helpful ordering can expose older reviews hidden by
            # the approximately 100-card recent list; helpful is usable with
            # a date range because _consume filters by date without early cutoff.
            # Verified-only is a strict subset of all reviewers, not an
            # independent discovery list; avoid wasting requests on it.
            extras = ("media", "helpful")
            self.pending.extend(self._make(task.star, variant) for variant in extras)
