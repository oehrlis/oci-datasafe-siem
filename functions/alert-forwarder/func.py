"""OCI Function: forward Data Safe events from OCI Streaming to a Splunk HEC.

Path: Data Safe emits an OCI Event (alert, assessment drift, control-plane
change) -> an Events rule writes it to a stream -> a Service Connector invokes
this function with a batch of stream messages -> the function posts one HEC
event per message.

Configuration (environment variables, all optional unless noted):

* ``DSIEM_HEC_URL_SECRET_OCID``, ``DSIEM_HEC_TOKEN_SECRET_OCID``: Vault secrets
  with the HEC base URL and token. Without the URL secret, or with the secret
  value ``PLACEHOLDER``, the function runs in log-only mode and says so.
* ``DSIEM_HEC_INDEX``: Splunk index, sent only when set.
* ``DSIEM_ENV_MAP``: JSON object compartment OCID -> environment label. Sets
  ``dsiem_env`` and the HEC source ``oci:datasafe:<env>``; unmapped
  compartments get ``unknown`` and a warning naming the OCID.
* ``DSIEM_TARGET_LOOKUP``: JSON object target OCID -> ``{"name", "type"}``,
  adds ``dsiem_target_name`` and ``dsiem_target_type``.
* ``DSIEM_HEC_TLS_VERIFY``: ``true`` (default) or ``false``.
* ``DSIEM_DEBUG``: ``true`` logs full event bodies (they can carry SQL text and
  user names); default ``false`` logs only the envelope.

A non-2xx HEC response raises, so the Service Connector retries the batch.
"""

from __future__ import annotations

import base64
import binascii
import io
import json
import logging
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger(__name__)

SOURCETYPE_ALERT = "oci:datasafe:alert"
SOURCETYPE_EVENT = "oci:datasafe:event"
ENV_UNKNOWN = "unknown"
PLACEHOLDER = "PLACEHOLDER"
HEC_PATH = "/services/collector/event"
HEC_TIMEOUT_SEC = 15

_TRUE = {"true", "yes", "1"}
_FALSE = {"false", "no", "0"}


class ConfigError(ValueError):
    """An environment variable holds a value the function does not accept."""


def parse_bool(name: str, raw: str | None, default: bool) -> bool:
    """Parse a boolean switch; an unknown spelling is an error, never a default."""
    if raw is None or raw.strip() == "":
        return default
    value = raw.strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    raise ConfigError(f"{name}={raw!r} is not one of true|false|yes|no|1|0")


def parse_json_object(name: str, raw: str | None) -> dict[str, Any]:
    """Parse a JSON object from an environment variable; anything else is an error."""
    if raw is None or raw.strip() == "":
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{name} is not valid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise ConfigError(f"{name} must be a JSON object")
    return value


@dataclass(frozen=True)
class Settings:
    """Function configuration, read once per container."""

    hec_url_secret_ocid: str = ""
    hec_token_secret_ocid: str = ""
    hec_index: str = ""
    env_map: dict[str, str] = field(default_factory=dict)
    target_lookup: dict[str, dict[str, str]] = field(default_factory=dict)
    tls_verify: bool = True
    debug: bool = False


def load_settings(environ: dict[str, str] | None = None) -> Settings:
    """Build the settings from the environment and report every problem at once."""
    env = os.environ if environ is None else environ
    problems: list[str] = []
    values: dict[str, Any] = {}
    for key, name, parser in (
        ("env_map", "DSIEM_ENV_MAP", parse_json_object),
        ("target_lookup", "DSIEM_TARGET_LOOKUP", parse_json_object),
    ):
        try:
            values[key] = parser(name, env.get(name))
        except ConfigError as exc:
            problems.append(str(exc))
    for key, name, default in (("tls_verify", "DSIEM_HEC_TLS_VERIFY", True), ("debug", "DSIEM_DEBUG", False)):
        try:
            values[key] = parse_bool(name, env.get(name), default)
        except ConfigError as exc:
            problems.append(str(exc))
    if problems:
        raise ConfigError("; ".join(problems))
    return Settings(
        hec_url_secret_ocid=env.get("DSIEM_HEC_URL_SECRET_OCID", "").strip(),
        hec_token_secret_ocid=env.get("DSIEM_HEC_TOKEN_SECRET_OCID", "").strip(),
        hec_index=env.get("DSIEM_HEC_INDEX", "").strip(),
        **values,
    )


def _decode_value(encoded: str) -> dict[str, Any]:
    """Decode one base64 stream message value; undecodable payloads are kept raw."""
    try:
        text = base64.b64decode(encoded, validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        logger.warning("stream message value is not base64 UTF-8, forwarded as raw")
        return {"raw": encoded}
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return {"raw": text}
    return value if isinstance(value, dict) else {"raw": value}


def decode_body(raw: bytes) -> list[dict[str, Any]]:
    """Decode a Service Connector request body into event objects.

    The connector sends a JSON array of stream messages whose ``value`` is base64
    JSON. A JSON object is accepted for manual invocations: either
    ``{"payload": [<messages>]}`` or a single event.
    """
    body = json.loads(raw or b"[]")
    if isinstance(body, list):
        messages = body
    elif isinstance(body, dict) and isinstance(body.get("payload"), list):
        messages = body["payload"]
    elif isinstance(body, dict):
        return [body] if body else []
    else:
        raise ValueError("request body is neither a JSON array nor an object")
    events = []
    for message in messages:
        encoded = message.get("value") if isinstance(message, dict) else None
        if not encoded:
            logger.warning("stream message without value skipped (offset=%s)", (message or {}).get("offset"))
            continue
        events.append(_decode_value(encoded))
    return events


def sourcetype_for(event_type: str) -> str:
    """Only a generated audit alert is an alert; every other type is a neutral event.

    The mapping is explicit: a substring test on "alert" would also promote
    configuration events such as alert policy changes.
    """
    return SOURCETYPE_ALERT if (event_type or "").lower().endswith("generateauditalert") else SOURCETYPE_EVENT


def _data(event: dict[str, Any]) -> dict[str, Any]:
    data = event.get("data")
    return data if isinstance(data, dict) else {}


def compartment_of(event: dict[str, Any]) -> str:
    """Compartment of a CloudEvent (``data.compartmentId``) or of a flat event."""
    for source in (_data(event), event):
        value = source.get("compartmentId")
        if isinstance(value, str) and value:
            return value
    return ""


def target_of(event: dict[str, Any]) -> str:
    """Target OCID: ``data.additionalDetails.targetId`` or a flat ``targetId``."""
    data = _data(event)
    details = data.get("additionalDetails") if isinstance(data.get("additionalDetails"), dict) else {}
    for value in (details.get("targetId"), event.get("targetId")):
        if isinstance(value, str) and value:
            return value
    return ""


def event_time(event: dict[str, Any]) -> float | None:
    """CloudEvent ``eventTime`` as epoch seconds, None when absent or unparseable."""
    raw = event.get("eventTime")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return round(parsed.timestamp(), 3)


def enrich(event: dict[str, Any], settings: Settings) -> dict[str, Any]:
    """Add ``dsiem_env`` and, for known targets, name and type. The input is not changed."""
    enriched = dict(event)
    compartment = compartment_of(event)
    env = settings.env_map.get(compartment) if compartment else None
    if not env:
        logger.warning(
            "dsiem_env unknown: compartment %r not in DSIEM_ENV_MAP (eventType=%s)",
            compartment or None,
            event.get("eventType", ""),
        )
        env = ENV_UNKNOWN
    enriched.setdefault("dsiem_env", env)
    meta = settings.target_lookup.get(target_of(event))
    if isinstance(meta, dict):
        enriched.setdefault("dsiem_target_name", meta.get("name", ""))
        enriched.setdefault("dsiem_target_type", meta.get("type", ""))
    return enriched


def hec_envelope(event: dict[str, Any], settings: Settings) -> dict[str, Any]:
    """Wrap one event in the HEC envelope."""
    enriched = enrich(event, settings)
    envelope: dict[str, Any] = {
        "event": enriched,
        "sourcetype": sourcetype_for(str(event.get("eventType", ""))),
        "source": f"oci:datasafe:{enriched['dsiem_env']}",
    }
    when = event_time(event)
    if when is not None:
        envelope["time"] = when
    host = enriched.get("dsiem_target_name") or _data(event).get("resourceName")
    if host:
        envelope["host"] = host
    if settings.hec_index:
        envelope["index"] = settings.hec_index
    return envelope


def hec_body(events: list[dict[str, Any]], settings: Settings) -> str:
    """Concatenated HEC envelopes, one per line."""
    return "\n".join(json.dumps(hec_envelope(e, settings), default=str, separators=(",", ":")) for e in events)


def hec_endpoint(base_url: str) -> str:
    """Accept the HEC base URL or the full event endpoint."""
    url = base_url.strip().rstrip("/")
    return url if url.endswith(HEC_PATH) else url + HEC_PATH


def post_events(session: Any, url: str, token: str, events: list[dict[str, Any]], settings: Settings) -> int:
    """POST all events in one request; raise on any non-2xx status."""
    response = session.post(
        hec_endpoint(url),
        data=hec_body(events, settings).encode("utf-8"),
        headers={"Authorization": f"Splunk {token}", "Content-Type": "application/json"},
        timeout=HEC_TIMEOUT_SEC,
        verify=settings.tls_verify,
    )
    if not 200 <= response.status_code < 300:
        raise RuntimeError(f"HEC returned {response.status_code}: {response.text[:300]}")
    return len(events)


_SECRET_CACHE: dict[str, str] = {}


def read_secret(client: Any, secret_ocid: str) -> str:
    """Read a Vault secret once per container."""
    if secret_ocid not in _SECRET_CACHE:
        bundle = client.get_secret_bundle(secret_id=secret_ocid)
        content = bundle.data.secret_bundle_content.content
        _SECRET_CACHE[secret_ocid] = base64.b64decode(content).decode("utf-8").strip()
    return _SECRET_CACHE[secret_ocid]


def log_only(events: list[dict[str, Any]], settings: Settings) -> None:
    """Log-only mode: no HEC configured. Every event is logged, bodies only in debug."""
    logger.warning("log-only mode: no HEC URL configured, %d events are logged and not forwarded", len(events))
    for event in events:
        envelope = hec_envelope(event, settings)
        if settings.debug:
            logger.info("event: %s", json.dumps(envelope, default=str))
        else:
            logger.info(
                "event: sourcetype=%s dsiem_env=%s eventType=%s target=%s",
                envelope["sourcetype"],
                envelope["event"]["dsiem_env"],
                event.get("eventType", ""),
                envelope.get("host") or target_of(event),
            )


def forward(raw: bytes, settings: Settings, secrets: Any, session: Any) -> dict[str, Any]:
    """Decode a connector batch and forward it. Returns the response document."""
    events = decode_body(raw)
    if settings.debug:
        logger.info("decoded %d events: %s", len(events), raw[:500])
    if not events:
        return {"status": "ok", "forwarded": 0}
    url = read_secret(secrets, settings.hec_url_secret_ocid) if settings.hec_url_secret_ocid else ""
    if not url or url.upper() == PLACEHOLDER:
        log_only(events, settings)
        return {"status": "ok", "forwarded": 0, "mode": "log_only", "logged": len(events)}
    token = read_secret(secrets, settings.hec_token_secret_ocid)
    count = post_events(session, url, token, events, settings)
    logger.info("forwarded %d events to the HEC", count)
    return {"status": "ok", "forwarded": count}


_RUNTIME: dict[str, Any] = {}


def _runtime() -> tuple[Settings, Any, Any]:
    """Settings, Vault client and HTTP session, built once per container."""
    if not _RUNTIME:
        import oci  # imported lazily: not needed by the offline tests
        import requests

        signer = oci.auth.signers.get_resource_principals_signer()
        _RUNTIME["settings"] = load_settings()
        _RUNTIME["secrets"] = oci.secrets.SecretsClient(config={}, signer=signer)
        _RUNTIME["session"] = requests.Session()
    return _RUNTIME["settings"], _RUNTIME["secrets"], _RUNTIME["session"]


def handler(ctx: Any, data: io.BytesIO | None = None) -> Any:
    """OCI Functions entry point."""
    from fdk import response  # provided by the Functions runtime

    settings, secrets, session = _runtime()
    result = forward(data.getvalue() if data else b"", settings, secrets, session)
    return response.Response(ctx, response_data=json.dumps(result), headers={"Content-Type": "application/json"})
