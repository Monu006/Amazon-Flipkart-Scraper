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
                 on_event=None, stop_event=None, on_batch_done=None):
        self.cfg, self.storage, self.session, self.pacer = cfg, storage, session, pacer
        self.on_event, self.stop_event = on_event, stop_event
        self.on_batch_done = on_batch_done            # (batch_no, batches, asins, partial) -> path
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

    def _check_stop(self) -> None:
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
        self._last_pages = 0
        try:
            added, pages, status, msg = self._scrape_product(asin, raw)
        except ProductNotFound as e:
            self._count_pages(1)                                # the page was requested, so it counts
            self._fail(summary, raw, asin, str(e))
            return
        except (StopRequested, DailyLimitReached, BlockedError):
            raise                                               # handled once, in run()
        except Exception as e:                                  # one bad product must not stop the batch
            log.exception("Unexpected error for %s", asin)
            self._count_pages(1)
            self._fail(summary, raw, asin, f"Unexpected error: {e}")
            return
        self._count_pages(pages)
        summary.reviews_added += added
        summary.pages += pages
        summary.products_ok += 1
        self.storage.log_run(raw, asin, status, added, pages, msg)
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
        cfg, st, sess = self.cfg, self.storage, self.session
        ranged = bool(self._date_from or self._date_to)
        prog = None if ranged else st.get_progress(asin)
        # "Caught up" shortcut is only safe after an earlier FULL-history run finished.
        can_stop_when_known = bool(prog and prog.complete)

        self._check_stop()
        self.pacer.wait_for_budget()
        parsed = self._get_page(asin, 1)            # opens the reviews page (CAPTCHA/sign-in waits handled)
        st.record_page()
        pages_done = 1                              # 1 load + 1 per "Show more" click
        st.upsert_product(asin, raw, parsed.product)

        def mark(done: bool) -> None:
            if not ranged:
                st.set_progress(asin, pages_done, done)

        taken, seen_ids = 0, set()
        added_total, status, msg = 0, "ok", ""

        while True:
            blocks = sess.reviews_html_from(taken)  # only blocks added since the last look
            taken += len(blocks)
            batch = parse_review_page("<ul>" + "".join(blocks) + "</ul>", cfg.marketplace_domain).reviews
            reviews = [r for r in batch if r.review_id not in seen_ids]
            seen_ids.update(r.review_id for r in reviews)

            if pages_done == 1 and not reviews:
                path = self._dump_debug(asin, 1)
                return added_total, pages_done, "no_reviews", f"No reviews found on the first load (HTML saved to {path})"

            # Newest-first: if the LAST dated review in this batch is older than date_from, the range has ended.
            dated = [r.review_date for r in reviews if r.review_date]
            stop_for_date = bool(self._date_from) and bool(dated) and dated[-1] < self._date_from
            if ranged:
                reviews = [r for r in reviews if self._in_range(r.review_date)]

            added, known = st.insert_reviews(asin, reviews)
            added_total += added
            self._consecutive_blocks = 0
            log.info("%s load %d: %d on page, %d new, %d already stored", asin, pages_done, len(batch), added, known)
            self._emit("page", asin=asin, page=pages_done, added=added, known=known,
                       total_for_asin=st.count_reviews(asin),
                       total_ratings=parsed.product.total_ratings,
                       total_reviews=parsed.product.total_reviews)
            mark(False)                             # stays "incomplete" until the end is reached

            if stop_for_date:
                msg = f"Reached date_from {self._date_from}"
                break
            if cfg.stop_when_known and can_stop_when_known and reviews and known == len(reviews):
                mark(True)
                msg = "Caught up with previously stored reviews"
                break
            if cfg.max_reviews_per_product and st.count_reviews(asin) >= cfg.max_reviews_per_product:
                msg = f"Stopped at max_reviews_per_product = {cfg.max_reviews_per_product}"
                break
            if cfg.max_pages_per_product and pages_done >= cfg.max_pages_per_product:
                msg = f"Stopped at max_pages_per_product = {cfg.max_pages_per_product}"
                break

            self.pacer.page_pause(pages_done)
            self._check_stop()
            self.pacer.wait_for_budget()
            loaded, note = self._load_more()
            if not loaded:
                msg = note
                if note.startswith("Reached the end"):
                    mark(True)
                break
            st.record_page()
            pages_done += 1

        return added_total, pages_done, status, msg

    def _load_more(self) -> tuple[bool, str]:
        """Click 'Show N more reviews'. Returns (loaded, note)."""
        for _ in range(3):
            outcome = self.session.show_more()      # 'clicked' | 'no_button' | 'no_growth'
            if outcome == "clicked":
                return True, ""
            html, url = self.session.snapshot()
            state = detect_state(html, url)
            if state != "ok":
                raise BlockedError(f"Amazon showed a '{state}' page while loading more reviews. "
                                   "Stopping; stored reviews are kept. Re-run later to continue.")
            if outcome == "no_button":
                return False, "Reached the end of the reviews"
            self.pacer.sleep(3, "(waiting for more reviews to load)")
        return False, "More reviews did not load after 3 tries (Amazon may limit how deep reviews go)"

    # ------------------------------------------------------------ one page
    def _get_page(self, asin: str, page_no: int) -> ParsedPage:
        url = review_page_url(self.cfg, asin, page_no)
        interventions = 0
        while True:
            html, final_url = self.session.fetch(url)
            state = detect_state(html, final_url)
            if state == "ok":
                return parse_review_page(html, self.cfg.marketplace_domain)
            if state == "not_found":
                raise ProductNotFound(f"Amazon.in has no product/review page for {asin}")

            self._consecutive_blocks += 1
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
