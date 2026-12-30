"""Delivery to a Splunk HTTP Event Collector.

Status handling follows the public HEC documentation:

* 200 with the JSON body code 0: accepted
* 401/403 token problem: fatal (``HecAuthError``)
* 408, 429, 500, 502, 503, 504, connection errors: retried without limit with
  exponential back-off (this is the back-pressure)
* 400, 413 and any other status, including 404, a redirect (never followed)
  and a 200 without success code: the batch is split in halves until the
  offending single events are found; those are handed to the park callback
* a series of rejections is not a poison record but a HEC or configuration
  problem: when every event of a batch, or ``reject_stop`` events in a row, are
  rejected, delivery stops with ``HecRejectSeries`` before anything of that
  batch is parked
"""

from __future__ import annotations

import json
import logging
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import requests

from .timefmt import Clock, StopSignal

log = logging.getLogger("dsiem.hec")

TRANSIENT_STATUS = {408, 429, 500, 502, 503, 504}
AUTH_STATUS = {401, 403}
EVENT_PATH = "/services/collector/event"
HOST_REDACTED = "<host redacted>"


class HecAuthError(Exception):
    """The HEC rejected the token. Retrying cannot help."""


class HecRejectSeries(Exception):
    """The HEC rejected a whole batch or a series of events; the window must not be committed."""


class ShutdownRequested(Exception):
    """A stop was requested while waiting; the current window must not be committed."""


@dataclass
class HecResult:
    status: int
    text: str

    @property
    def accepted(self) -> bool:
        """HTTP 200 with the HEC success body ``{"code": 0}``; a 200 from a proxy or portal is no acceptance."""
        if self.status != 200:
            return False
        try:
            body = json.loads(self.text)
        except ValueError:
            return False
        return isinstance(body, dict) and body.get("code") == 0


def event_endpoint(base_url: str) -> str:
    """Accept the HEC base URL or the full event endpoint (the secret is shared with the alert function)."""
    url = base_url.strip().rstrip("/")
    return url if url.endswith(EVENT_PATH) else url + EVENT_PATH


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
        self.url = event_endpoint(base_url)
        self.timeout = timeout
        self.verify = verify
        self.session = session or requests.Session()
        self.session.headers.update({"Authorization": f"Splunk {token}", "Content-Type": "application/json"})
        self._hostname = urlparse(self.url).hostname or ""

    @property
    def redacted_url(self) -> str:
        """Scheme and port only: the HEC URL comes from the Vault and its host stays out of the logs."""
        parsed = urlparse(self.url)
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        return f"{parsed.scheme}://{HOST_REDACTED}:{port}"

    def redact(self, text: str) -> str:
        return text.replace(self._hostname, HOST_REDACTED) if self._hostname else text

    def post(self, body: bytes) -> HecResult:
        """Send one body. Connection problems and timeouts are reported as status 0. Redirects are not followed."""
        try:
            response = self.session.post(
                self.url, data=body, timeout=self.timeout, verify=self.verify, allow_redirects=False
            )
        except requests.RequestException as exc:
            return HecResult(0, self.redact(f"{type(exc).__name__}: {exc}"))
        # A proxy error page or a redirect body can name the host; it ends up in logs and park objects.
        return HecResult(response.status_code, self.redact(response.text))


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
        reject_stop: int = 50,
    ) -> None:
        self.client = client
        self.max_bytes = max_bytes
        self.retry_max_sec = retry_max_sec
        self.clock = clock
        self.stop = stop
        self.park = park
        self.on_progress = on_progress or (lambda: None)
        self.reject_stop = reject_stop
        self.counters = DeliveryCounters()
        self._pending: list[_Item] = []
        self._pending_bytes = 0
        self._rng = random.Random()
        self._rejected_in_a_row = 0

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
        rejected: list[tuple[_Item, HecResult]] = []
        self._deliver(items, rejected, top=True)
        if len(items) > 1 and len(rejected) == len(items):
            status = rejected[-1][1].status
            raise HecRejectSeries(f"HEC rejected all {len(items)} events of a batch (last HTTP {status})")
        # Parking only after the batch is known not to be a rejection series: a stopped pass leaves no park objects.
        for item, result in rejected:
            self.park(item.record, result.status, result.text)
            self.counters.rejected += 1
        self.on_progress()

    def discard(self) -> None:
        """Drop events not yet sent (shutdown or failed pass; the window is re-read)."""
        self._pending, self._pending_bytes = [], 0

    def _deliver(self, items: list[_Item], rejected: list[tuple[_Item, HecResult]], top: bool = False) -> None:
        body = b"\n".join(item.body for item in items)
        result = self._post_with_retry(body)
        if result.accepted:
            self.counters.accepted += len(items)
            self._rejected_in_a_row = 0
            return
        if result.status in AUTH_STATUS:
            raise HecAuthError(f"HEC rejected the token: HTTP {result.status}")
        if top and result.status not in (400, 413):
            message = "HEC answered 200 without success code" if result.status == 200 else "unexpected HEC status"
            log.warning(
                f"{message}, isolating batch",
                extra={"hec_status": result.status, "hec_body": result.text[:300], "events": len(items)},
            )
        if len(items) == 1:
            rejected.append((items[0], result))
            self._rejected_in_a_row += 1
            if self._rejected_in_a_row >= self.reject_stop:
                raise HecRejectSeries(
                    f"HEC rejected {self._rejected_in_a_row} events in a row (last HTTP {result.status}, "
                    f"DSIEM_HEC_REJECT_STOP={self.reject_stop})"
                )
            return
        middle = len(items) // 2
        self._deliver(items[:middle], rejected)
        self._deliver(items[middle:], rejected)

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
