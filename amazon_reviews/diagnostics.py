"""Local, metadata-only, per-run evidence for investigating Amazon interruptions.

This does not attempt to evade protections or identify Amazon's internal reason for
blocking. Deliberately excludes HTML, credentials, cookies, headers, query strings,
review text and user identifiers. All writes are best-effort and never gate scraping.
"""
from __future__ import annotations

from collections import Counter, deque
from datetime import datetime, timezone
from hashlib import sha256
import json
import logging
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

log = logging.getLogger(__name__)


def _route(url: str) -> str:
    """A category, not the URL (which may contain identifiers/tokens)."""
    try:
        parsed = urlsplit(url or "")
        host = (parsed.hostname or "").lower()
        if host != "amazon.in" and not host.endswith(".amazon.in"):
            return "other_domain"
        path = parsed.path.lower()
        if "/ap/signin" in path or "/ap/register" in path:
            return "sign_in"
        if any(s in path for s in ("/ap/cvf", "/ap/challenge", "/ap/mfa")):
            return "verification"
        if "captcha" in path:
            return "captcha"
        if "/product-reviews/" in path or "/customer-reviews/" in path:
            return "reviews"
        if "/dp/" in path:
            return "product"
        return "other_amazon"
    except Exception:
        return "unknown"


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class BlockDiagnostics:
    """Write ordered events and incident records into the run's diagnostics folder."""

    def __init__(self, run_dir: str | Path, cfg, *, clock=time.monotonic):
        self.folder = Path(run_dir) / "diagnostics"
        self.folder.mkdir(parents=True, exist_ok=True)
        self.events_path = self.folder / "events.jsonl"
        self.incidents_path = self.folder / "incidents.jsonl"
        self.summary_path = self.folder / "summary.json"
        self._clock = clock
        self._zero = clock()
        self._last = deque(maxlen=20)
        self._counts = Counter()
        self._states = Counter()
        self._responses = Counter()
        self._started = _utc()
        self._errors = 0
        self.event("run_start", parallel_tabs=cfg.parallel_tabs,
                   page_delay_min=cfg.page_delay_min, page_delay_max=cfg.page_delay_max,
                   max_pages_per_hour=cfg.max_pages_per_hour,
                   max_pages_per_day=cfg.max_pages_per_day,
                   max_pages_per_product=cfg.max_pages_per_product,
                   max_reviews_per_product=cfg.max_reviews_per_product,
                   max_run_hours=cfg.max_run_hours,
                   long_break_every_pages=cfg.long_break_every_pages,
                   max_products_per_session=cfg.max_products_per_session,
                   batch_pause_minutes=cfg.batch_pause_minutes)

    def _append(self, path: Path, data: dict) -> None:
        try:
            with path.open("a", encoding="utf-8") as file:
                file.write(json.dumps(data, ensure_ascii=True, sort_keys=True) + "\n")
        except OSError:
            self._errors += 1
            if self._errors == 1:
                log.exception("Diagnostics cannot be written to %s", self.folder)

    def event(self, kind: str, **fields) -> None:
        # All call sites pass explicit metadata. Do not pass raw URLs, HTML,
        # exception messages, response headers, cookies, or arbitrary objects.
        entry = {"ts_utc": _utc(), "elapsed_s": round(self._clock() - self._zero, 3),
                 "kind": kind, **fields}
        self._counts[kind] += 1
        if kind == "page_state":
            self._states[str(fields.get("state", "unknown"))] += 1
        if kind == "http_response":
            self._responses[str(fields.get("status", "unknown"))] += 1
        self._last.append({k: entry[k] for k in (
            "ts_utc", "kind", "tab", "asin", "slice", "state", "status",
            "route", "page", "product_pages", "hour_pages", "day_pages",
            "duration_ms", "seconds", "reason_code") if k in entry})
        self._append(self.events_path, entry)

    def response(self, response, *, tab: str) -> None:
        try:
            req = response.request
            typ = req.resource_type
            status = response.status
            if typ != "document" and (typ not in ("xhr", "fetch") or status < 400):
                return
            route = _route(response.url)
            if route == "other_domain":
                return
            # Only Retry-After is retained, with strict validation. Do not store
            # Set-Cookie, URL/query string, request/response body, or other headers.
            retry = str(response.headers.get("retry-after", ""))[:64]
            if retry and not (retry.isdigit() or re.fullmatch(r"[A-Za-z]{3}, [\w ,:GMT+-]+", retry)):
                retry = "present"
            self.event("http_response", tab=tab, status=status,
                       resource_type=typ, route=route,
                       retry_after=retry)
            if status in (403, 429, 503) and typ in ("document", "xhr", "fetch"):
                self.incident(phase="http_response", tab=tab, state="http_error",
                              http_status=status, route=route)
        except Exception:
            # A detached tab should never interrupt collection.
            log.debug("Could not record a response", exc_info=True)

    def request_failed(self, request, *, tab: str) -> None:
        try:
            if request.resource_type not in ("document", "xhr", "fetch"):
                return
            route = _route(request.url)
            if route != "other_domain":
                self.event("network_failure", tab=tab, resource_type=request.resource_type,
                           route=route)  # never log the potentially sensitive failure string
                if request.resource_type == "document":
                    self.incident(phase="network", tab=tab, state="network_failure", route=route)
        except Exception:
            log.debug("Could not record a failed request", exc_info=True)

    def state(self, *, phase: str, asin: str, slice: str, tab: str,
              state: str, html: str, url: str, pages: int) -> None:
        low = (html or "").lower()
        self.event("page_state", phase=phase, asin=asin, slice=slice, tab=tab,
                   state=state, route=_route(url), pages_in_slice=pages,
                   html_bytes=len((html or "").encode("utf-8")),
                   html_sha256=sha256((html or "").encode("utf-8")).hexdigest()[:16],
                   review_card_markers=low.count('id="customer_review-') + low.count('data-hook="review"'),
                   captcha_marker="validatecaptcha" in low,
                   automated_access_marker="automated access to amazon data" in low,
                   signin_marker="ap_password" in low or "ap_email" in low)
        if state in ("blocked", "captcha", "signin", "verify", "not_found"):
            self.incident(phase=phase, asin=asin, slice=slice, tab=tab,
                          state=state, pages_in_slice=pages,
                          html_sha256=sha256((html or "").encode("utf-8")).hexdigest()[:16])

    def incident(self, **details) -> None:
        data = {"ts_utc": _utc(), **details, "prior_events": list(self._last)}
        self._append(self.incidents_path, data)
        self._counts["incidents"] += 1

    def close(self, *, outcome: str = "finished") -> None:
        self.event("run_end", outcome=outcome, diagnostics_write_errors=self._errors)
        summary = {"started_utc": self._started, "ended_utc": _utc(),
                   "outcome": outcome, "event_counts": dict(self._counts),
                   "states": dict(self._states), "http_statuses": dict(self._responses),
                   "incidents": self._counts["incidents"],
                   "diagnostics_write_errors": self._errors,
                   "interpretation": "Observations only; Amazon's internal block reason is unknown."}
        try:
            self.summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        except OSError:
            log.exception("Could not save diagnostics summary")
