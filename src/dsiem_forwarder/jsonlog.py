"""Structured JSON logging with secret redaction and an optional OCI Logging shipper."""

from __future__ import annotations

import collections
import json
import logging
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import IO, Any

from .timefmt import format_ts

LOGGER_NAME = "dsiem"
_RESERVED = set(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    """One JSON object per line: ``ts``, ``level``, ``msg``, ``forwarder`` plus context fields."""

    def __init__(self, forwarder: str, secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self.forwarder = forwarder
        self._secrets: list[str] = [s for s in secrets if s]

    def add_secret(self, value: str | None) -> None:
        """Register a value that must never appear in a log line."""
        if value and value not in self._secrets:
            self._secrets.append(value)

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": format_ts(datetime.fromtimestamp(record.created, UTC)),
            "level": record.levelname,
            "msg": record.getMessage(),
            "forwarder": self.forwarder,
        }
        for key, value in vars(record).items():
            if key not in _RESERVED and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["trace"] = self.formatException(record.exc_info)
        line = json.dumps(payload, default=str, ensure_ascii=False)
        for secret in self._secrets:
            line = line.replace(secret, "***")
        return line


class LogShipper:
    """Bounded queue plus background sender for OCI Logging ``PutLogs``.

    The main loop only appends to a deque; a full queue drops the oldest line
    and counts it. Sending happens in batches of at most 100 lines or every
    five seconds, whichever comes first.
    """

    MAX_QUEUE = 1000
    MAX_BATCH = 100
    INTERVAL_SEC = 5.0

    def __init__(self, send: Callable[[list[str]], None], source: str) -> None:
        self._send = send
        self._source = source
        self._queue: collections.deque[str] = collections.deque()
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stopping = threading.Event()
        self._thread = threading.Thread(target=self._run, name="log-shipper", daemon=True)
        self.dropped = 0
        self.errors = 0

    def start(self) -> None:
        self._thread.start()

    def offer(self, line: str) -> None:
        with self._lock:
            if len(self._queue) >= self.MAX_QUEUE:
                self._queue.popleft()
                self.dropped += 1
            self._queue.append(line)
            if len(self._queue) >= self.MAX_BATCH:
                self._wake.set()

    def _take(self) -> list[str]:
        with self._lock:
            batch = [self._queue.popleft() for _ in range(min(self.MAX_BATCH, len(self._queue)))]
        return batch

    def _ship_once(self) -> bool:
        batch = self._take()
        if not batch:
            return False
        try:
            self._send(batch)
        except Exception as exc:  # noqa: BLE001 - shipping must never break the forwarder
            self.errors += 1
            self.dropped += len(batch)
            sys.stderr.write(json.dumps({"level": "ERROR", "msg": f"log export failed: {exc}"}) + "\n")
        return True

    def _run(self) -> None:
        while not self._stopping.is_set():
            self._wake.wait(self.INTERVAL_SEC)
            self._wake.clear()
            while self._ship_once():
                if self._stopping.is_set():
                    break

    def flush_and_stop(self, timeout: float = 5.0) -> None:
        """Stop the thread and send what is left, bounded by ``timeout`` seconds."""
        self._stopping.set()
        self._wake.set()
        if self._thread.is_alive():
            self._thread.join(timeout)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and self._ship_once():
            pass


class ShipperHandler(logging.Handler):
    """Logging handler that hands formatted lines to a ``LogShipper``."""

    def __init__(self, shipper: LogShipper) -> None:
        super().__init__()
        self.shipper = shipper

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.shipper.offer(self.format(record))
        except Exception:  # noqa: BLE001
            self.handleError(record)


def setup_logging(forwarder: str, level: str = "INFO", stream: IO[str] | None = None) -> JsonFormatter:
    """Install the JSON stdout handler on the ``dsiem`` logger and return its formatter."""
    logger = logging.getLogger(LOGGER_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    formatter = JsonFormatter(forwarder)
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False
    return formatter


def attach_shipper(shipper: LogShipper, formatter: JsonFormatter) -> None:
    handler = ShipperHandler(shipper)
    handler.setFormatter(formatter)
    logging.getLogger(LOGGER_NAME).addHandler(handler)


def log_entry_id() -> str:
    return uuid.uuid4().hex
