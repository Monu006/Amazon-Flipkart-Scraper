"""Orchestration: inputs -> ASINs -> batches of products -> paginated review collection.  
Batches: "max_products_per_session" is the BATCH SIZE. After every batch the optional  
`on_batch_done` callback saves an Excel backup, then the run holds and carries on with the next  
batch automatically. A Stop, a block or the daily budget still ends the whole run, but the  
products not yet finished are listed in `summary.remaining`.  
Pauses follow the work done: the pause after a product depends on how many pages it cost, and the  
hold between batches shrinks when the batch used few pages (see Pacer.product_pause / batch_pause).  
"""  
from __future__ import annotations  
import logging  
import time
from dataclasses import dataclass, field  
from datetime import date  
from pathlib import Path  
from .config import Config  
from .pacing import DailyLimitReached, Pacer  
from .parser import ParsedPage, detect_state, parse_review_page  
from .storage import Storage  
from .urls import parse_input, review_page_url  
log = logging.getLogger(__name__)  
class BlockedError(Exception):  
    """Amazon is blocking us; stop the batch rather than keep hammering."""  
class ProductNotFound(Exception):  
    pass  
class StopRequested(Exception):  
    """The user pressed Stop (UI) - finish cleanly, progress is saved."""  
@dataclass  
class RunSummary:  
    products_ok: int = 0  
    products_failed: int = 0  
    reviews_added: int = 0  
    pages: int = 0  
    stopped_early: str = ""  
    details: list[str] = field(default_factory=list)  
    asins: list[str] = field(default_factory=list)  
    remaining: list[str] = field(default_factory=list)      # inputs not finished (re-paste these to continue)  
    batches_total: int = 0  
    batches_done: int = 0  
    batch_files: list[str] = field(default_factory=list)  
class Scraper:  
    def __init__(self, cfg: Config, storage: Storage, session, pacer: Pacer,  
                 on_event=None, stop_event=None, on_batch_done=None, diagnostics=None):
        self.cfg, self.storage, self.session, self.pacer = cfg, storage, session, pacer  
        self.on_event, self.stop_event = on_event, stop_event  
        self.on_batch_done = on_batch_done            # (batch_no, batches, asins, partial) -> path  
        self.diagnostics = diagnostics
        self._current: tuple[str, str] | None = None  # (asin, raw) of the product being scraped  
        self._last_pages = 0                          # pages the previous product cost (sets the pause after it)  
        self._batch_pages = 0                         # pages the current batch has used (sets the hold after it)  
        self._consecutive_blocks = 0  
        self._date_from = date.fromisoformat(cfg.date_from) if cfg.date_from else None  
        self._date_to = date.fromisoformat(cfg.date_to) if cfg.date_to else None  
        if self._date_from and self._date_to and self._date_from > self._date_to:  
            raise ValueError(f"date_from ({cfg.date_from}) is after date_to ({cfg.date_to})")  
        if (self._date_from or self._date_to) and cfg.sort_by != "recent":  
            log.warning("A date range needs newest-first order; switching sort_by to 'recent'.")  
            cfg.sort_by = "recent"  
    def _emit(self, kind: str, **data) -> None:  
        if self.on_event:  
            self.on_event({"kind": kind, **data})  
    def _diagnostic(self, kind: str, **data) -> None:
        if self.diagnostics is not None:
            self.diagnostics.event(kind, **data)
    def _diagnostic_state(self, phase, asin, slice, state, html, url, pages, tab="main"):
        if self.diagnostics is not None:
            self.diagnostics.state(phase=phase, asin=asin, slice=slice, state=state,
                                   html=html, url=url, pages=pages, tab=tab)
    def _check_stop(self) -> None:  
        if getattr(self, "run_deadline", None) is not None and time.monotonic() >= self.run_deadline:
            self._diagnostic("time_limit", reason_code="max_run_hours")
            raise StopRequested("Run time limit reached; checkpoints saved")
        if self.stop_event is not None and self.stop_event.is_set():  
            raise StopRequested("Stopped by user. Progress is saved; run again to resume.")  
    def _count_pages(self, n: int) -> None:  
        self._last_pages = n  
        self._batch_pages += n  
    # ------------------------------------------------------------ inputs  
    def _resolve_targets(self, raw_inputs: list[str], summary: RunSummary) -> list[tuple[str, str]]:  
        targets: list[tuple[str, str]] = []          # (asin, original input), original order kept  
        seen: set[str] = set()  
        for raw in raw_inputs:  
            parsed = parse_input(raw)  
            if parsed.kind == "error":  
                self._fail(summary, raw, "", f"Invalid input: {parsed.error}")  
                continue  
            asin = parsed.asin  
            if parsed.kind == "short":  
                asin = self.session.resolve_short(parsed.raw if "://" in parsed.raw else "https://" + parsed.raw)  
                if not asin:  
                    self._fail(summary, raw, "", "Short link did not resolve to a product")  
                    continue  
            if asin in seen:  
                continue  
            seen.add(asin)  
            targets.append((asin, raw.strip()))  
        return targets  
    def _split_batches(self, targets: list[tuple[str, str]]) -> list[list[tuple[str, str]]]:  
        if not targets:  
            return []  
        size = self.cfg.max_products_per_session  
        if not size or size <= 0 or size >= len(targets):  
            return [targets]  
        return [targets[i:i + size] for i in range(0, len(targets), size)]  
    # ------------------------------------------------------------ run  
    def run(self, raw_inputs: list[str]) -> RunSummary:  
        summary = RunSummary()  
        targets = self._resolve_targets(raw_inputs, summary)  
        summary.asins = [a for a, _ in targets]  
        batches = self._split_batches(targets)  
        n_batches = len(batches)  
        summary.batches_total = n_batches  
        self._emit("batch_start", total=len(targets), skipped_invalid=summary.products_failed, batches=n_batches)  
        finished = 0                      # products fully processed (ok or failed), across all batches  
        attempted: list[str] = []         # ASINs touched in the batch that is currently running  
        batch_no = 0  
        try:  
            for batch_no, batch in enumerate(batches, start=1):  
                attempted = []  
                self._batch_pages = 0  
                self._emit("batch_begin", batch=batch_no, batches=n_batches, size=len(batch))  
                if n_batches > 1:  
                    log.info("Batch %d of %d: %d product(s)", batch_no, n_batches, len(batch))  
                for j, (asin, raw) in enumerate(batch):  
                    self._check_stop()  
                    if j:  
                        self.pacer.product_pause(self._last_pages)  
                        self._check_stop()  
                    attempted.append(asin)  
                    self._current = (asin, raw)  
                    self._process_product(asin, raw, finished + 1, len(targets), summary)  
                    self._current = None  
                    finished += 1  
                self._backup(batch_no, n_batches, attempted, False, summary)  
                summary.batches_done += 1  
                attempted = []  
                if batch_no < n_batches:  
                    pause_s = self.pacer.batch_pause(self._batch_pages)  
                    log.info("Batch %d used %d page(s); hold set to %d s.", batch_no, self._batch_pages, pause_s)  
                    self._hold(batch_no, n_batches, pause_s)  
        except (StopRequested, DailyLimitReached, BlockedError) as e:  
            asin, raw = self._current or ("", "")  
            status = "blocked" if isinstance(e, BlockedError) else "stopped"  
            summary.stopped_early = str(e)  
            self.storage.log_run(raw, asin, status, 0, 0, str(e))  
            self._current = None  
            if attempted:                                       # keep what the unfinished batch collected  
                self._backup(batch_no, n_batches, attempted, True, summary)  
            summary.remaining = [r for _, r in targets[finished:]]  
        return summary  
    def _process_product(self, asin: str, raw: str, index: int, total: int, summary: RunSummary) -> None:  
        self._emit("product_start", asin=asin, index=index, total=total)  
        self._diagnostic("product_start", asin=asin, index=index, total=total)
        self._last_pages = 0  
        self._product_pages = 0
        # Freeze first-attempt state before any new review is stored.
        self._new_sku = self.storage.was_new_sku(asin)
        try:  
            added, pages, status, msg = self._scrape_product(asin, raw)  
        except ProductNotFound as e:  
            used = self._product_pages or 1
            self._count_pages(used)
            summary.pages += used
            self._fail(summary, raw, asin, str(e))  
            return  
        except (StopRequested, DailyLimitReached, BlockedError):  
            self._count_pages(self._product_pages)
            summary.pages += self._product_pages
            raise                                               # handled once, in run()  
        except Exception as e:                                  # one bad product must not stop the batch  
            log.exception("Unexpected error for %s", asin)  
            used = self._product_pages or 1
            self._count_pages(used)
            summary.pages += used
            self._fail(summary, raw, asin, f"Unexpected error: {e}")  
            return  
        self._count_pages(pages)  
        summary.reviews_added += added  
        summary.pages += pages  
        summary.products_ok += 1  
        self.storage.log_run(raw, asin, status, added, pages, msg)  
        self._diagnostic("product_finished", asin=asin, pages=pages, added=added, status=status)
        log.info("%s: %s (+%d reviews, %d pages) %s", asin, status, added, pages, msg)  
        self._emit("product_done", asin=asin, added=added, pages=pages, status=status, message=msg)  
    def _fail(self, summary: RunSummary, raw: str, asin: str, msg: str) -> None:  
        summary.products_failed += 1  
        summary.details.append(f"{raw}: {msg}")  
        self.storage.log_run(raw, asin, "failed", 0, 0, msg)  
        log.warning("%s -> %s", raw, msg)  
    # ------------------------------------------------------------ batch backup and hold  
    def _backup(self, batch_no: int, n_batches: int, asins: list[str], partial: bool, summary: RunSummary) -> None:  
        """Save an Excel backup of this batch. A failed backup never stops the run (data is in SQLite)."""  
        if not self.on_batch_done or not asins:  
            return  
        try:  
            path = self.on_batch_done(batch_no, n_batches, list(asins), partial)  
        except Exception as e:  
            log.exception("Batch %d backup failed", batch_no)  
            summary.details.append(f"Batch {batch_no} Excel backup failed: {e}. Reviews are safe in the database.")  
            self._emit("batch_done", batch=batch_no, batches=n_batches, path="", partial=partial,  
                       products=len(asins), error=str(e))  
            return  
        if path:  
            summary.batch_files.append(str(path))  
        log.info("Batch %d of %d backup saved%s: %s", batch_no, n_batches, " (partial)" if partial else "", path)  
        self._emit("batch_done", batch=batch_no, batches=n_batches, path=str(path or ""),  
                   partial=partial, products=len(asins))  
    def _hold(self, batch_no: int, n_batches: int, seconds: int) -> None:  
        """Wait between batches. Stop works at any moment (the pacer's sleep is interruptible)."""  
        if seconds <= 0:  
            return  
        nxt = batch_no + 1  
        mins, secs = divmod(int(seconds), 60)  
        log.info("Batch %d of %d finished and backed up. Holding %d min %02d s before batch %d.",  
                 batch_no, n_batches, mins, secs, nxt)  
        remaining = int(seconds)  
        while remaining > 0:  
            self._emit("batch_hold", batch=batch_no, next_batch=nxt, batches=n_batches, remaining=remaining)  
            self.pacer.sleep(1)  
            self._check_stop()  
            remaining -= 1  
    # ---------------------------------------------------------- one product  
    def _in_range(self, d: date | None) -> bool:  
        if d is None:                                  # unreadable date: keep rather than lose it  
            return True  
        if self._date_from and d < self._date_from:  
            return False  
        if self._date_to and d > self._date_to:  
            return False  
        return True  
    def _scrape_product(self, asin: str, raw: str) -> tuple[int, int, str, str]:  
        """Read selected disjoint star lists, then try overlaps only for capped lists.  
        Resume is safe by replaying from page 1: Amazon's review ordering is not  
        stable enough to jump directly to an old page cursor. Each page is stored  
        before advancing. A previous per-slice checkpoint remains available, and  
        membership de-duplication makes replay idempotent.  
        """  
        from .urls import parse_star_slices  
        stars = parse_star_slices(self.cfg.star_slices)  
        if self.cfg.parallel_tabs > 1 and len(stars) > 1:
            from .parallel import ParallelStars
            return ParallelStars(self).scrape(asin, raw, stars)
        total_added = total_pages = 0  
        messages = []  
        for star in stars:  
            self._check_stop()  
            added, pages, reason, capped = self._scrape_slice(asin, raw, star, "base")  
            total_added += added  
            total_pages += pages  
            messages.append(f"{star}: {reason}")  
            if ((capped or (star == "one_star" and self._date_from is not None))
                    and self.cfg.expand_capped_slices and not self._product_limit_reached(asin)):  
                # These overlap the base; do not mistake coverage for a partition.  
                # Verified-only is a subset of all-reviews, so it cannot
                # reveal reviews missing from an already-exhausted all list.
                for variant in ("media", "helpful"):  
                    self._check_stop()  
                    if self._product_limit_reached(asin):  
                        break  
                    a, p, msg, _ = self._scrape_slice(asin, raw, star, variant)  
                    total_added += a  
                    total_pages += p  
                    messages.append(f"{star}/{variant}: {msg}")  
            if self._product_limit_reached(asin):  
                messages.append("Product-level page/review cap reached (resume available)")  
                break  
        return total_added, total_pages, "ok", "; ".join(messages)  
    def _effective_review_cap(self) -> int:
        limits = [n for n in (self.cfg.max_reviews_per_product,
                   self.cfg.new_sku_max_reviews if self._new_sku else 0) if n > 0]
        return min(limits) if limits else 0

    def _product_limit_reached(self, asin: str) -> bool:
        return bool((self.cfg.max_pages_per_product and  
                     self._product_pages >= self.cfg.max_pages_per_product) or  
                    (self._effective_review_cap() and
                     self.storage.count_reviews(asin) >= self._effective_review_cap()))  
    def _scrape_slice(self, asin: str, raw: str, star: str, variant: str) -> tuple[int, int, str, bool]:  
        cfg, st, sess = self.cfg, self.storage, self.session  
        ranged = bool(self._date_from or self._date_to)  
        reviewer = "avp_only_reviews" if variant == "verified" else cfg.reviewer_type  
        media = "media_reviews_only" if variant == "media" else "all_contents"  
        sort = "helpful" if variant == "helpful" else cfg.sort_by  
        key = f"{star}|{variant}|{reviewer}|{media}|{sort}"  
        scope = f"{cfg.marketplace_domain}|{cfg.date_from}|{cfg.date_to}"  
        prog = st.get_slice_progress(asin, key, scope)  
        can_stop_when_known = bool(prog and prog.complete and not ranged and sort == "recent")  
        previously_capped = st.count_slice_reviews(asin, key, scope) >= cfg.slice_cap_threshold
        if variant == "verified" and cfg.reviewer_type == "avp_only_reviews":
            return 0, 0, "Skipped: base already verified-only", False  
        self._emit("slice_start", asin=asin, slice=key, last_page=prog.last_page if prog else 0)  
        log.info("%s slice %s (checkpoint %s)", asin, key, prog.last_page if prog else "new")  
        self._check_stop()  
        self.pacer.wait_for_budget()  
        self._diagnostic("page_request", asin=asin, slice=key, page=1,
                         hour_pages=self.storage.pages_since(3600),
                         day_pages=self.storage.pages_since(86400))
        parsed = self._get_page(asin, 1, star=star, media_type=media,  
                                reviewer_type=reviewer, sort_by=sort, _slice_key=key)
        st.record_page()  
        pages = 1  
        st.upsert_product(asin, raw, parsed.product)  
        st.set_slice_progress(asin, key, scope, pages, False)
        st.set_slice_listing(asin, key, scope, parsed.matching_reviews)
        # A filter ignored by Amazon must not silently be classified as complete.  
        if parsed.selected_star and parsed.selected_star != star:  
            self._product_pages += pages  
            return 0, 1, f"Filter mismatch: returned {parsed.selected_star}", False  
        added_total = 0  
        seen_ids: set[str] = set()  
        reason = ""  
        capped = False  
        while True:  
            # Re-read whole DOM: old portals append cards; newer ones may replace them.  
            blocks = sess.reviews_html_from(0)  
            batch = parse_review_page("<ul>" + "".join(blocks) + "</ul>",  
                                      cfg.marketplace_domain).reviews  
            expected_rating = {"one_star": 1, "two_star": 2, "three_star": 3,  
                               "four_star": 4, "five_star": 5}[star]  
            if any(r.rating is not None and round(r.rating) != expected_rating for r in batch):  
                # Avoid silently collecting an unfiltered list if Amazon ignores the URL.  
                self._product_pages += pages  
                st.set_slice_progress(asin, key, scope, pages, False)  
                return added_total, pages, "Amazon did not apply the star filter; slice left partial", False  
            reviews = [r for r in batch if r.review_id not in seen_ids]  
            seen_ids.update(r.review_id for r in reviews)  
            if pages == 1 and not batch:  
                if parsed.matching_reviews == 0:  
                    st.set_slice_progress(asin, key, scope, pages, True)  
                    self._product_pages += pages  
                    return 0, pages, "No matching reviews", False  
                path = self._dump_debug(asin, 1)  
                st.set_slice_progress(asin, key, scope, pages, False)  
                self._product_pages += pages  
                return 0, pages, f"No parseable reviews (HTML saved to {path})", False  
            dated = [r.review_date for r in reviews if r.review_date]  
            stop_for_date = bool(self._date_from and dated and max(dated) < self._date_from
                                 and sort == "recent")  
            if ranged:  
                reviews = [r for r in reviews if self._in_range(r.review_date)]  
            cap = self._effective_review_cap()
            if cap:
                remaining = max(0, cap - st.count_reviews(asin))
                new_ids = {r.review_id for r in reviews if not st.db.execute(
                    "SELECT 1 FROM reviews WHERE asin=? AND review_id=?", (asin, r.review_id)).fetchone()}
                permitted = set([r.review_id for r in reviews if r.review_id in new_ids][:remaining])
                truncated = len(new_ids) > remaining
                reviews = [r for r in reviews if r.review_id not in new_ids or r.review_id in permitted]
            else:
                truncated = False
            added, known_in_slice = st.insert_slice_reviews(asin, key, scope, reviews)  
            added_total += added  
            self._consecutive_blocks = 0  
            log.info("%s %s load %d: %d unique seen, %d new globally, %d known in slice",  
                     asin, star + "/" + variant, pages, len(reviews), added, known_in_slice)  
            self._emit("page", asin=asin, slice=key, page=pages, added=added,  
                       known=known_in_slice, total_for_asin=st.count_reviews(asin),  
                       total_ratings=parsed.product.total_ratings,  
                       total_reviews=parsed.product.total_reviews)  
            st.set_slice_progress(asin, key, scope, pages, False)
            if stop_for_date:  
                reason = f"Reached date_from {self._date_from} (date-range endpoint; full history unverified)"
                st.set_slice_progress(asin, key, scope, pages, True, reason)
                break  
            if cfg.stop_when_known and can_stop_when_known and reviews and known_in_slice == len(reviews):  
                st.set_slice_progress(asin, key, scope, pages, True)  
                reason = "Caught up within this slice"  
                capped = previously_capped  
                break  
            if truncated or (self._effective_review_cap() and st.count_reviews(asin) >= self._effective_review_cap()):
                reason = "Product review cap"  
                break  
            # Cap limits the TOTAL requests in this product, not each slice.  
            if cfg.max_pages_per_product and self._product_pages + pages >= cfg.max_pages_per_product:  
                reason = "Product page cap"  
                break  
            self.pacer.page_pause(self._product_pages + pages)  
            self._check_stop()  
            self.pacer.wait_for_budget()  
            self._diagnostic("load_more_request", asin=asin, slice=key, page=pages + 1,
                             hour_pages=self.storage.pages_since(3600),
                             day_pages=self.storage.pages_since(86400))
            loaded, note = self._load_more()  
            if not loaded:  
                reason = note  
                # ~100 visible reviews is only a capped *view*, not proof the  
                # star rating's complete history was exhausted.  
                capped = len(seen_ids) >= cfg.slice_cap_threshold  
                if note.startswith("Reached the end"):
                    reason = "List cap suspected (~100 cards)" if capped else note
                    st.set_slice_progress(asin, key, scope, pages, not capped, reason)  
                break  
            st.record_page()  
            pages += 1  
        self._product_pages += pages  
        return added_total, pages, reason, capped  
    def _load_more(self) -> tuple[bool, str]:  
        """Click 'Show N more reviews'. Returns (loaded, note)."""  
        for _ in range(3):  
            outcome = self.session.show_more()      # 'clicked' | 'no_button' | 'no_growth'  
            if outcome == "clicked":  
                return True, ""  
            html, url = self.session.snapshot()  
            state = detect_state(html, url)  
            asin = self._current[0] if self._current else ""
            self._diagnostic_state("load_more", asin, "sequential", state, html, url,
                                   self._product_pages)
            if state != "ok":  
                raise BlockedError(f"Amazon showed a '{state}' page while loading more reviews. "  
                                   "Stopping; stored reviews are kept. Re-run later to continue.")  
            if outcome == "no_button":  
                return False, "Reached the end of the reviews"  
            asin = self._current[0] if self._current else ""
            self._diagnostic("load_more_no_growth", asin=asin, attempt=_ + 1, reason_code="no_growth")
            self.pacer.sleep(3, "(waiting for more reviews to load)")  
        return False, "More reviews did not load after 3 tries (Amazon may limit how deep reviews go)"  
    # ------------------------------------------------------------ one page  
    def _get_page(self, asin: str, page_no: int, **filters) -> ParsedPage:
        slice_key = filters.pop("_slice_key", "")
        url = review_page_url(self.cfg, asin, page_no, **filters)  
        interventions = 0  
        while True:  
            html, final_url = self.session.fetch(url)  
            state = detect_state(html, final_url)  
            self._diagnostic_state("navigation", asin, slice_key, state, html, final_url, page_no)
            if state == "ok":  
                return parse_review_page(html, self.cfg.marketplace_domain)  
            if state == "not_found":  
                raise ProductNotFound(f"Amazon.in has no product/review page for {asin}")  
            self._consecutive_blocks += 1  
            self._diagnostic("intervention", asin=asin, slice=slice_key, state=state,
                             consecutive_blocks=self._consecutive_blocks)
            if state == "blocked":  
                raise BlockedError("Amazon reported automated access. Stopping the batch; wait a while before retrying.")  
            if self._consecutive_blocks > self.cfg.max_consecutive_blocks or interventions >= 2:  
                raise BlockedError(f"Repeated '{state}' pages. Stopping the batch; progress is saved.")  
            interventions += 1  
            if not self.session.wait_for_human(state):  
                raise BlockedError(f"'{state}' page was not resolved in time. Stopping; progress is saved.")  
            self.pacer.sleep(5, "(settling after verification)")  
    def _dump_debug(self, asin: str, page_no: int) -> str:  
        """Save the last fetched HTML so selectors can be inspected / sent for fixing."""  
        out = Path(self.cfg.debug_dir)  
        out.mkdir(parents=True, exist_ok=True)  
        path = out / f"{asin}_page{page_no}.html"  
        html = getattr(self.session, "last_html", None)  
        if html is None:  
            try:  
                html = self.session.page.content()  
            except Exception:  
                html = ""  
        path.write_text(html or "", encoding="utf-8")  
        return str(path)