"""Persistent forwarder position in Object Storage, written conditionally."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from .cloud import ApiError, ObjectStore, PreconditionFailed
from .timefmt import Clock, StopSignal, format_ts, parse_ts

log = logging.getLogger("dsiem.state")

SCHEMA_VERSION = 1
WRITE_ATTEMPTS = 10


class StateConflict(Exception):
    """Another process wrote the state object (HTTP 412). Fatal, exit code 4."""


class StateFormatError(Exception):
    """The state object cannot be used (unknown schema or invalid content). Fatal at start-up."""


class StateWriteFailed(Exception):
    """The state object could not be written after all attempts; the pass fails."""


@dataclass
class WindowRecord:
    start: str
    end: str
    count: int
    partition: str

    def to_json(self) -> dict[str, Any]:
        return {"from": self.start, "to": self.end, "count": self.count, "partition": self.partition}

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> WindowRecord:
        return cls(str(data["from"]), str(data["to"]), int(data["count"]), str(data.get("partition", "")))


@dataclass
class ForwarderState:
    position: datetime
    forwarder: str
    delivered_total: int = 0
    rejected_total: int = 0
    windows: list[WindowRecord] = field(default_factory=list)
    written_at: str | None = None

    def to_bytes(self, written_at: datetime) -> bytes:
        payload = {
            "schema": SCHEMA_VERSION,
            "forwarder": self.forwarder,
            "written_at": format_ts(written_at),
            "position": format_ts(self.position),
            "delivered_total": self.delivered_total,
            "rejected_total": self.rejected_total,
            "windows": [w.to_json() for w in self.windows],
        }
        return json.dumps(payload, indent=1).encode("utf-8")

    @classmethod
    def from_bytes(cls, data: bytes) -> ForwarderState:
        try:
            payload = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise StateFormatError(f"state object is not JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise StateFormatError("state object is not a JSON object")
        schema = payload.get("schema")
        if not isinstance(schema, int) or schema < 1:
            raise StateFormatError(f"state object has no valid schema field: {schema!r}")
        if schema > SCHEMA_VERSION:
            raise StateFormatError(f"state schema {schema} is newer than supported ({SCHEMA_VERSION})")
        try:
            return cls(
                position=parse_ts(payload["position"]),
                forwarder=str(payload.get("forwarder", "")),
                delivered_total=int(payload.get("delivered_total", 0)),
                rejected_total=int(payload.get("rejected_total", 0)),
                windows=[WindowRecord.from_json(w) for w in payload.get("windows", [])],
                written_at=payload.get("written_at"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise StateFormatError(f"state object is invalid: {exc}") from exc


class StateStore:
    """Single-writer access to ``<prefix>position.json``."""

    def __init__(self, store: ObjectStore, prefix: str, clock: Clock, stop: StopSignal) -> None:
        self.store = store
        self.name = f"{prefix}position.json"
        self.clock = clock
        self.stop = stop
        self.etag: str | None = None

    def load(self) -> ForwarderState | None:
        found = self.store.get(self.name)
        if found is None:
            self.etag = None
            return None
        data, etag = found
        state = ForwarderState.from_bytes(data)
        self.etag = etag
        return state

    def save(self, state: ForwarderState) -> None:
        """Write conditionally; 412 raises ``StateConflict`` without retry."""
        data = state.to_bytes(self.clock.now())
        delay = 1.0
        for attempt in range(1, WRITE_ATTEMPTS + 1):
            try:
                if self.etag is None:
                    self.etag = self.store.put(self.name, data, if_none_match="*")
                else:
                    self.etag = self.store.put(self.name, data, if_match=self.etag)
                return
            except PreconditionFailed as exc:
                raise StateConflict(
                    f"state object {self.name} was written by another process ({exc}); stopping"
                ) from exc
            except ApiError as exc:
                log.warning("state write failed", extra={"attempt": attempt, "error": str(exc)})
                if attempt == WRITE_ATTEMPTS or self.clock.sleep(delay, self.stop):
                    raise StateWriteFailed(str(exc)) from exc
                delay = min(delay * 2, 30.0)


def rejected_object_name(prefix: str, moment: datetime) -> str:
    """``<prefix>rejected/<UTC date>/<UTC time>-<8 hex>.json``."""
    return (
        f"{prefix}rejected/{moment:%Y-%m-%d}/{moment:%H%M%S}{moment.microsecond // 1000:03d}-{os.urandom(4).hex()}.json"
    )


def rejected_payload(record: dict[str, Any], status: int, response: str, moment: datetime) -> bytes:
    payload = {
        "rejected_at": format_ts(moment),
        "hec_status": status,
        "hec_response": response[:1000],
        "record": record,
    }
    return json.dumps(payload).encode("utf-8")


def as_dict(state: ForwarderState) -> dict[str, Any]:
    return asdict(state)
