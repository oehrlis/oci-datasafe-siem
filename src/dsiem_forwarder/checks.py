"""Late-record recount (FR-3) and audit trail health evaluation (FR-8)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .cloud import AuditApi
from .partition import Partition
from .reading import iter_pages
from .state import WindowRecord
from .timefmt import parse_ts

FREE_LIMIT_TEXT = "free monthly limit"
NOT_STARTED_GRACE = timedelta(hours=24)


class _PageCap(Exception):
    pass


@dataclass
class RecountResult:
    result: str  # nothing | clean | late | fewer | inconclusive
    difference: int = 0
    window: WindowRecord | None = None
    counted: int | None = None

    def to_json(self) -> dict[str, Any]:
        return {"result": self.result, "difference": self.difference}


def pick_recount_window(
    windows: list[WindowRecord], now: datetime, min_age_sec: int, fingerprint: str, done: set[tuple[str, str]]
) -> WindowRecord | None:
    """Newest committed window old enough, comparable and not yet recounted in this process."""
    limit = now - timedelta(seconds=min_age_sec)
    for window in reversed(windows):
        if (window.start, window.end) in done:
            continue
        if parse_ts(window.end) > limit:
            continue
        if window.partition != fingerprint:
            continue
        return window
    return None


def count_recount_windows(
    windows: list[WindowRecord], now: datetime, min_age_sec: int, fingerprint: str, done: set[tuple[str, str]]
) -> int:
    """Number of windows ``pick_recount_window`` could still return: the denominator of the recount coverage."""
    limit = now - timedelta(seconds=min_age_sec)
    return sum(
        1 for w in windows if (w.start, w.end) not in done and parse_ts(w.end) <= limit and w.partition == fingerprint
    )


def recount(
    api: AuditApi,
    compartment_id: str,
    partition: Partition,
    window: WindowRecord,
    page_limit: int,
    max_pages: int,
) -> RecountResult:
    """Count the records of a closed window again and compare with the stored count."""
    start, end = parse_ts(window.start), parse_ts(window.end)
    counted = 0
    pages = 0

    def guard() -> None:
        if pages >= max_pages:
            raise _PageCap

    try:
        for group in partition.groups:
            for records in iter_pages(api, compartment_id, group, start, end, page_limit, guard):
                pages += 1
                counted += len(records)
    except _PageCap:
        # Another page would be needed: only a complete read gives a verdict.
        return RecountResult("inconclusive", 0, window, counted)
    difference = counted - window.count
    if difference > 0:
        return RecountResult("late", difference, window, counted)
    if difference < 0:
        return RecountResult("fewer", difference, window, counted)
    return RecountResult("clean", 0, window, counted)


def classify_trail(trail: dict[str, Any], now: datetime) -> str | None:
    """Return the notice name for a trail that needs attention, or None."""
    status = str(trail.get("status", "")).upper()
    details = str(trail.get("lifecycleDetails", "")).lower()
    if status == "STOPPED" and FREE_LIMIT_TEXT in details:
        return "trail_free_limit_stop"
    if status == "NOT_STARTED":
        created = trail.get("timeCreated")
        try:
            age_ok = created is None or now - parse_ts(str(created)) > NOT_STARTED_GRACE
        except ValueError:
            age_ok = True
        return "trail_not_started" if age_ok else None
    if status == "STOPPED":
        return "trail_stopped"
    return None
