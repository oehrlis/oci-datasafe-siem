"""UTC timestamp helpers and an injectable clock."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta


def parse_ts(value: str) -> datetime:
    """Parse an ISO-8601 timestamp into an aware UTC datetime.

    Accepts a trailing ``Z`` and any precision the standard library handles.
    A value without zone information is taken as UTC.
    """
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def truncate_ms(moment: datetime) -> datetime:
    """Drop sub-millisecond precision."""
    return moment.replace(microsecond=(moment.microsecond // 1000) * 1000)


def format_ts(moment: datetime) -> str:
    """Format as ``YYYY-MM-DDTHH:MM:SS.mmmZ`` (UTC, millisecond precision)."""
    utc = moment.astimezone(UTC)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"


def epoch_seconds(moment: datetime) -> float:
    """Epoch seconds rounded to milliseconds."""
    return round(moment.timestamp(), 3)


class StopSignal:
    """Shutdown flag that waits can be interrupted by."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def set(self) -> None:
        self._event.set()

    def is_set(self) -> bool:
        return self._event.is_set()

    def wait(self, seconds: float) -> bool:
        """Wait up to ``seconds``; return True when the stop was requested."""
        return self._event.wait(max(0.0, seconds))


class Clock:
    """Wall clock. Tests replace it with a controllable fake."""

    def now(self) -> datetime:
        return datetime.now(UTC)

    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float, stop: StopSignal) -> bool:
        """Sleep in steps of at most one second; return True when stopped."""
        deadline = self.monotonic() + max(0.0, seconds)
        while True:
            remaining = deadline - self.monotonic()
            if remaining <= 0:
                return stop.is_set()
            if stop.wait(min(1.0, remaining)):
                return True


ONE_DAY = timedelta(days=1)
