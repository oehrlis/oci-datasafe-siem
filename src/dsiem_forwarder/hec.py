"""Delivery to a Splunk HTTP Event Collector.

Status handling follows the public HEC documentation:

* 200 accepted
* 401/403 token problem: fatal (``HecAuthError``)
* 429, 500, 502, 503, 504, connection errors: retried without limit with
  exponential back-off (this is the back-pressure)
* 400, 413 and any other status: the batch is split in halves until the
  offending single events are found; those are handed to the park callback
"""

from __future__ import annotations

import json
import logging
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import requests

from .timefmt import Clock, StopSignal

log = logging.getLogger("dsiem.hec")

TRANSIENT_STATUS = {429, 500, 502, 503, 504}
AUTH_STATUS = {401, 403}
EVENT_PATH = "/services/collector/event"


class HecAuthError(Exception):
    """The HEC rejected the token. Retrying cannot help."""


class ShutdownRequested(Exception):
    """A stop was requested while waiting; the current window must not be committed."""


@dataclass
class HecResult:
    status: int
    text: str


@dataclass
class DeliveryCounters:
    accepted: int = 0
    rejected: int = 0
    retries: int = 0
    requests: int = 0
    bytes_sent: int = 0
    seconds: float = 0.0


ParkCallback = Callable[[dict[str, Any], int, str], None]


@dataclass
class _Item:
    body: bytes
    record: dict[str, Any] = field(repr=False)


class HecClient:
    """Thin HTTP client: one POST per call, no retry."""

    def __init__(
        self,
        base_url: str,
        token: str,
        timeout: float,
        verify: bool | str = True,
        session: requests.Session | None = None,
    ) -> None:
        self.url = base_url.rstrip("/") + EVENT_PATH
        self.timeout = timeout
        self.verify = verify
        self.session = session or requests.Session()
        self.session.headers.update({"Authorization": f"Splunk {token}", "Content-Type": "application/json"})

    @property
    def host(self) -> str:
        return requests.utils.urlparse(self.url).netloc

    def post(self, body: bytes) -> HecResult:
        """Send one body. Connection problems and timeouts are reported as status 0."""
        try:
            response = self.session.post(self.url, data=body, timeout=self.timeout, verify=self.verify)
        except requests.RequestException as exc:
            return HecResult(0, f"{type(exc).__name__}: {exc}")
        return HecResult(response.status_code, response.text)


def encode_event(envelope: dict[str, Any]) -> bytes:
    return json.dumps(envelope, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")


class BatchSender:
    """Packs events into bodies of at most ``max_bytes`` and delivers them reliably."""

    def __init__(
        self,
        client: HecClient,
        max_bytes: int,
        retry_max_sec: float,
        clock: Clock,
        stop: StopSignal,
        park: ParkCallback,
        on_progress: Callable[[], None] | None = None,
    ) -> None:
        self.client = client
        self.max_bytes = max_bytes
        self.retry_max_sec = retry_max_sec
        self.clock = clock
        self.stop = stop
        self.park = park
        self.on_progress = on_progress or (lambda: None)
        self.counters = DeliveryCounters()
        self._pending: list[_Item] = []
        self._pending_bytes = 0
        self._rng = random.Random()

    def add(self, envelope: dict[str, Any], record: dict[str, Any]) -> None:
        body = encode_event(envelope)
        if self._pending and self._pending_bytes + len(body) + 1 > self.max_bytes:
            self.flush()
        self._pending.append(_Item(body, record))
        self._pending_bytes += len(body) + 1

    def flush(self) -> None:
        if not self._pending:
            return
        items, self._pending, self._pending_bytes = self._pending, [], 0
        self._deliver(items)
        self.on_progress()

    def discard(self) -> None:
        """Drop events not yet sent (shutdown or failed pass; the window is re-read)."""
        self._pending, self._pending_bytes = [], 0

    def _deliver(self, items: list[_Item]) -> None:
        body = b"\n".join(item.body for item in items)
        result = self._post_with_retry(body)
        if result.status == 200:
            self.counters.accepted += len(items)
            return
        if result.status in AUTH_STATUS:
            raise HecAuthError(f"HEC rejected the token: HTTP {result.status}")
        if result.status not in (400, 413):
            log.warning(
                "unexpected HEC status, isolating batch",
                extra={"hec_status": result.status, "hec_body": result.text[:300], "events": len(items)},
            )
        if len(items) == 1:
            self.park(items[0].record, result.status, result.text)
            self.counters.rejected += 1
            return
        middle = len(items) // 2
        self._deliver(items[:middle])
        self._deliver(items[middle:])

    def _post_with_retry(self, body: bytes) -> HecResult:
        delay = 1.0
        while True:
            if self.stop.is_set():
                # Never start a new request after a stop; the request in flight has finished.
                raise ShutdownRequested("stop requested before HEC request")
            started = self.clock.monotonic()
            result = self.client.post(body)
            self.counters.seconds += self.clock.monotonic() - started
            self.counters.requests += 1
            self.counters.bytes_sent += len(body)
            if result.status != 0 and result.status not in TRANSIENT_STATUS:
                return result
            self.counters.retries += 1
            wait = min(delay, self.retry_max_sec) * (1 + self._rng.uniform(0, 0.2))
            log.warning(
                "HEC transient failure, retrying",
                extra={"hec_status": result.status, "hec_body": result.text[:300], "retry_in_sec": round(wait, 2)},
            )
            self.on_progress()
            if self.clock.sleep(wait, self.stop):
                raise ShutdownRequested("stop requested during HEC back-off")
            delay = min(delay * 2, self.retry_max_sec)

    def send_once(self, envelope: dict[str, Any]) -> HecResult:
        """Single attempt for heartbeats and notices; the caller decides what a failure means."""
        result = self.client.post(encode_event(envelope))
        if result.status in AUTH_STATUS:
            raise HecAuthError(f"HEC rejected the token: HTTP {result.status}")
        return result
