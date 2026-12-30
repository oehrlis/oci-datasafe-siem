"""The HEC envelope of an audit record, shared by the forwarder and the rejected-list tool."""

from __future__ import annotations

import contextlib
from typing import Any

from .timefmt import epoch_seconds, parse_ts


def hec_source(environment: str) -> str:
    """HEC ``source`` value for every event of a forwarder in ``environment``."""
    return f"oci:datasafe:{environment}"


def audit_envelope(
    record: dict[str, Any],
    environment: str,
    sourcetype: str,
    index: str | None = None,
    forwarder: str | None = None,
) -> dict[str, Any]:
    """Envelope for one audit record.

    ``time`` comes from ``auditEventTime`` and is left out when that field is missing or invalid (Splunk then
    uses the receive time); labels already present in the record are kept.
    """
    event = dict(record)
    event.setdefault("dsiem_env", environment)
    if forwarder:
        event.setdefault("dsiem_forwarder", forwarder)
    envelope: dict[str, Any] = {}
    event_time = record.get("auditEventTime")
    if event_time:
        with contextlib.suppress(ValueError):
            envelope["time"] = epoch_seconds(parse_ts(str(event_time)))
    if record.get("targetName"):
        envelope["host"] = record["targetName"]
    envelope["source"] = hec_source(environment)
    envelope["sourcetype"] = sourcetype
    if index:
        envelope["index"] = index
    envelope["event"] = event
    return envelope
