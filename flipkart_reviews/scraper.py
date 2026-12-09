"""Scrape every selected Flipkart review sort while keeping unique reviews.

This version preserves the existing four-sort loop, SQLite deduplication,
pacing, retry list, budgets, batches, and Excel-backup callbacks.  The link
resolution path is stricter:

* failure to expose a real item URL is no longer treated as proof of zero
  reviews;
* a normal unresolved product page uses Flipkart's PID-only reviews endpoint;
* that fallback must validate before it is cached;
* page 1 reporting written reviews but yielding no parsed cards is a retryable
  product failure, not a successful empty scrape.
"""
from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass, field
from pathlib import Path

from .core import (
    SORTS,
    card_validation_errors,
    parse_card,
    parse_counts,
    product_name_from_title,
    rating_from_summary,
    reviews_url,
)
from .links import (
    fallback_ref,
    is_placeholder_item,
    looks_like_product_page,
    needs_resolve,
    parse_link,
    ref_from_urls,
    reviews_page_matches,
)
from .storage import Storage


log = logging.getLogger(__name__)

NO_LINK_DUMPS = 3
NO_LINK_WARN_AFTER = 10


@dataclass
class Settings:
    cdp_url: str = "http://127.0.0.1:9222"
    signed_in: bool = False
    sorts: list = field(default_factory=lambda: list(SORTS))
    # ---- how deep to read
    max_pages_per_sort: int = 15
    stop_after_dry_pages: int = 3
    skip_sorts_when_complete: bool = False
    stop_recent_by_age: bool = True
    fast_page_read: bool = True
    # ---- pacing (seconds)
    page_delay_min: float = 4
    page_delay_max: float = 8
    sort_delay_min: float = 4
    sort_delay_max: float = 8
    product_delay_min: float = 6
    product_delay_max: float = 12
    product_delay_per_page: float = 2
    product_delay_cap: float = 45
    resolve_delay_min: float = 2
    resolve_delay_max: float = 4
    # ---- budgets (rolling windows)
    max_pages_per_hour: int = 300
    max_pages_per_day: int = 0
    # ---- automatic stop after failures in a row (off by default)
    resolve_streak_stop: int = 0
    page_problem_streak_stop: int = 0
    # ---- batches and backups
    products_per_batch: int = 30
    batch_pause_minutes: int = 5
    batch_pause_max_minutes: int = 0
    batch_pause_full_pages: int = 300
    skip_done_within_hours: int = 0
    # ---- output
    months: int = 12
    db_path: str = "output_flipkart/flipkart_reviews.db"
    output_dir: str = "output_flipkart"
    debug_dir: str = "debug_flipkart"


class StopRequested(Exception):
    pass


class DailyLimitReached(Exception):
    pass


class TooManyProblems(Exception):
    pass


class PageProblem(Exception):
    """A review page could not be trusted or did not yield its listed reviews."""


class LinkProblem(Exception):
    """A link did not load a usable Flipkart product page."""


@dataclass
class Summary:
    products_ok: int = 0
    products_failed: int = 0
    products_skipped: int = 0
    products_no_link: int = 0
    new_reviews: int = 0
    sightings: int = 0
    pages: int = 0
    stopped_early: str = ""
    details: list = field(default_factory=list)
    pids: list = field(default_factory=list)
    remaining: list = field(default_factory=list)
    failed_inputs: list = field(default_factory=list)
    batches_total: int = 0
    batches_done: int = 0
    batch_files: list = field(default_factory=list)

    def retry_list(self) -> list:
        """Failed links first, then unfinished links, without repeats."""
        seen, out = set(), []
        for raw in list(self.failed_inputs) + list(self.remaining):
            if raw not in seen:
                seen.add(raw)
                out.append(raw)
        return out


@dataclass
class SortResult:
    new: int = 0
    sightings: int = 0
    why: str = ""
    complete: bool = False
    no_reviews: bool = False
    scanned: int = 0
    out_of_range: int = 0


class FlipkartScraper:
    def __init__(
        self,
        settings: Settings,
        storage: Storage,
        session,
        sleep=None,
        on_event=None,
        stop_event=None,
        on_batch_done=None,
        now=None,
        rng=None,
    ):
        self.s, self.st, self.session = settings, storage, session
        self._sleep = sleep or (lambda secs: None)
        self.on_event, self.stop_event = on_event, stop_event
        self.on_batch_done = on_batch_done
        self._clock = now or time.time
        self._rng = rng or random
        self._current = None
        self._claimed = None
        self._product_pages = 0
        self._last_pages = 0
        self._batch_pages = 0
        self._problems_in_a_row = 0
        self._resolve_streak = 0
        self._looked_up = 0
        self._no_link = 0

    # ------------------------------------------------------------ helpers
    def _emit(self, kind, **data):
        if self.on_event:
            self.on_event(dict(data, kind=kind))

    def _check_stop(self):
        if self.stop_event is not None and self.stop_event.is_set():
            raise StopRequested("Stopped by user. Reviews collected so far are saved.")

    def _pause(self, lo, hi):
        secs = self._rng.uniform(lo, max(lo, hi))
        if secs > 0:
            self._sleep(secs)
        self._check_stop()

    def _product_pause(self, pages_used):
        s = self.s
        secs = self._rng.uniform(s.product_delay_min, max(s.product_delay_min, s.product_delay_max))
        if s.product_delay_per_page > 0 and pages_used is not None:
            secs += s.product_delay_per_page * max(0, pages_used - 1)
        if s.product_delay_cap > 0:
            secs = min(secs, max(s.product_delay_cap, s.product_delay_max))
        if secs > 0:
            self._sleep(secs)
        self._check_stop()

    def _hold_seconds(self, pages_in_batch):
        s = self.s
        lo = max(0, int(s.batch_pause_minutes)) * 60
        hi = max(lo, int(s.batch_pause_max_minutes) * 60)
        seconds = self._rng.uniform(lo, hi) if hi > lo else float(lo)
        full = int(s.batch_pause_full_pages)
        if full > 0 and pages_in_batch is not None:
            seconds *= min(1.0, max(0, pages_in_batch) / full)
        return int(seconds)

    def _budget(self):
        s, now = self.s, self._clock()
        if s.max_pages_per_day and self.st.pages_since(86400, now) >= s.max_pages_per_day:
            raise DailyLimitReached(
                "Daily budget of "
                + str(s.max_pages_per_day)
                + " pages reached. Run again later; collected reviews are saved."
            )
        if s.max_pages_per_hour and self.st.pages_since(3600, now) >= s.max_pages_per_hour:
            oldest = self.st.oldest_page_since(3600, now) or now
            wait = max(5.0, oldest + 3600 - now + 1)
            log.info("Hourly budget of %d pages reached; waiting %.0f s", s.max_pages_per_hour, wait)
            self._sleep(wait)
            self._check_stop()

    def _count_page(self):
        self.st.record_page(self._clock())
        self._product_pages += 1
        self._batch_pages += 1

    def _read(self, url):
        """Load one page and count it against budgets and pacing."""
        self._budget()
        data = self.session.read_page(url)
        self._count_page()
        return data

    @staticmethod
    def _cards(data):
        """Return validated cards plus the number of malformed candidates."""
        raw = list(data.get("cards") or [])
        candidate_count = max(len(raw), int(data.get("candidate_count") or 0))
        cards = []
        invalid = max(0, candidate_count - len(raw))
        for text in raw:
            card = parse_card(text)
            if card_validation_errors(card):
                invalid += 1
            else:
                cards.append(card)
        return cards, invalid

    def _age_cutoff_days(self):
        if self.s.months:
            return round(self.s.months * 30.44)
        return None

    # ------------------------------------------------------------ inputs
    def _resolve(self, raw_inputs, summary):
        refs, seen = [], set()
        for raw in raw_inputs:
            ref = parse_link(raw)
            if not ref.ok:
                summary.products_failed += 1
                summary.details.append(raw + ": " + ref.error)
                self.st.log_run(raw, "", "failed", 0, 0, 0, ref.error)
                continue
            if ref.pid in seen:
                continue
            seen.add(ref.pid)
            if self.s.skip_done_within_hours and self.st.finished_recently(
                ref.pid, self.s.skip_done_within_hours
            ):
                summary.products_skipped += 1
                continue
            refs.append(ref)
        if summary.products_skipped:
            log.info(
                "Skipped %d product(s) that finished within the last %s hours.",
                summary.products_skipped,
                self.s.skip_done_within_hours,
            )
        return refs

    def _split(self, refs):
        if not refs:
            return []
        size = self.s.products_per_batch
        if not size or size <= 0 or size >= len(refs):
            return [refs]
        return [refs[i : i + size] for i in range(0, len(refs), size)]

    # ------------------------------------------------------------ run
    def run(self, raw_inputs: list) -> Summary:
        summary = Summary()
        refs = self._resolve(raw_inputs, summary)
        summary.pids = [ref.pid for ref in refs]
        batches = self._split(refs)
        n_batches = len(batches)
        summary.batches_total = n_batches
        self._emit("batch_start", total=len(refs), batches=n_batches, skipped=summary.products_skipped)

        finished = 0
        attempted = []
        batch_no = 0
        try:
            for batch_no, batch in enumerate(batches, start=1):
                attempted = []
                self._batch_pages = 0
                self._emit("batch_begin", batch=batch_no, batches=n_batches, size=len(batch))
                if n_batches > 1:
                    log.info("Batch %d of %d: %d product(s)", batch_no, n_batches, len(batch))
                for index_in_batch, ref in enumerate(batch):
                    self._check_stop()
                    if index_in_batch:
                        self._product_pause(self._last_pages)
                    attempted.append(ref.pid)
                    self._current = ref
                    self._process(ref, finished + 1, len(refs), summary)
                    self._current = None
                    finished += 1
                self._backup(batch_no, n_batches, attempted, False, summary)
                summary.batches_done += 1
                attempted = []
                if batch_no < n_batches:
                    hold = self._hold_seconds(self._batch_pages)
                    log.info("Batch %d used %d page(s); hold set to %d s.", batch_no, self._batch_pages, hold)
                    self._hold(batch_no, n_batches, hold)
        except (StopRequested, DailyLimitReached, TooManyProblems) as exc:
            ref = self._current
            summary.stopped_early = str(exc)
            self.st.log_run(ref.raw if ref else "", ref.pid if ref else "", "stopped", 0, 0, 0, str(exc))
            self._current = None
            if attempted:
                self._backup(batch_no, n_batches, attempted, True, summary)
            summary.remaining = [ref.raw for ref in refs[finished:]]

        summary.products_no_link = self._no_link
        if self._looked_up >= NO_LINK_WARN_AFTER and self._no_link * 2 > self._looked_up:
            summary.details.append(
                str(self._no_link)
                + " of "
                + str(self._looked_up)
                + " PID-only links exposed no real item address and used the validated fallback. "
                + "Check the saved debug pages if that share is unexpected."
            )
        return summary

    def _process(self, ref, index, total, summary):
        self._emit("product_start", pid=ref.pid, index=index, total=total)
        self._product_pages = 0
        self._claimed = None
        try:
            new, sightings, message = self._product(ref)
        except (StopRequested, DailyLimitReached):
            raise
        except LinkProblem as exc:
            self._fail(ref, summary, str(exc))
            self._resolve_streak += 1
            self._last_pages = max(1, self._product_pages)
            summary.pages += self._product_pages
            limit = int(self.s.resolve_streak_stop or 0)
            if limit > 0 and self._resolve_streak >= limit:
                raise TooManyProblems(
                    str(self._resolve_streak)
                    + " links in a row did not load a usable Flipkart product page. Stopping because "
                    + "'resolve_streak_stop' is set to "
                    + str(limit)
                    + "."
                )
            return
        except PageProblem as exc:
            self._fail(ref, summary, str(exc))
            self._problems_in_a_row += 1
            self._last_pages = max(1, self._product_pages)
            summary.pages += self._product_pages
            limit = int(self.s.page_problem_streak_stop or 0)
            if limit > 0 and self._problems_in_a_row >= limit:
                raise TooManyProblems(
                    str(self._problems_in_a_row)
                    + " products in a row had unreadable review pages. Stopping because "
                    + "'page_problem_streak_stop' is set to "
                    + str(limit)
                    + "."
                )
            return
        except Exception as exc:
            log.exception("Unexpected error for %s", ref.pid)
            self._fail(ref, summary, "unexpected error: " + str(exc)[:200])
            self._last_pages = max(1, self._product_pages)
            summary.pages += self._product_pages
            return

        self._problems_in_a_row = 0
        self._resolve_streak = 0
        pages = self._product_pages
        self._last_pages = pages
        summary.products_ok += 1
        summary.new_reviews += new
        summary.sightings += sightings
        summary.pages += pages
        self.st.log_run(ref.raw, ref.pid, "ok", new, sightings, pages, message)
        log.info("%s: +%d new unique, %d seen, %d pages. %s", ref.pid, new, sightings, pages, message)

    def _fail(self, ref, summary, message):
        summary.products_failed += 1
        summary.details.append(ref.pid + ": " + message)
        summary.failed_inputs.append(ref.raw)
        self.st.log_run(ref.raw, ref.pid, "failed", 0, 0, self._product_pages, message)
        log.warning("%s: %s", ref.pid, message)

    # ------------------------------------------------------------ batch backup and hold
    def _backup(self, batch_no, n_batches, pids, partial, summary):
        """Save a batch backup; SQLite remains authoritative if export fails."""
        if not self.on_batch_done or not pids:
            return
        try:
            path = self.on_batch_done(batch_no, n_batches, list(pids), partial)
        except Exception as exc:
            log.exception("Batch %d backup failed", batch_no)
            summary.details.append(
                "Batch "
                + str(batch_no)
                + " Excel backup failed: "
                + str(exc)
                + ". The reviews are safe in the database."
            )
            self._emit(
                "batch_done",
                batch=batch_no,
                batches=n_batches,
                path="",
                partial=partial,
                products=len(pids),
                error=str(exc),
            )
            return
        if path:
            summary.batch_files.append(str(path))
        log.info(
            "Batch %d of %d backup saved%s: %s",
            batch_no,
            n_batches,
            " (partial)" if partial else "",
            path,
        )
        self._emit(
            "batch_done",
            batch=batch_no,
            batches=n_batches,
            path=str(path or ""),
            partial=partial,
            products=len(pids),
        )

    def _hold(self, batch_no, n_batches, seconds):
        if seconds <= 0:
            return
        next_batch = batch_no + 1
        minutes, remaining_seconds = divmod(int(seconds), 60)
        log.info(
            "Batch %d of %d finished and backed up. Holding %d min %02d s before batch %d.",
            batch_no,
            n_batches,
            minutes,
            remaining_seconds,
            next_batch,
        )
        remaining = int(seconds)
        while remaining > 0:
            self._emit(
                "batch_hold",
                batch=batch_no,
                next_batch=next_batch,
                batches=n_batches,
                remaining=remaining,
            )
            self._sleep(1)
            self._check_stop()
            remaining -= 1

    # ------------------------------------------------------------ links without a full address
    def _resolve_ref(self, ref):
        """Resolve a PID-only input, or attach a validated-later fallback."""
        cached = self.st.get_link(ref.pid)
        if cached:
            ref.slug, ref.item_id = cached
            if is_placeholder_item(ref.item_id):
                setattr(ref, "fallback", True)
            self._resolve_streak = 0
            return

        self._budget()
        try:
            data = self.session.resolve_link(ref.raw) or {}
        finally:
            self._count_page()
        self._looked_up += 1

        urls = [data.get("final_url", "")]
        urls.extend(data.get("canonical") or [])
        urls.extend(data.get("review_links") or [])
        found = ref_from_urls(urls, pid=ref.pid)
        if found:
            slug, item_id, found_pid = found
            if found_pid and found_pid != ref.pid:
                raise LinkProblem(
                    "the product page resolved to pid " + found_pid + " instead of " + ref.pid
                )
            ref.slug, ref.item_id = slug, item_id
            self.st.save_link(ref.pid, slug, item_id)
            self._resolve_streak = 0
            self._pause(self.s.resolve_delay_min, self.s.resolve_delay_max)
            return

        if not looks_like_product_page(data):
            path = self._dump(ref.pid, "RESOLVE")
            ended = (data.get("final_url") or "no address")[:110]
            raise LinkProblem(
                "could not load a usable product page for this link (it ended at "
                + ended
                + "; page saved to "
                + path
                + ")"
            )

        # Crucial change: no address is not evidence of no reviews.  Use the
        # PID-only endpoint, then validate its first page in _sort().
        self._no_link += 1
        self._resolve_streak = 0
        if self._no_link <= NO_LINK_DUMPS:
            self._dump(ref.pid, "NOLINK")
        fallback_ref(ref)
        log.info("%s: no real item address exposed; trying the PID-only reviews endpoint", ref.pid)
        self._pause(self.s.resolve_delay_min, self.s.resolve_delay_max)

    # ------------------------------------------------------------ one product, all sorts
    def _product(self, ref):
        if needs_resolve(ref):
            self._resolve_ref(ref)

        new_total = 0
        sight_total = 0
        notes = []
        sorts = list(self.s.sorts)
        for sort_index, code in enumerate(sorts):
            label = SORTS[code]
            if sort_index:
                self._pause(self.s.sort_delay_min, self.s.sort_delay_max)
            result = self._sort(ref, code, label, first_sort=(sort_index == 0))
            new_total += result.new
            sight_total += result.sightings
            range_note = ""
            if result.out_of_range:
                range_note = ", " + str(result.out_of_range) + " out of timeframe"
            notes.append(
                label
                + ": "
                + str(result.sightings)
                + " eligible of "
                + str(result.scanned)
                + " parsed"
                + range_note
                + " ("
                + result.why
                + ")"
            )
            if sort_index < len(sorts) - 1:
                if result.no_reviews:
                    notes.append("other sorts skipped: the product has no written reviews")
                    break
                if result.complete and self.s.skip_sorts_when_complete:
                    notes.append("other sorts skipped: every review was already read")
                    break
        return new_total, sight_total, "; ".join(notes) + " [" + str(self._product_pages) + " pages]"

    def _store_page_one_metadata(self, ref, data):
        ratings, reviews = parse_counts(data.get("count_line", ""))
        if ratings is not None:
            average = rating_from_summary(data.get("summary_lines"), ratings)
            self.st.upsert_product(
                ref.pid,
                ref.raw,
                product_name_from_title(data.get("title", "")),
                ratings,
                reviews,
                average,
            )
        if reviews is not None:
            self._claimed = reviews
        return ratings, reviews

    def _validate_and_cache_fallback(self, ref, data):
        if not getattr(ref, "fallback", False):
            return
        if not reviews_page_matches(data, ref.pid):
            path = self._dump(ref.pid, "FALLBACK")
            raise PageProblem(
                "the PID-only fallback did not open a verifiable reviews page for this product "
                + "(page saved to "
                + path
                + ")"
            )
        # Cache only after the fallback page has passed validation.
        self.st.save_link(ref.pid, ref.slug, ref.item_id)
        setattr(ref, "fallback", False)

    def _sort(self, ref, code, label, first_sort):
        result = SortResult(why="page cap reached")
        seen_here = set()
        dry = 0
        cutoff = self._age_cutoff_days()

        for page in range(1, self.s.max_pages_per_sort + 1):
            url = reviews_url(ref, code, page)
            data = self._read(url)
            cards, invalid = self._cards(data)

            if page == 1:
                self._validate_and_cache_fallback(ref, data)
                self._store_page_one_metadata(ref, data)
            claimed = self._claimed

            if not cards or invalid:
                if page == 1 and claimed == 0:
                    result.why, result.no_reviews = "no written reviews", True
                    break

                # Two complete re-reads protect against a slow/incomplete
                # React render.  A partial parse is retried just like an empty
                # page; it is never silently stored as a complete page.
                for _ in range(2):
                    self._sleep(3)
                    self._check_stop()
                    data = self._read(url)
                    cards, invalid = self._cards(data)
                    if page == 1:
                        self._validate_and_cache_fallback(ref, data)
                        self._store_page_one_metadata(ref, data)
                        claimed = self._claimed
                    if cards and not invalid:
                        break

                if not cards or invalid:
                    if page == 1 and claimed == 0:
                        result.why, result.no_reviews = "no written reviews", True
                        break
                    path = self._dump(ref.pid, code, page)
                    if invalid:
                        detail = str(invalid) + " visible review candidate(s) failed rating/date/name/text validation"
                    elif data.get("loading"):
                        detail = "the review list was still showing its loading placeholder"
                    elif claimed is None:
                        detail = "no written-review count and no review cards"
                    else:
                        detail = "Flipkart lists " + str(claimed) + " written reviews but no review cards were parsed"
                    if page > 1 and claimed and len(seen_here) < claimed:
                        detail += " before the claimed list was exhausted; this is not treated as end of list"
                    raise PageProblem(
                        detail
                        + " on page "
                        + str(page)
                        + " after retries (page saved to "
                        + path
                        + ")"
                    )

            fresh = [card for card in cards if card.fp not in seen_here]
            seen_here.update(card.fp for card in cards)
            eligible = cards if cutoff is None else [card for card in cards if card.age_days <= cutoff]
            out_of_range = len(cards) - len(eligible)
            new = self.st.save_cards(ref.pid, eligible, label, page) if eligible else 0
            result.new += new
            result.sightings += len(eligible)
            result.scanned += len(cards)
            result.out_of_range += out_of_range
            self._emit(
                "page",
                pid=ref.pid,
                sort=label,
                page=page,
                cards=len(cards),
                eligible=len(eligible),
                out_of_range=out_of_range,
                new=new,
                unique_total=self.st.count_unique(ref.pid),
            )
            log.info(
                "%s %s page %d: %d parsed, %d eligible, %d out of timeframe, %d new to this sort, %d new unique",
                ref.pid,
                label,
                page,
                len(cards),
                len(eligible),
                out_of_range,
                len(fresh),
                new,
            )
            dry = 0 if fresh else dry + 1

            if claimed and len(seen_here) >= claimed:
                result.why, result.complete = "all " + str(claimed) + " reviews read", True
                break
            if code == "MOST_RECENT" and self.s.stop_recent_by_age and cutoff is not None:
                ages = [card.age_days for card in cards if card.age_days is not None]
                if ages and len(ages) == len(cards) and max(ages) > cutoff:
                    result.why = (
                        "timeframe boundary reached; kept "
                        + str(result.sightings)
                        + " review(s) from the last "
                        + str(self.s.months)
                        + " month(s) and excluded "
                        + str(result.out_of_range)
                        + " older review(s)"
                    )
                    break
            if dry >= self.s.stop_after_dry_pages:
                if claimed and len(seen_here) < claimed:
                    path = self._dump(ref.pid, code, page)
                    raise PageProblem(
                        "pagination repeated reviews for "
                        + str(dry)
                        + " pages while only "
                        + str(len(seen_here))
                        + " of "
                        + str(claimed)
                        + " claimed reviews were reached (page saved to "
                        + path
                        + ")"
                    )
                result.why = "no new reviews for " + str(dry) + " pages in a row"
                break
            if page < self.s.max_pages_per_sort:
                self._pause(self.s.page_delay_min, self.s.page_delay_max)

        return result

    def _dump(self, pid, code, page=1):
        out = Path(self.s.debug_dir)
        out.mkdir(parents=True, exist_ok=True)
        path = out / (pid + "_" + code + "_page" + str(page) + ".html")
        try:
            path.write_text(self.session.page_html() or "", encoding="utf-8")
        except Exception:
            pass
        return str(path)
