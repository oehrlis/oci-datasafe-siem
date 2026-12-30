"""OCI Function: forward Data Safe events from OCI Streaming to a Splunk HEC.

Path: Data Safe emits an OCI Event (alert, assessment drift, control-plane
change) -> an Events rule writes it to a stream -> a Service Connector invokes
this function with a batch of stream messages -> the function posts one HEC
event per message.

Configuration (environment variables, all optional unless noted):

* ``DSIEM_HEC_URL_SECRET_OCID``, ``DSIEM_HEC_TOKEN_SECRET_OCID`` (required
  unless ``DSIEM_LOG_ONLY=true``): Vault secrets with the HEC base URL and
  token. A missing URL secret, an empty value or the value ``PLACEHOLDER`` is
  an error: the invocation fails and the batch stays in the stream.
* ``DSIEM_LOG_ONLY``: ``true`` logs the events instead of forwarding them; the
  only way to run without a HEC. Default ``false``.
* ``DSIEM_HEC_INDEX``: Splunk index, sent only when set.
* ``DSIEM_ENV_MAP``: JSON object compartment OCID -> environment label. Sets
  ``dsiem_env`` and the HEC source ``oci:datasafe:<env>``; unmapped
  compartments get ``unknown`` and a warning naming the OCID.
* ``DSIEM_TARGET_LOOKUP``: JSON object target OCID -> ``{"name", "type"}``,
  adds ``dsiem_target_name`` and ``dsiem_target_type``.
* ``DSIEM_HEC_TLS_VERIFY``: ``true`` (default) or ``false``. The HEC URL must
  use https unless this is ``false``.
* ``DSIEM_DEBUG``: ``true`` logs full event bodies (they can carry SQL text and
  user names); default ``false`` logs only the envelope.

HEC responses: 400 and 413 split the batch in halves until the rejected single
events are found; each is dropped with an error log line (event ID and status).
401 and 403 drop the cached secrets and retry once with freshly read values
(token rotation). Only HTTP 200 with the body ``{"code": 0}`` is a delivery
(the forwarder's rule); every other answer - 429, 5xx, another 2xx, a 200
without success code, a redirect (never followed) - and every connection error
raises, so the Service Connector retries the batch.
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
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

SOURCETYPE_ALERT = "oci:datasafe:alert"
SOURCETYPE_EVENT = "oci:datasafe:event"
ENV_UNKNOWN = "unknown"
PLACEHOLDER = "PLACEHOLDER"
HEC_PATH = "/services/collector/event"
HEC_TIMEOUT_SEC = 15
# Statuses that reject the content of the batch, not the delivery path: the
# batch is split until the rejected single events are found.
HEC_REJECT_STATUSES = (400, 413)
# Statuses that may mean a rotated token: the secrets are read again once.
HEC_AUTH_STATUSES = (401, 403)

_TRUE = {"true", "yes", "1"}
_FALSE = {"false", "no", "0"}


class ConfigError(ValueError):
    """An environment variable or a secret holds a value the function does not accept."""


class HecError(RuntimeError):
    """The HEC did not accept the batch; the invocation fails and the connector retries."""


class HecAuthError(HecError):
    """The HEC refused the token (401 or 403)."""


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
    log_only: bool = False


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
    for key, name, default in (
        ("tls_verify", "DSIEM_HEC_TLS_VERIFY", True),
        ("debug", "DSIEM_DEBUG", False),
        ("log_only", "DSIEM_LOG_ONLY", False),
    ):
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
    try:
        body = json.loads(raw or b"[]")
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"request body is not JSON: {exc}") from exc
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


def check_hec_url(url: str, tls_verify: bool) -> str | None:
    """Return a problem description for a HEC base URL, or None when it is usable.

    Same rule as the forwarder (``dsiem_forwarder.settings.check_hec_url``):
    https, unless certificate verification is switched off explicitly. The
    description never contains the URL itself.
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        return "must be an absolute URL like https://host:8088"
    if parsed.scheme != "https" and tls_verify:
        return "must use https unless DSIEM_HEC_TLS_VERIFY=false"
    return None


def event_id(event: dict[str, Any]) -> str:
    """CloudEvent ID for log lines; never the event body."""
    value = event.get("eventID") or event.get("eventId") or event.get("id")
    return str(value) if value else "unknown"


def _post(session: Any, url: str, token: str, events: list[dict[str, Any]], settings: Settings) -> Any:
    try:
        return session.post(
            hec_endpoint(url),
            data=hec_body(events, settings).encode("utf-8"),
            headers={"Authorization": f"Splunk {token}", "Content-Type": "application/json"},
            timeout=HEC_TIMEOUT_SEC,
            verify=settings.tls_verify,
            allow_redirects=False,
        )
    except Exception as exc:  # any transport failure: the connector retries the batch
        # The exception text of the HTTP client names host and port; the class name is enough here.
        raise HecError(f"HEC not reachable: {type(exc).__name__}") from exc


def hec_accepted(response: Any) -> bool:
    """HTTP 200 with the HEC success body ``{"code": 0}``, the same rule as the forwarder.

    A 200 from a proxy or a login portal, any other 2xx and a redirect are no acceptance.
    """
    if response.status_code != 200:
        return False
    try:
        body = json.loads(response.text)
    except ValueError:
        return False
    return isinstance(body, dict) and body.get("code") == 0


def post_events(session: Any, url: str, token: str, events: list[dict[str, Any]], settings: Settings) -> int:
    """POST the events, drop single events the HEC rejects as content. Returns the number accepted.

    400 and 413 split the batch in halves until single events remain; a rejected
    single event is dropped with an error line (event ID, status, HEC reply). 401
    and 403 raise :class:`HecAuthError`; every other answer that is not an
    acceptance (:func:`hec_accepted`) raises :class:`HecError`, so the connector
    retries the batch.
    """
    response = _post(session, url, token, events, settings)
    status = response.status_code
    if hec_accepted(response):
        return len(events)
    if status in HEC_AUTH_STATUSES:
        raise HecAuthError(f"HEC refused the token: status {status}")
    if status in HEC_REJECT_STATUSES:
        if len(events) == 1:
            event = events[0]
            logger.error(
                "HEC rejected event, dropped: eventID=%s eventType=%s status=%d reply=%s",
                event_id(event),
                event.get("eventType", ""),
                status,
                response.text[:200],
            )
            return 0
        half = len(events) // 2
        return post_events(session, url, token, events[:half], settings) + post_events(
            session, url, token, events[half:], settings
        )
    raise HecError(f"HEC returned {status}: {response.text[:300]}")


_SECRET_CACHE: dict[str, str] = {}


def read_secret(client: Any, secret_ocid: str) -> str:
    """Read a Vault secret once per container; :func:`forget_secrets` forces a new read."""
    if secret_ocid not in _SECRET_CACHE:
        bundle = client.get_secret_bundle(secret_id=secret_ocid)
        content = bundle.data.secret_bundle_content.content
        _SECRET_CACHE[secret_ocid] = base64.b64decode(content).decode("utf-8").strip()
    return _SECRET_CACHE[secret_ocid]


def forget_secrets(*secret_ocids: str) -> None:
    """Drop cached secret values, e.g. after the HEC refused a token rotated in the vault."""
    for secret_ocid in secret_ocids:
        _SECRET_CACHE.pop(secret_ocid, None)


def hec_credentials(secrets: Any, settings: Settings) -> tuple[str, str]:
    """HEC URL and token from the vault; anything unusable is a :class:`ConfigError`."""
    if not settings.hec_url_secret_ocid or not settings.hec_token_secret_ocid:
        raise ConfigError(
            "DSIEM_HEC_URL_SECRET_OCID and DSIEM_HEC_TOKEN_SECRET_OCID must be set (or DSIEM_LOG_ONLY=true)"
        )
    url = read_secret(secrets, settings.hec_url_secret_ocid)
    if not url or url.upper() == PLACEHOLDER:
        raise ConfigError("the HEC URL secret is empty or PLACEHOLDER; set it, or set DSIEM_LOG_ONLY=true")
    problem = check_hec_url(url, settings.tls_verify)
    if problem:
        raise ConfigError(f"the HEC URL in the secret {problem}")
    token = read_secret(secrets, settings.hec_token_secret_ocid)
    if not token or token.upper() == PLACEHOLDER:
        raise ConfigError("the HEC token secret is empty or PLACEHOLDER")
    return url, token


def log_only(events: list[dict[str, Any]], settings: Settings) -> None:
    """Log-only mode (DSIEM_LOG_ONLY=true). Every event is logged, bodies only in debug."""
    logger.warning("log-only mode: DSIEM_LOG_ONLY=true, %d events are logged and not forwarded", len(events))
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
    """Decode a connector batch and forward it. Returns the response document.

    Raises when the batch has to stay in the stream: configuration or vault
    problems, an unreachable HEC, a refused token or a status other than
    2xx/400/413.
    """
    events = decode_body(raw)
    if settings.debug:
        logger.info("decoded %d events: %s", len(events), raw[:500])
    if not events:
        return {"status": "ok", "forwarded": 0}
    if settings.log_only:
        log_only(events, settings)
        return {"status": "ok", "forwarded": 0, "mode": "log_only", "logged": len(events)}
    url, token = hec_credentials(secrets, settings)
    try:
        count = post_events(session, url, token, events, settings)
    except HecAuthError:
        # A token rotated in the vault: read both secrets again, try once more.
        logger.warning("HEC refused the token, reading the HEC secrets again")
        forget_secrets(settings.hec_url_secret_ocid, settings.hec_token_secret_ocid)
        url, token = hec_credentials(secrets, settings)
        count = post_events(session, url, token, events, settings)
    dropped = len(events) - count
    logger.info("forwarded %d events to the HEC, %d rejected and dropped", count, dropped)
    result: dict[str, Any] = {"status": "ok", "forwarded": count}
    if dropped:
        result["dropped"] = dropped
    return result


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
