"""Offline tests of the alert forwarder function (functions/alert-forwarder)."""

from __future__ import annotations

import base64
import importlib.util
import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

FUNC = Path(__file__).resolve().parents[1] / "functions" / "alert-forwarder" / "func.py"
_spec = importlib.util.spec_from_file_location("alert_forwarder_func", FUNC)
assert _spec and _spec.loader
fn = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = fn
_spec.loader.exec_module(fn)

PROD = "ocid1.compartment.oc1..prod"
TEST = "ocid1.compartment.oc1..test"
TARGET = "ocid1.datasafetargetdatabase.oc1..t1"


def cloud_event(event_type: str, compartment: str = PROD, **data: Any) -> dict[str, Any]:
    return {
        "eventType": f"com.oraclecloud.datasafe.{event_type}",
        "eventTime": "2026-12-21T10:15:30.250Z",
        "data": {"compartmentId": compartment, "resourceName": "alert-1", **data},
    }


def sch_body(*events: Any) -> bytes:
    messages = [
        {"stream": "s", "partition": "0", "offset": i, "value": base64.b64encode(json.dumps(e).encode()).decode()}
        for i, e in enumerate(events)
    ]
    return json.dumps(messages).encode()


class FakeSecrets:
    def __init__(self, values: dict[str, str]) -> None:
        self.values = values
        self.calls = 0

    def get_secret_bundle(self, secret_id: str) -> Any:
        self.calls += 1
        content = base64.b64encode(self.values[secret_id].encode()).decode()
        return SimpleNamespace(data=SimpleNamespace(secret_bundle_content=SimpleNamespace(content=content)))


class FakeSession:
    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.posts: list[dict[str, Any]] = []

    def post(self, url: str, **kwargs: Any) -> Any:
        self.posts.append({"url": url, **kwargs})
        return SimpleNamespace(status_code=self.status, text='{"text":"Success","code":0}')


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    fn._SECRET_CACHE.clear()


def settings(**kwargs: Any) -> Any:
    base = {"DSIEM_HEC_URL_SECRET_OCID": "url", "DSIEM_HEC_TOKEN_SECRET_OCID": "token"}
    base.update(kwargs)
    return fn.load_settings(base)


SECRETS = {"url": "https://hec.example.com:8088", "token": "00000000-0000-0000-0000-000000000000"}


def bodies(session: FakeSession) -> list[dict[str, Any]]:
    return [json.loads(line) for line in session.posts[0]["data"].decode().splitlines()]


def test_sourcetype_only_generated_alert_is_alert() -> None:
    assert fn.sourcetype_for("com.oraclecloud.datasafe.generateauditalert") == fn.SOURCETYPE_ALERT
    assert fn.sourcetype_for("com.oraclecloud.datasafe.createalertpolicy") == fn.SOURCETYPE_EVENT
    assert fn.sourcetype_for("com.oraclecloud.datasafe.userassessmentdriftfrombaseline") == fn.SOURCETYPE_EVENT
    assert fn.sourcetype_for("") == fn.SOURCETYPE_EVENT


def test_decode_connector_array_and_manual_shapes() -> None:
    event = cloud_event("generateauditalert")
    assert fn.decode_body(sch_body(event, event)) == [event, event]
    payload = json.loads(sch_body(event))
    assert fn.decode_body(json.dumps({"payload": payload}).encode()) == [event]
    assert fn.decode_body(json.dumps(event).encode()) == [event]
    assert fn.decode_body(b"") == []


def test_decode_keeps_non_json_and_skips_empty_messages(caplog: pytest.LogCaptureFixture) -> None:
    raw = json.dumps([{"value": base64.b64encode(b"not json").decode()}, {"offset": 7}, {"value": "%%%"}]).encode()
    with caplog.at_level(logging.WARNING):
        events = fn.decode_body(raw)
    assert events == [{"raw": "not json"}, {"raw": "%%%"}]
    assert "offset=7" in caplog.text


def test_forward_posts_envelopes_with_env_time_host_and_index() -> None:
    session = FakeSession()
    cfg = settings(
        DSIEM_ENV_MAP=json.dumps({PROD: "prod", TEST: "test"}),
        DSIEM_TARGET_LOOKUP=json.dumps({TARGET: {"name": "pdb01", "type": "ADB"}}),
        DSIEM_HEC_INDEX="datasafe",
    )
    alert = cloud_event("generateauditalert", additionalDetails={"targetId": TARGET})
    drift = cloud_event("securityassessmentdriftfrombaseline", compartment=TEST)
    result = fn.forward(sch_body(alert, drift), cfg, FakeSecrets(SECRETS), session)

    assert result == {"status": "ok", "forwarded": 2}
    post = session.posts[0]
    assert post["url"] == "https://hec.example.com:8088/services/collector/event"
    assert post["headers"]["Authorization"] == f"Splunk {SECRETS['token']}"
    assert post["verify"] is True
    first, second = bodies(session)
    assert first["sourcetype"] == "oci:datasafe:alert"
    assert first["source"] == "oci:datasafe:prod"
    assert first["index"] == "datasafe"
    assert first["host"] == "pdb01"
    assert first["time"] == pytest.approx(1797848130.25)
    assert first["event"]["dsiem_target_type"] == "ADB"
    assert second["sourcetype"] == "oci:datasafe:event"
    assert second["source"] == "oci:datasafe:test"
    assert second["host"] == "alert-1"


def test_unmapped_compartment_is_delivered_as_unknown(caplog: pytest.LogCaptureFixture) -> None:
    session = FakeSession()
    with caplog.at_level(logging.WARNING):
        fn.forward(
            sch_body(cloud_event("generateauditalert", compartment="ocid1.compartment.oc1..x")),
            settings(),
            FakeSecrets(SECRETS),
            session,
        )
    (body,) = bodies(session)
    assert body["event"]["dsiem_env"] == "unknown"
    assert body["source"] == "oci:datasafe:unknown"
    assert "ocid1.compartment.oc1..x" in caplog.text


def test_no_index_and_no_time_when_absent() -> None:
    session = FakeSession()
    event = cloud_event("generateauditalert")
    event["eventTime"] = "not a time"
    fn.forward(sch_body(event), settings(), FakeSecrets(SECRETS), session)
    (body,) = bodies(session)
    assert "index" not in body
    assert "time" not in body


def test_hec_error_raises_so_the_connector_retries() -> None:
    with pytest.raises(RuntimeError, match="503"):
        fn.forward(sch_body(cloud_event("generateauditalert")), settings(), FakeSecrets(SECRETS), FakeSession(503))


def test_log_only_mode_without_url_or_placeholder(caplog: pytest.LogCaptureFixture) -> None:
    session = FakeSession()
    with caplog.at_level(logging.INFO):
        result = fn.forward(sch_body(cloud_event("generateauditalert")), fn.load_settings({}), FakeSecrets({}), session)
    assert result["mode"] == "log_only"
    assert result["logged"] == 1
    assert "log-only mode" in caplog.text
    secrets = FakeSecrets({"url": "PLACEHOLDER", "token": "x"})
    assert fn.forward(sch_body(cloud_event("generateauditalert")), settings(), secrets, session)["mode"] == "log_only"
    assert session.posts == []


def test_secrets_are_read_once_per_container() -> None:
    secrets = FakeSecrets(SECRETS)
    for _ in range(3):
        fn.forward(sch_body(cloud_event("generateauditalert")), settings(), secrets, FakeSession())
    assert secrets.calls == 2


def test_empty_batch_does_not_touch_vault() -> None:
    secrets = FakeSecrets({})
    assert fn.forward(b"[]", settings(), secrets, FakeSession()) == {"status": "ok", "forwarded": 0}
    assert secrets.calls == 0


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"DSIEM_HEC_TLS_VERIFY": "maybe"}, "DSIEM_HEC_TLS_VERIFY"),
        ({"DSIEM_DEBUG": "TRUE!"}, "DSIEM_DEBUG"),
        ({"DSIEM_ENV_MAP": "[1]"}, "DSIEM_ENV_MAP must be a JSON object"),
        ({"DSIEM_TARGET_LOOKUP": "{"}, "DSIEM_TARGET_LOOKUP is not valid JSON"),
    ],
)
def test_bad_configuration_is_an_error(env: dict[str, str], message: str) -> None:
    with pytest.raises(fn.ConfigError, match=message):
        fn.load_settings(env)


def test_tls_verify_switch() -> None:
    assert fn.load_settings({"DSIEM_HEC_TLS_VERIFY": "No"}).tls_verify is False
    assert fn.load_settings({}).tls_verify is True


def test_existing_fields_are_not_overwritten() -> None:
    event = cloud_event("generateauditalert")
    event["dsiem_env"] = "given"
    assert fn.enrich(event, fn.load_settings({"DSIEM_ENV_MAP": json.dumps({PROD: "prod"})}))["dsiem_env"] == "given"
    assert "dsiem_env" not in event or event["dsiem_env"] == "given"
