"""HEC delivery safeguards: rejection series, status mapping, endpoint URL and host redaction."""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest import mock

import pytest
from conftest import TOKEN, base_env
from fakes import FakeAudit, FakeClock, FakeStore, make_cloud, make_record

from dsiem_forwarder.__main__ import main
from dsiem_forwarder.hec import (
    EVENT_PATH,
    HOST_REDACTED,
    BatchSender,
    HecClient,
    HecRejectSeries,
    HecResult,
    event_endpoint,
)
from dsiem_forwarder.timefmt import StopSignal, format_ts
from dsiem_tools import rejected_list

T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
START = T0 - timedelta(minutes=10)
SUCCESS = '{"text":"Success","code":0}'


def records_in(start: datetime, count: int, first: int = 0) -> list[dict[str, Any]]:
    return [make_record(first + i, start + timedelta(milliseconds=10 * i)) for i in range(count)]


def start_at(**env: str) -> dict[str, str]:
    return {"DSIEM_START_AT": format_ts(START), **env}


# HEC result and endpoint ----------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "status,text,accepted",
    [
        (200, SUCCESS, True),
        (200, '{"text":"Success","code":0,"ackId":7}', True),
        (200, '{"text":"Planned failure","code":8}', False),
        (200, "<html>proxy login</html>", False),
        (200, "", False),
        (400, '{"code":6}', False),
    ],
)
def test_only_a_success_body_is_an_acceptance(status, text, accepted):
    assert HecResult(status, text).accepted is accepted


@pytest.mark.parametrize(
    "url",
    [
        "https://hec.example:8088",
        "https://hec.example:8088/",
        "https://hec.example:8088/services/collector/event",
        "https://hec.example:8088/services/collector/event/",
    ],
)
def test_base_url_or_full_endpoint(url):
    assert event_endpoint(url) == "https://hec.example:8088/services/collector/event"


def test_full_endpoint_in_the_url_delivers_to_the_sink(sink):
    clock = FakeClock(T0)
    stop = StopSignal()
    clock.on_sleep = lambda c: stop.set()
    audit = FakeAudit(records_in(START, 5))
    env = base_env(sink.url + EVENT_PATH, **start_at())
    cloud = make_cloud(audit, FakeStore())
    code = main(env, cloud_factory=lambda s: cloud, stream=io.StringIO(), clock=clock, stop=stop, handle_signals=False)
    assert code == 0
    assert len(sink.audit_events()) == 5


def test_redirects_are_not_followed():
    session = mock.Mock()
    session.headers = {}
    session.post.return_value = mock.Mock(status_code=302, text="")
    result = HecClient("https://hec.example:8088", TOKEN, 5, session=session).post(b"{}")
    assert session.post.call_args.kwargs["allow_redirects"] is False
    assert result.status == 302 and not result.accepted


# host redaction (F-41) ------------------------------------------------------------------------------------
def test_hec_host_is_not_logged_at_start(harness, logs):
    h = harness(audit=FakeAudit(), clock=FakeClock(T0), **start_at())
    h.forwarder.start()
    started = logs.find("forwarder started")[0]
    assert started.hec_url == f"http://{HOST_REDACTED}:{h.sink.server.port}"
    assert "127.0.0.1" not in json.dumps({k: str(v) for k, v in vars(started).items()})


def test_connection_errors_do_not_name_the_host():
    client = HecClient("http://127.0.0.1:9", TOKEN, 2)
    result = client.post(b"{}")
    assert result.status == 0
    assert "127.0.0.1" not in result.text and HOST_REDACTED in result.text


# rejection series (F-15) ----------------------------------------------------------------------------------
def test_408_is_transient(harness, sink):
    h = harness(audit=FakeAudit(records_in(START, 10)), clock=FakeClock(T0), **start_at())
    h.forwarder.start()
    done = sink.requests
    sink.set_plan(f"{done + 1}:408")
    assert h.forwarder.run_pass() == "committed"
    assert h.forwarder.sender.counters.retries == 1
    assert len(sink.audit_events()) == 10 and h.store.names("dsiem/fwd-test/rejected/") == []


@pytest.mark.parametrize("status", [404, 400, 302, 200])
def test_a_wholly_rejected_batch_stops_the_pass_without_commit_or_park(harness, sink, status):
    h = harness(audit=FakeAudit(records_in(START, 20)), clock=FakeClock(T0), **start_at())
    h.forwarder.start()
    done = sink.requests
    sink.set_plan(f"{done + 1}-{done + 999}:{status}")  # 200 from the plan carries code 8, not 0
    with pytest.raises(HecRejectSeries, match="all 20 events"):
        h.forwarder.run_pass()
    assert h.state()["position"] == format_ts(START)
    assert h.store.names("dsiem/fwd-test/rejected/") == []
    assert h.forwarder.counters.task_errors_total["pass"] == 1


def test_a_single_poison_record_is_still_parked_below_the_threshold(harness, sink_factory):
    poisoned = sink_factory(reject_field=("id", "rec-000005"))
    h = harness(
        audit=FakeAudit(records_in(START, 10)),
        clock=FakeClock(T0),
        target_sink=poisoned,
        **start_at(DSIEM_HEC_REJECT_STOP="2"),
    )
    h.forwarder.start()
    assert h.forwarder.run_pass() == "committed"
    assert len(h.store.names("dsiem/fwd-test/rejected/")) == 1


def test_the_threshold_counts_rejections_in_a_row(harness, sink_factory):
    poisoned = sink_factory(reject_field=("id", "rec-000005"))
    h = harness(
        audit=FakeAudit(records_in(START, 10)),
        clock=FakeClock(T0),
        target_sink=poisoned,
        **start_at(DSIEM_HEC_REJECT_STOP="1"),
    )
    h.forwarder.start()
    with pytest.raises(HecRejectSeries, match="in a row"):
        h.forwarder.run_pass()
    assert h.state()["position"] == format_ts(START)
    assert h.store.names("dsiem/fwd-test/rejected/") == []


class ScriptedClient:
    """Rejects every body that contains a bad event, accepts the rest."""

    def __init__(self, bad: set[str]) -> None:
        self.bad = bad

    def post(self, body: bytes) -> HecResult:
        ids = {json.loads(line)["event"]["id"] for line in body.splitlines()}
        return HecResult(400, '{"code":6}') if ids & self.bad else HecResult(200, SUCCESS)


def test_rejections_in_a_row_span_batches_and_reset_on_acceptance():
    parked: list[str] = []
    bad = {"b1", "b2", "b3"}
    sender = BatchSender(
        ScriptedClient(bad), 10_000, 1, FakeClock(), StopSignal(), lambda r, s, t: parked.append(r["id"]), None, 3
    )

    def send(*ids: str) -> None:
        for i in ids:
            sender.add({"event": {"id": i}}, {"id": i})
        sender.flush()

    send("g1", "b1", "b2", "g2")  # two in a row, then an acceptance resets the count
    assert parked == ["b1", "b2"]
    send("g3", "b3")
    assert parked == ["b1", "b2", "b3"]
    sender.client.bad = {"x1", "x2", "x3"}
    with pytest.raises(HecRejectSeries, match="3 events in a row"):
        send("g4", "x1", "x2", "x3", "g5")
    assert parked == ["b1", "b2", "b3"]  # nothing of the stopped batch is parked


def test_main_exits_3_on_a_rejection_series_and_keeps_the_position(sink):
    store = FakeStore()
    audit = FakeAudit(records_in(START, 10))
    sink.set_plan("2-999:404")
    code = main(
        base_env(sink.url, **start_at()),
        cloud_factory=lambda s: make_cloud(audit, store),
        stream=io.StringIO(),
        clock=FakeClock(T0),
        handle_signals=False,
    )
    assert code == 3
    state = json.loads(store.objects["dsiem/fwd-test/position.json"][0])
    assert state["position"] == format_ts(START)


# one envelope for forwarder and rejected-list (F-22) ------------------------------------------------------
def test_resent_record_gets_the_same_envelope_as_the_forwarder_builds(harness, sink_factory, sink):
    poisoned = sink_factory(reject_field=("id", "rec-000003"))
    audit = FakeAudit(records_in(START, 5))
    h = harness(audit=audit, clock=FakeClock(T0), target_sink=poisoned, **start_at(DSIEM_HEC_INDEX="x"))
    h.forwarder.start()
    assert h.forwarder.run_pass() == "committed"
    parked = h.store.names("dsiem/fwd-test/rejected/")
    record = json.loads(h.store.objects[parked[0]][0])["record"]
    expected = h.forwarder.audit_envelope(record)
    args = ["--bucket", "b", "--prefix", "dsiem/fwd-test/", "--from", "2026-12-01", "--to", "2026-12-01"]
    args += ["--resend", "--environment", "lab", "--index", "x"]
    assert rejected_list.main(args, store=h.store, hec=HecClient(sink.url, TOKEN, 5, verify=False)) == 0
    resent = sink.audit_events()
    assert len(resent) == 1
    resent[0].pop("_sink")
    assert resent[0] == json.loads(json.dumps(expected))
    assert resent[0]["event"]["dsiem_forwarder"] == "fwd-test"


# partial acceptance (F-57)--------------------------------------------------------------------------------
def test_partial_acceptance_delivers_every_record_at_least_once(harness, sink_factory):
    partial = sink_factory(reject_field=("id", "rec-000050"), partial_reject=True)
    records = records_in(START, 100)
    h = harness(audit=FakeAudit(records), clock=FakeClock(T0), target_sink=partial, **start_at())
    h.forwarder.start()
    assert h.forwarder.run_pass() == "committed"
    ids = [e["event"]["id"] for e in partial.audit_events()]
    expected = {r["id"] for r in records} - {"rec-000050"}
    assert set(ids) == expected
    assert len(ids) > len(expected)  # the stored prefix of each rejected request is a duplicate
    parked = h.store.names("dsiem/fwd-test/rejected/")
    assert len(parked) == 1 and json.loads(h.store.objects[parked[0]][0])["record"]["id"] == "rec-000050"
