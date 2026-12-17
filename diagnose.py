"""Read-only analysis of a locally saved run's metadata-only diagnostics.

Run: python diagnose.py "output/Amazon run YYYY-MM-DD HHMMSS/diagnostics"
Never sends diagnostics anywhere; emits an evidence-based report, not a claim about
Amazon's private block detection or a prescription for bypassing it.
"""
from __future__ import annotations

from collections import Counter, deque
from datetime import datetime
import json
from pathlib import Path
import sys


def load_jsonl(path: Path):
    if not path.exists():
        return []
    result = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                result.append(json.loads(line))
            except json.JSONDecodeError:
                print(f"Warning: incomplete JSON line skipped in {path.name}", file=sys.stderr)
    return result


def report(folder: Path) -> str:
    folder = folder / "diagnostics" if not (folder / "events.jsonl").exists() else folder
    events = load_jsonl(folder / "events.jsonl")
    incidents = load_jsonl(folder / "incidents.jsonl")
    if not events:
        raise FileNotFoundError(f"No events.jsonl found in {folder}")
    counts = Counter(e.get("kind", "unknown") for e in events)
    statuses = Counter(e.get("status") for e in events if e.get("kind") == "http_response")
    states = Counter(e.get("state") for e in events if e.get("kind") == "page_state")
    out = [f"Run diagnostics: {folder}",
           f"Window: {events[0]['ts_utc']} to {events[-1]['ts_utc']}",
           f"Requests reserved: {counts['page_reserved']} parallel; "
           f"{counts['page_request']} initial sequential; "
           f"{counts['load_more_request']} next-page sequential",
           f"Observed HTTP status codes: {dict(sorted(statuses.items()))}",
           f"Observed page states: {dict(sorted(states.items()))}",
           f"Incidents: {len(incidents)}; browser exceptions: {counts['browser_error']}; "
           f"network failures: {counts['network_failure']}; load-more no-growth: "
           f"{counts['load_more_no_growth']}",
           f"Hourly budget holds: {counts['hourly_limit']}; daily budget stops: "
           f"{counts['daily_limit']}"]
    for n, inc in enumerate(incidents, 1):
        prior = inc.get("prior_events", [])
        status_rows = [p for p in prior if p.get("kind") == "http_response"]
        page_rows = [p for p in prior if p.get("kind") in ("page_reserved", "page_state")]
        out.extend(["", f"Incident {n} at {inc.get('ts_utc', '?')}:",
                    f"  Observed: {inc.get('state', '?')} ({inc.get('phase', '?')}); "
                    f"ASIN: {inc.get('asin', '?')}; slice: {inc.get('slice', '?')}; "
                    f"tab: {inc.get('tab', '?')}",
                    f"  HTTP status attached: {inc.get('http_status', 'none')}; "
                    f"recent response statuses: {[r.get('status') for r in status_rows]}",
                    f"  Recent page reservations/states: {len(page_rows)} "
                    f"(of {len(prior)} prior diagnostic events)"])
    out.extend(["", "These records show what the scraper observed. They cannot establish "
                "Amazon's internal blocking cause; browser actions and third-party requests "
                "may not appear in these counters."])
    return "\n".join(out)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        sys.exit(2)
    print(report(Path(sys.argv[1])))
