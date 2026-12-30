"""Offline tests of the alert forwarder function (functions/alert-forwarder)."""

from __future__ import annotations

import base64
import importlib.util
import io
import json
import logging
import re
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
    def __init__(self, values: dict[str, str], error: Exception | None = None) -> None:
        self.values = values
        self.error = error
        self.calls = 0

    def get_secret_bundle(self, secret_id: str) -> Any:
        self.calls += 1
        if self.error is not None:
            raise self.error
        content = base64.b64encode(self.values[secret_id].encode()).decode()
        return SimpleNamespace(data=SimpleNamespace(secret_bundle_content=SimpleNamespace(content=content)))


class FakeSession:
    """HEC double: a fixed status, a script of statuses, or a status for posts carrying given event IDs."""

    def __init__(
        self,
        status: int = 200,
        script: list[int] | None = None,
        reject_ids: set[str] | None = None,
        reject_status: int = 400,
        error: Exception | None = None,
        body: str | None = None,
    ) -> None:
        self.body = body
        self.status = status
        self.script = list(script or [])
        self.reject_ids = reject_ids or set()
        self.reject_status = reject_status
        self.error = error
        self.posts: list[dict[str, Any]] = []

    def post(self, url: str, **kwargs: Any) -> Any:
        self.posts.append({"url": url, **kwargs})
        if self.error is not None:
            raise self.error
        if self.script:
            status = self.script.pop(0)
        elif self.reject_ids and self.reject_ids & set(posted_ids(kwargs["data"])):
            status = self.reject_status
        else:
            status = self.status
        if self.body is not None:
            text = self.body
        else:
            text = '{"text":"Success","code":0}' if status == 200 else '{"text":"Invalid data format","code":6}'
        return SimpleNamespace(status_code=status, text=text)


def posted_ids(data: bytes) -> list[str]:
    return [json.loads(line)["event"].get("eventID", "") for line in data.decode().splitlines()]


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


@pytest.mark.parametrize("status", [500, 503, 429, 404])
def test_hec_error_raises_so_the_connector_retries(status: int) -> None:
    with pytest.raises(fn.HecError, match=str(status)):
        fn.forward(sch_body(cloud_event("generateauditalert")), settings(), FakeSecrets(SECRETS), FakeSession(status))


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (200, "<html>proxy login</html>"),
        (200, '{"text":"Invalid token","code":4}'),
        (200, "[]"),
        (201, '{"text":"Success","code":0}'),
        (204, ""),
        (302, ""),
    ],
)
def test_only_200_with_success_code_counts_as_delivered(status: int, body: str) -> None:
    session = FakeSession(status, body=body)
    with pytest.raises(fn.HecError, match=str(status)):
        fn.forward(sch_body(cloud_event("generateauditalert")), settings(), FakeSecrets(SECRETS), session)
    assert len(session.posts) == 1, "a non-acceptance is retried by the connector, not split or re-posted"


def test_redirects_are_not_followed() -> None:
    session = FakeSession()
    fn.forward(sch_body(cloud_event("generateauditalert")), settings(), FakeSecrets(SECRETS), session)
    assert session.posts[0]["allow_redirects"] is False


def test_log_only_mode_needs_the_explicit_switch(caplog: pytest.LogCaptureFixture) -> None:
    session = FakeSession()
    secrets = FakeSecrets({})
    with caplog.at_level(logging.INFO):
        result = fn.forward(
            sch_body(cloud_event("generateauditalert")), fn.load_settings({"DSIEM_LOG_ONLY": "true"}), secrets, session
        )
    assert result == {"status": "ok", "forwarded": 0, "mode": "log_only", "logged": 1}
    assert "log-only mode" in caplog.text
    assert session.posts == []
    assert secrets.calls == 0


@pytest.mark.parametrize(
    ("env", "values", "message"),
    [
        ({}, {}, "DSIEM_HEC_URL_SECRET_OCID"),
        ({"DSIEM_HEC_URL_SECRET_OCID": "url", "DSIEM_HEC_TOKEN_SECRET_OCID": "token"}, {**SECRETS, "url": ""}, "empty"),
        (
            {"DSIEM_HEC_URL_SECRET_OCID": "url", "DSIEM_HEC_TOKEN_SECRET_OCID": "token"},
            {**SECRETS, "url": "PLACEHOLDER"},
            "PLACEHOLDER",
        ),
        (
            {"DSIEM_HEC_URL_SECRET_OCID": "url", "DSIEM_HEC_TOKEN_SECRET_OCID": "token"},
            {**SECRETS, "token": "PLACEHOLDER"},
            "token secret",
        ),
    ],
)
def test_missing_or_placeholder_hec_without_switch_fails_the_invocation(
    env: dict[str, str], values: dict[str, str], message: str
) -> None:
    session = FakeSession()
    with pytest.raises(fn.ConfigError, match=message):
        fn.forward(sch_body(cloud_event("generateauditalert")), fn.load_settings(env), FakeSecrets(values), session)
    assert session.posts == []


@pytest.mark.parametrize(
    ("url", "tls", "ok"),
    [
        ("http://hec.example.com:8088", "true", False),
        ("http://hec.example.com:8088", "false", True),
        ("ftp://hec.example.com", "false", False),
        ("hec.example.com:8088", "true", False),
        ("https://hec.example.com:8088/services/collector/event", "true", True),
    ],
)
def test_hec_url_scheme_is_checked_before_the_first_post(url: str, tls: str, ok: bool) -> None:
    session = FakeSession()
    secrets = FakeSecrets({**SECRETS, "url": url})
    cfg = settings(DSIEM_HEC_TLS_VERIFY=tls)
    if ok:
        assert fn.forward(sch_body(cloud_event("generateauditalert")), cfg, secrets, session)["forwarded"] == 1
        assert session.posts[0]["url"].endswith("/services/collector/event")
    else:
        with pytest.raises(fn.ConfigError) as info:
            fn.forward(sch_body(cloud_event("generateauditalert")), cfg, secrets, session)
        assert "hec.example.com" not in str(info.value)
        assert session.posts == []


def event_with_id(event_id: str) -> dict[str, Any]:
    event = cloud_event("generateauditalert")
    event["eventID"] = event_id
    return event


@pytest.mark.parametrize("status", [400, 413])
def test_rejected_single_event_is_dropped_and_the_rest_delivered(status: int, caplog: pytest.LogCaptureFixture) -> None:
    session = FakeSession(reject_ids={"e-bad"}, reject_status=status)
    batch = sch_body(*(event_with_id(f"e-{i}") for i in range(4)), event_with_id("e-bad"), event_with_id("e-5"))
    with caplog.at_level(logging.INFO):
        result = fn.forward(batch, settings(), FakeSecrets(SECRETS), session)
    assert result == {"status": "ok", "forwarded": 5, "dropped": 1}
    accepted = [i for p in session.posts if "e-bad" not in posted_ids(p["data"]) for i in posted_ids(p["data"])]
    assert sorted(accepted) == ["e-0", "e-1", "e-2", "e-3", "e-5"]
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "eventID=e-bad" in errors[0] and f"status={status}" in errors[0]
    assert SECRETS["token"] not in caplog.text


def test_every_event_rejected_is_dropped_not_retried() -> None:
    session = FakeSession(400)
    result = fn.forward(sch_body(event_with_id("a"), event_with_id("b")), settings(), FakeSecrets(SECRETS), session)
    assert result == {"status": "ok", "forwarded": 0, "dropped": 2}
    assert len(session.posts) == 3


@pytest.mark.parametrize("status", [401, 403])
def test_refused_token_reads_the_secrets_again_once(status: int) -> None:
    secrets = FakeSecrets(dict(SECRETS))
    session = FakeSession(script=[status, 200])
    cfg = settings()
    fn.read_secret(secrets, "token")  # warm cache with the old token
    secrets.values["token"] = "11111111-1111-1111-1111-111111111111"  # rotated in the vault
    result = fn.forward(sch_body(cloud_event("generateauditalert")), cfg, secrets, session)
    assert result == {"status": "ok", "forwarded": 1}
    assert [p["headers"]["Authorization"] for p in session.posts] == [
        f"Splunk {SECRETS['token']}",
        "Splunk 11111111-1111-1111-1111-111111111111",
    ]


def test_refused_token_after_the_new_read_raises() -> None:
    secrets = FakeSecrets(SECRETS)
    session = FakeSession(401)
    with pytest.raises(fn.HecAuthError, match="401"):
        fn.forward(sch_body(cloud_event("generateauditalert")), settings(), secrets, session)
    assert len(session.posts) == 2
    assert secrets.calls == 4


def test_connection_error_raises_without_the_host() -> None:
    session = FakeSession(error=ConnectionError("hec.example.com:8088 connection refused"))
    with pytest.raises(fn.HecError) as info:
        fn.forward(sch_body(cloud_event("generateauditalert")), settings(), FakeSecrets(SECRETS), session)
    assert "ConnectionError" in str(info.value)
    assert "hec.example.com" not in str(info.value)


def test_vault_error_raises_and_caches_nothing() -> None:
    secrets = FakeSecrets(SECRETS, error=RuntimeError("ServiceError 404 NotAuthorizedOrNotFound"))
    with pytest.raises(RuntimeError, match="NotAuthorizedOrNotFound"):
        fn.forward(sch_body(cloud_event("generateauditalert")), settings(), secrets, FakeSession())
    assert fn._SECRET_CACHE == {}


# The HEC token never reaches a log line ------------------------------------------------------------------
TOKEN = SECRETS["token"]


def logged_failure(caplog: pytest.LogCaptureFixture, call: Any) -> str:
    """Run a failing invocation at debug level and log the escaping exception with its traceback and cause chain,
    as a runtime would; return everything that was logged."""
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(Exception) as info:
            call()
        logging.getLogger("functions.runtime").error("invocation failed: %s", info.value, exc_info=info.value)
    return caplog.text


def test_token_check_sees_a_logged_token(caplog: pytest.LogCaptureFixture) -> None:
    """Positive control: the same capture shows the token once anything logs it."""

    def leaky() -> None:
        fn.logger.debug("Authorization: Splunk %s", TOKEN)
        fn.forward(sch_body(cloud_event("generateauditalert")), settings(), FakeSecrets(SECRETS), FakeSession(500))

    assert TOKEN in logged_failure(caplog, leaky)


@pytest.mark.parametrize(
    "session",
    [FakeSession(500), FakeSession(503), FakeSession(error=ConnectionError("hec.example.com:8088 connection refused"))],
    ids=["500", "503", "transport"],
)
def test_hec_failure_never_logs_the_token(session: FakeSession, caplog: pytest.LogCaptureFixture) -> None:
    cfg = settings(DSIEM_DEBUG="true")
    text = logged_failure(
        caplog, lambda: fn.forward(sch_body(cloud_event("generateauditalert")), cfg, FakeSecrets(SECRETS), session)
    )
    assert "invocation failed" in text and "Traceback" in text
    assert session.posts and session.posts[0]["headers"]["Authorization"] == f"Splunk {TOKEN}"  # the token was used
    assert TOKEN not in text


def test_vault_failure_after_a_refused_token_never_logs_the_token(caplog: pytest.LogCaptureFixture) -> None:
    secrets = FakeSecrets(SECRETS)
    fn.read_secret(secrets, "url")
    fn.read_secret(secrets, "token")  # the token is known to the function
    secrets.error = RuntimeError("ServiceError 500 InternalServerError")  # the new read after the 401 fails
    cfg = settings(DSIEM_DEBUG="true")
    text = logged_failure(
        caplog, lambda: fn.forward(sch_body(cloud_event("generateauditalert")), cfg, secrets, FakeSession(401))
    )
    assert "InternalServerError" in text and "reading the HEC secrets again" in text
    assert TOKEN not in text


@pytest.mark.parametrize("raw", [b"{not json", b'"text"', b"42", b"\xff\xfe"])
def test_broken_body_raises(raw: bytes) -> None:
    secrets = FakeSecrets(SECRETS)
    with pytest.raises(ValueError, match="request body"):
        fn.forward(raw, settings(), secrets, FakeSession())
    assert secrets.calls == 0


class FakeFdkResponse:
    def __init__(self, ctx: Any, response_data: str, headers: dict[str, str]) -> None:
        self.ctx = ctx
        self.response_data = response_data
        self.headers = headers


@pytest.fixture
def runtime(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    fake_fdk = SimpleNamespace(response=SimpleNamespace(Response=FakeFdkResponse))
    monkeypatch.setitem(sys.modules, "fdk", fake_fdk)
    monkeypatch.setitem(sys.modules, "fdk.response", fake_fdk.response)
    state = {"settings": settings(), "secrets": FakeSecrets(SECRETS), "session": FakeSession()}
    monkeypatch.setattr(fn, "_RUNTIME", state)
    return state


def test_handler_forwards_the_request_body(runtime: dict[str, Any]) -> None:
    result = fn.handler("ctx", io.BytesIO(sch_body(cloud_event("generateauditalert"))))
    assert json.loads(result.response_data) == {"status": "ok", "forwarded": 1}
    assert result.headers == {"Content-Type": "application/json"}
    assert len(runtime["session"].posts) == 1
    assert json.loads(fn.handler("ctx", None).response_data) == {"status": "ok", "forwarded": 0}


def test_handler_lets_a_hec_error_fail_the_invocation(runtime: dict[str, Any]) -> None:
    runtime["session"] = FakeSession(503)
    with pytest.raises(fn.HecError):
        fn.handler("ctx", io.BytesIO(sch_body(cloud_event("generateauditalert"))))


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
        ({"DSIEM_LOG_ONLY": "on"}, "DSIEM_LOG_ONLY"),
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


# -- dependency pins (F-24) ----------------------------------------------------
ROOT = FUNC.parents[2]
TEST_TOOLING = {"pytest", "pytest-asyncio", "cython", "pygments", "iniconfig", "pluggy", "wheel", "setuptools"}


def pins(path: Path) -> dict[str, str]:
    """name -> version of every ``name==version`` line (environment markers ignored)."""
    found: dict[str, str] = {}
    for line in path.read_text().splitlines():
        spec = line.split("#", 1)[0].split(";", 1)[0].strip()
        if "==" not in spec:
            continue
        name, version = (part.strip() for part in spec.split("==", 1))
        key = re.sub(r"[-_.]+", "-", name).lower()
        assert key not in found, f"{path.name}: {name} pinned twice"
        found[key] = version
    assert found, f"{path} has no pins"
    return found


def test_shared_packages_have_the_same_version_in_both_constraints_files() -> None:
    root = pins(ROOT / "constraints.txt")
    function = pins(FUNC.parent / "constraints.txt")
    shared = sorted(root.keys() & function.keys())
    assert {"oci", "cryptography", "urllib3", "certifi", "requests"} <= set(shared)
    drift = {name: (root[name], function[name]) for name in shared if root[name] != function[name]}
    assert drift == {}, f"root vs function constraints differ: {drift}"


def test_function_requirements_are_pinned_in_its_closure_without_test_tooling() -> None:
    closure = pins(FUNC.parent / "constraints.txt")
    direct = pins(FUNC.parent / "requirements.txt")
    assert {name: closure.get(name) for name in direct} == direct
    assert TEST_TOOLING.isdisjoint(closure), sorted(TEST_TOOLING & closure.keys())
    dockerfile = (FUNC.parent / "Dockerfile").read_text()
    assert "--no-deps" in dockerfile and "--require-hashes -r requirements.lock" in dockerfile
