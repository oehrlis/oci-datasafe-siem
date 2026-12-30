"""Acceptance tests for the HEC test sink (docs/spec/hec-sink.md). Loopback only."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from hecsink import SinkConfig, SinkServer, build_server, parse_args, parse_fail_plan

TOKEN = "11111111-2222-3333-4444-555555555555"


@pytest.fixture
def make_sink(tmp_path: Path):
    servers: list[SinkServer] = []

    def factory(**kwargs) -> SinkServer:
        config = SinkConfig(tokens=[TOKEN], out=tmp_path / "events.jsonl", **kwargs)
        server = build_server("127.0.0.1:0", config).start_background()
        servers.append(server)
        return server

    yield factory
    for server in servers:
        server.stop()


def post(
    server: SinkServer, body: bytes, auth: str | None = f"Splunk {TOKEN}", path: str = "/services/collector/event"
):
    request = urllib.request.Request(f"http://127.0.0.1:{server.port}{path}", data=body, method="POST")
    if auth is not None:
        request.add_header("Authorization", auth)
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read() or b"null")
    except urllib.error.HTTPError as exc:
        payload = exc.read()
        return exc.code, json.loads(payload) if payload else None


def lines(server: SinkServer) -> list[dict]:
    path = server.state.config.out
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def events(*ids: str) -> bytes:
    return "\n".join(json.dumps({"event": {"id": i}, "sourcetype": "t"}) for i in ids).encode()


def test_ac1_three_valid_events_are_stored(make_sink):
    sink = make_sink()
    status, body = post(sink, events("a", "b") + json.dumps({"event": {"id": "c"}}).encode())
    assert (status, body["code"]) == (200, 0)
    stored = lines(sink)
    assert [e["event"]["id"] for e in stored] == ["a", "b", "c"]
    assert stored[0]["_sink"]["request_seq"] == 1
    assert stored[0]["_sink"]["token_suffix"] == TOKEN[-4:]


def test_ac2_token_problems(make_sink):
    sink = make_sink()
    assert post(sink, events("a"), auth=None) == (401, {"text": "Token is required", "code": 2})
    assert post(sink, events("a"), auth=f"Bearer {TOKEN}") == (401, {"text": "Invalid authorization", "code": 3})
    assert post(sink, events("a"), auth="Splunk wrong") == (403, {"text": "Invalid token", "code": 4})
    assert lines(sink) == []


def test_ac3_fail_plan_busy_then_success(make_sink):
    sink = make_sink(fail_plan=parse_fail_plan("1-2:503"))
    body = events("a", "b")
    assert post(sink, body) == (503, {"text": "Server is busy", "code": 9})
    assert post(sink, body)[0] == 503
    assert lines(sink) == []
    assert post(sink, body)[0] == 200
    assert len(lines(sink)) == 2


def test_ac4_reject_field_poisons_whole_request(make_sink):
    sink = make_sink(reject_field=("id", "X"))
    status, body = post(sink, events("a", "X", "b"))
    assert status == 400 and body["code"] == 6 and body["invalid-event-number"] == 1
    assert lines(sink) == []
    assert post(sink, events("a", "b"))[0] == 200
    assert len(lines(sink)) == 2


def test_partial_reject_stores_the_prefix_then_answers_400(make_sink):
    sink = make_sink(reject_field=("id", "X"), partial_reject=True)
    status, body = post(sink, events("a", "b", "X", "c"))
    assert status == 400 and body["invalid-event-number"] == 2
    assert [e["event"]["id"] for e in lines(sink)] == ["a", "b"]
    assert sink.state.stats()["rejected_requests"] == {"400": 1}
    assert parse_args(["--token", TOKEN, "--partial-reject"]).partial_reject is True


def test_ac5_body_above_max_bytes_gets_413(make_sink):
    sink = make_sink(max_bytes=100)
    status, body = post(sink, events(*[str(i) for i in range(20)]))
    assert status == 413 and "too large" in body["text"]


def test_ac6_runs_on_loopback_only(make_sink):
    sink = make_sink()
    assert sink.server_address[0] == "127.0.0.1"


def test_invalid_bodies(make_sink):
    sink = make_sink()
    assert post(sink, b"")[1]["code"] == 5
    assert post(sink, b"{not json")[1]["code"] == 6
    assert post(sink, json.dumps({"time": 1}).encode())[1]["code"] == 12
    assert post(sink, json.dumps({"event": ""}).encode())[1]["code"] == 13
    assert post(sink, events("a"), path="/services/collector/event/1.0")[0] == 200


def test_health_stats_and_control(make_sink):
    sink = make_sink(control=True)
    with urllib.request.urlopen(f"http://127.0.0.1:{sink.port}/services/collector/health") as response:
        assert json.loads(response.read())["code"] == 17
    assert post(sink, json.dumps({"fail_plan": "2:429"}).encode(), path="/sink/control")[0] == 200
    assert post(sink, events("a"))[0] == 200
    assert post(sink, events("a"))[0] == 429
    with urllib.request.urlopen(f"http://127.0.0.1:{sink.port}/sink/stats") as response:
        stats = json.loads(response.read())
    assert stats == {"requests": 2, "accepted_events": 1, "rejected_requests": {"429": 1}}


def test_control_disabled_by_default(make_sink):
    sink = make_sink()
    assert post(sink, b"{}", path="/sink/control")[0] == 404


def test_fail_plan_parsing_and_cli():
    assert parse_fail_plan("1-3:503,10:429") == [(1, 3, 503), (10, 10, 429)]
    with pytest.raises(ValueError):
        parse_fail_plan("3-1:503")
    args = parse_args(["--token", TOKEN, "--fail-plan", "2:500"])
    assert args.plan == [(2, 2, 500)]
    with pytest.raises(SystemExit):
        parse_args(["--token", TOKEN, "--reject-field", "novalue"])
