"""Acceptance criteria 1-20 of docs/spec/worker.md. Criterion 21 is a lab test."""

from __future__ import annotations

import io
import itertools
import json
import logging
import signal
from datetime import UTC, datetime, timedelta
from unittest import mock

import pytest
from conftest import TOKEN, base_env
from fakes import (
    COMPARTMENT,
    FakeAudit,
    FakeClock,
    FakeMetrics,
    FakeStore,
    make_cloud,
    make_record,
    target_ocid,
)

from dsiem_forwarder.__main__ import install_signal_handlers, main
from dsiem_forwarder.forwarder import Forwarder, StartupError
from dsiem_forwarder.hec import HecAuthError, HecClient
from dsiem_forwarder.ocicloud import OciAudit
from dsiem_forwarder.partition import build_groups
from dsiem_forwarder.reading import AdaptiveWidth
from dsiem_forwarder.state import StateConflict
from dsiem_forwarder.timefmt import Clock, StopSignal, format_ts, parse_ts

T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
START = T0 - timedelta(minutes=10)  # well behind the horizon (T0 - 180 s)


def records_in(start: datetime, count: int, spacing_ms: int = 10, target: int = 1, first: int = 0) -> list[dict]:
    return [make_record(first + i, start + timedelta(milliseconds=spacing_ms * i), target) for i in range(count)]


def start_at(**env: str) -> dict[str, str]:
    return {"DSIEM_START_AT": format_ts(START), **env}


# 1 -------------------------------------------------------------------------------------------------------
def test_ac01_config_errors_exit_2_before_any_api_call():
    calls: list[str] = []

    def factory(_settings):
        calls.append("cloud")
        raise AssertionError("no cloud call expected")

    env = base_env()
    del env["DSIEM_ENVIRONMENT"]
    env["DSIEM_HEC_TLS_VERIFY"] = "maybe"
    env["DSIEM_START_FROM_HISTORY"] = "ja"
    stream = io.StringIO()
    assert main(env, cloud_factory=factory, stream=stream, handle_signals=False) == 2
    assert calls == []
    problems = json.loads(stream.getvalue().splitlines()[-1])["problems"]
    joined = " ".join(problems)
    assert "DSIEM_ENVIRONMENT is required" in joined
    assert "DSIEM_HEC_TLS_VERIFY" in joined and "DSIEM_START_FROM_HISTORY" in joined

    stream = io.StringIO()
    env = base_env(DSIEM_ENVIRONMENT="staging")
    assert main(env, cloud_factory=factory, stream=stream, handle_signals=False) == 2
    assert "not one of" in stream.getvalue()


def test_ac01_partition_mode_targets_without_targets_is_an_error():
    stream = io.StringIO()
    env = base_env(DSIEM_PARTITION_MODE="targets")
    assert main(env, cloud_factory=lambda s: None, stream=stream, handle_signals=False) == 2
    assert "PARTITION_TARGETS" in stream.getvalue()


# 2 -------------------------------------------------------------------------------------------------------
def test_ac02_every_audit_query_is_bounded_in_subtree_and_sorted(harness):
    audit = FakeAudit(records_in(START, 50))
    h = harness(audit=audit, clock=FakeClock(T0), **start_at(DSIEM_PAGE_LIMIT="100"))
    h.forwarder.start()
    while h.forwarder.run_pass() == "committed":
        pass
    assert audit.calls
    for call in audit.calls:
        assert 'timeCollected ge "' in call["query"] and 'timeCollected lt "' in call["query"]
        assert call["compartment"] == COMPARTMENT

    client = mock.Mock()
    client.list_audit_events.return_value = mock.Mock(data=mock.Mock(items=[]), next_page=None)
    OciAudit(client).list_audit_page(COMPARTMENT, audit.calls[0]["query"], 2000, None)
    kwargs = client.list_audit_events.call_args.kwargs
    assert kwargs["compartment_id_in_subtree"] is True
    assert kwargs["sort_by"] == "timeCollected" and kwargs["sort_order"] == "ASC"
    assert kwargs["access_level"] == "ACCESSIBLE" and kwargs["limit"] == 2000


# 3 -------------------------------------------------------------------------------------------------------
def test_ac03_window_end_never_after_horizon(harness):
    audit = FakeAudit()
    clock = FakeClock(T0)
    near = T0 - timedelta(seconds=180 + 10)
    h = harness(
        audit=audit,
        clock=clock,
        DSIEM_START_AT=format_ts(near),
        DSIEM_WINDOW_INITIAL_SEC="300",
        DSIEM_WINDOW_MAX_SEC="300",
    )
    h.forwarder.start()
    assert h.forwarder.run_pass() == "committed"
    horizon = T0 - timedelta(seconds=180)
    upper = parse_ts(audit.calls[0]["query"].split('lt "')[1].split('"')[0])
    assert upper == horizon
    assert h.forwarder.run_pass() == "caught_up"


# 4 -------------------------------------------------------------------------------------------------------
def test_ac04_position_moves_only_after_full_delivery_and_exactly_to_window_end(harness):
    audit = FakeAudit(records_in(START, 250))
    audit.fail_audit_calls = {2}
    h = harness(audit=audit, clock=FakeClock(T0), **start_at(DSIEM_PAGE_LIMIT="100"))
    h.forwarder.start()
    assert h.forwarder.run_pass() == "failed"
    assert h.state()["position"] == format_ts(START)
    assert h.forwarder.run_pass() == "committed"
    assert h.state()["position"] == format_ts(START + timedelta(seconds=30))
    assert h.state()["windows"][-1]["count"] == 250
    assert len({e["event"]["id"] for e in h.sink.audit_events()}) == 250


# 5 -------------------------------------------------------------------------------------------------------
def test_ac05_restart_after_kill_rereads_the_window(harness, sink):
    records = records_in(START, 300)
    audit = FakeAudit(records)
    store = FakeStore()

    def kill(index: int) -> None:
        if index == 3:
            raise RuntimeError("simulated kill")

    audit.on_call = kill
    env = start_at(DSIEM_PAGE_LIMIT="100", DSIEM_HEC_BATCH_MAX_BYTES="4096")
    first = harness(audit=audit, store=store, clock=FakeClock(T0), **env)
    first.forwarder.start()
    with pytest.raises(RuntimeError):
        first.forwarder.run_pass()
    delivered_before = {e["event"]["id"] for e in sink.audit_events()}
    assert 0 < len(delivered_before) < 300
    assert first.state()["position"] == format_ts(START)

    audit.on_call = None
    second = harness(audit=audit, store=store, clock=FakeClock(T0), **env)
    second.forwarder.start()
    assert second.forwarder.run_pass() == "committed"
    ids = [e["event"]["id"] for e in sink.audit_events()]
    assert set(ids) == {r["id"] for r in records}
    assert len(ids) > 300  # duplicates are the accepted cost


# 6 -------------------------------------------------------------------------------------------------------
def test_ac06_transient_errors_are_retried_without_moving_position(harness, sink):
    metrics = FakeMetrics()
    clock = FakeClock(T0)
    audit = FakeAudit(records_in(START, 20))
    h = harness(
        audit=audit,
        clock=clock,
        metrics=metrics,
        **start_at(DSIEM_METRICS_COMPARTMENT_OCID="ocid1.compartment.oc1..metrics"),
    )
    h.forwarder.start()
    done = sink.requests
    sink.set_plan(f"{done + 1}-{done + 4}:503")
    positions: list[str] = []
    clock.on_sleep = lambda _c: positions.append(h.state()["position"])
    assert h.forwarder.run_pass() == "committed"
    assert positions == [format_ts(START)] * 4
    assert len(sink.audit_events()) == 20
    assert h.forwarder.sender.counters.retries == 4
    h.forwarder.tick(force=True)
    retry_metric = [i for i in metrics.posts[-1] if i["name"] == "hec_retry_count"]
    assert retry_metric[0]["value"] == 4


# 7 -------------------------------------------------------------------------------------------------------
def test_ac07_one_poison_record_is_parked_the_rest_delivered(harness, sink_factory):
    poisoned = sink_factory(reject_field=("id", "rec-000050"))
    audit = FakeAudit(records_in(START, 100))
    h = harness(audit=audit, clock=FakeClock(T0), target_sink=poisoned, **start_at())
    h.forwarder.start()
    assert h.forwarder.run_pass() == "committed"
    ids = {e["event"]["id"] for e in poisoned.audit_events()}
    assert len(ids) == 99 and "rec-000050" not in ids
    parked = h.store.names("dsiem/fwd-test/rejected/")
    assert len(parked) == 1
    payload = json.loads(h.store.objects[parked[0]][0])
    assert payload["hec_status"] == 400 and payload["record"]["id"] == "rec-000050"
    assert payload["rejected_at"] and "Invalid data format" in payload["hec_response"]
    assert h.state()["position"] == format_ts(START + timedelta(seconds=30))
    assert h.state()["rejected_total"] == 1 and h.state()["delivered_total"] == 99


def test_ac07_parking_failure_keeps_the_window(harness, sink_factory):
    poisoned = sink_factory(reject_field=("id", "rec-000003"))
    audit = FakeAudit(records_in(START, 10))
    store = FakeStore()
    store.fail_prefix = "dsiem/fwd-test/rejected/"
    h = harness(audit=audit, store=store, clock=FakeClock(T0), target_sink=poisoned, **start_at())
    h.forwarder.start()
    assert h.forwarder.run_pass() == "failed"
    assert h.state()["position"] == format_ts(START)


# 8 -------------------------------------------------------------------------------------------------------
def test_ac08_token_rejection_exits_3_without_moving_position(sink):
    store = FakeStore()
    audit = FakeAudit(records_in(START, 10))
    sink.set_plan("2:403")
    env = base_env(sink.url, **start_at())
    code = main(
        env,
        cloud_factory=lambda s: make_cloud(audit, store),
        stream=io.StringIO(),
        clock=FakeClock(T0),
        handle_signals=False,
    )
    assert code == 3
    state = json.loads(store.objects["dsiem/fwd-test/position.json"][0])
    assert state["position"] == format_ts(START)


# 9 -------------------------------------------------------------------------------------------------------
def test_ac09_state_conflict_exits_4_and_stops_sending(sink):
    store = FakeStore()
    audit = FakeAudit(records_in(START, 10) + records_in(START + timedelta(seconds=40), 10, first=100))
    requests_at_conflict: list[int] = []
    original_put = store.put

    def conflicting_put(name, data, if_match=None, if_none_match=None):
        if if_match is not None:
            requests_at_conflict.append(sink.requests)
            store.force_conflict = True
        return original_put(name, data, if_match, if_none_match)

    store.put = conflicting_put
    env = base_env(sink.url, **start_at())
    code = main(
        env,
        cloud_factory=lambda s: make_cloud(audit, store),
        stream=io.StringIO(),
        clock=FakeClock(T0),
        handle_signals=False,
    )
    assert code == 4
    assert requests_at_conflict and sink.requests == requests_at_conflict[0]


def test_ac09_state_conflict_raises_from_pass(harness):
    h = harness(audit=FakeAudit(records_in(START, 5)), clock=FakeClock(T0), **start_at())
    h.forwarder.start()
    h.store.force_conflict = True
    with pytest.raises(StateConflict):
        h.forwarder.run_pass()


# 10 ------------------------------------------------------------------------------------------------------
def test_ac10_no_body_exceeds_the_limit_except_a_single_large_event(harness):
    records = records_in(START, 200)
    records[77]["commandText"] = "x" * 6000
    h = harness(audit=FakeAudit(records), clock=FakeClock(T0), **start_at(DSIEM_HEC_BATCH_MAX_BYTES="4096"))
    sizes: list[tuple[int, int]] = []
    original = HecClient.post

    def recording(self, body):
        sizes.append((len(body), body.count(b'"sourcetype"')))
        return original(self, body)

    with mock.patch.object(HecClient, "post", recording):
        h.forwarder.start()
        assert h.forwarder.run_pass() == "committed"
    assert len(h.sink.audit_events()) == 200
    for size, count in sizes:
        assert size <= 4096 or count == 1
    assert any(size > 4096 and count == 1 for size, count in sizes)


# 11 ------------------------------------------------------------------------------------------------------
def test_ac11_envelope_time_source_and_labels(harness):
    record = make_record(1, START + timedelta(seconds=1), event_time=datetime(2026, 12, 1, 11, 0, 0, 250000, UTC))
    own = make_record(2, START + timedelta(seconds=2))
    own["dsiem_env"] = "from-source"
    broken = make_record(3, START + timedelta(seconds=3))
    broken["auditEventTime"] = "not a time"
    h = harness(audit=FakeAudit([record, own, broken]), clock=FakeClock(T0), **start_at(DSIEM_HEC_INDEX="dsiem"))
    h.forwarder.start()
    h.forwarder.run_pass()
    events = {e["event"]["id"]: e for e in h.sink.audit_events()}
    first = events["rec-000001"]
    assert first["time"] == datetime(2026, 12, 1, 11, 0, 0, 250000, UTC).timestamp()
    assert first["source"] == "oci:datasafe:lab" and first["host"] == "db01" and first["index"] == "dsiem"
    assert first["event"]["dsiem_env"] == "lab" and first["event"]["dsiem_forwarder"] == "fwd-test"
    assert events["rec-000002"]["event"]["dsiem_env"] == "from-source"
    assert "time" not in events["rec-000003"]
    assert h.forwarder.counters.time_missing_total == 1


# 12 ------------------------------------------------------------------------------------------------------
def test_ac12_filters_respect_the_length_limit_and_cover_each_target_once(harness):
    targets = [target_ocid(n) for n in range(1, 121)]
    groups = build_groups(targets, 1000)
    assert len(groups) > 1
    flat = [t for g in groups for t in g.targets]
    assert sorted(flat) == sorted(targets) and len(flat) == len(set(flat))

    audit = FakeAudit(records_in(START, 5, target=7))
    h = harness(
        audit=audit,
        clock=FakeClock(T0),
        DSIEM_PARTITION_MODE="targets",
        DSIEM_PARTITION_TARGETS=",".join(targets),
        DSIEM_FILTER_MAX_CHARS="1000",
        **start_at(),
    )
    audit.targets = [{"id": t, "displayName": t[-8:]} for t in targets]
    h.forwarder.start()
    assert h.forwarder.run_pass() == "committed"
    assert all(len(c["query"]) <= 1000 for c in audit.calls)
    assert len(audit.calls) == len(groups)
    assert len(h.sink.audit_events()) == 5


def test_ac12_single_long_target_still_forms_a_group():
    groups = build_groups([target_ocid(1)], 500)
    assert len(groups) == 1 and groups[0].targets == (target_ocid(1),)


# 13 ------------------------------------------------------------------------------------------------------
def tagged(n: int, value: str | None) -> dict:
    tags = {"dsiem-partition": value} if value is not None else {}
    return {"id": target_ocid(n), "displayName": f"db{n:02d}", "freeformTags": tags}


def test_ac13_failing_listing_at_start_is_fatal(harness):
    audit = FakeAudit()
    audit.fail_targets = True
    h = harness(audit=audit, clock=FakeClock(T0), DSIEM_PARTITION_MODE="tag", **start_at())
    with pytest.raises(StartupError):
        h.forwarder.start()
    assert audit.calls == []


def test_ac13_failing_refresh_keeps_previous_partition(harness):
    audit = FakeAudit(records_in(START, 5, target=1) + records_in(START, 5, target=2, first=50))
    audit.targets = [tagged(1, "fwd-test"), tagged(2, "other")]
    h = harness(audit=audit, clock=FakeClock(T0), DSIEM_PARTITION_MODE="tag", **start_at())
    h.forwarder.start()
    audit.fail_targets = True
    h.forwarder.refresh_partition()
    assert h.forwarder.partition.target_ids == [target_ocid(1)]
    assert h.forwarder.counters.task_errors_total["partition_refresh"] == 1
    h.forwarder.run_pass()
    assert audit.calls and all("targetId eq" in c["query"] for c in audit.calls)
    assert {e["event"]["targetId"] for e in h.sink.audit_events()} == {target_ocid(1)}


def test_ac13_untagged_mode_reads_whole_compartment_only_without_claims(harness, logs):
    audit = FakeAudit()
    audit.targets = [tagged(1, None), tagged(2, "fwd-a"), tagged(3, "typo")]
    h = harness(
        audit=audit, clock=FakeClock(T0), DSIEM_PARTITION_MODE="untagged", DSIEM_PARTITION_CLAIMED="fwd-a", **start_at()
    )
    h.forwarder.start()
    assert h.forwarder.partition.target_ids == [target_ocid(1), target_ocid(3)]
    assert any("names no claimed forwarder" in m for m in logs.messages(logging.WARNING))
    audit.targets = [tagged(1, None)]
    h.forwarder.refresh_partition()
    assert h.forwarder.partition.groups[0].whole_compartment


# 14 ------------------------------------------------------------------------------------------------------
def test_ac14_empty_partition_sends_no_query(harness, logs):
    audit = FakeAudit(records_in(START, 5))
    audit.targets = [tagged(1, "someone-else")]
    h = harness(audit=audit, clock=FakeClock(T0), DSIEM_PARTITION_MODE="tag", **start_at())
    h.forwarder.start()
    assert h.forwarder.run_pass() == "empty"
    assert audit.calls == []
    assert any("owns no target" in m for m in logs.messages(logging.WARNING))


# 15 ------------------------------------------------------------------------------------------------------
def test_ac15_adaptive_width():
    width = AdaptiveWidth(30, 5, 300, 20)
    width.adapt(40)
    assert width.value == 15
    width.adapt(6)
    assert width.value == 30
    width.adapt(10)
    assert width.value == 30
    for _ in range(10):
        width.adapt(0)
    assert width.value == 300
    for _ in range(10):
        stuck = width.adapt(1000)
    assert width.value == 5 and stuck


def test_ac15_width_shrinks_in_a_burst(harness):
    audit = FakeAudit(records_in(START, 3000, spacing_ms=1))
    h = harness(audit=audit, clock=FakeClock(T0), **start_at(DSIEM_PAGE_LIMIT="100", DSIEM_WINDOW_PAGE_BUDGET="5"))
    h.forwarder.start()
    h.forwarder.run_pass()
    assert h.forwarder.width.value < 30


def test_window_too_wide_halves_and_retries(harness):
    audit = FakeAudit(records_in(START, 5))
    audit.too_wide_calls = {1}
    h = harness(audit=audit, clock=FakeClock(T0), **start_at())
    h.forwarder.start()
    assert h.forwarder.run_pass() == "retry"
    assert h.forwarder.width.value == 15
    assert h.forwarder.run_pass() == "committed"


# 16 ------------------------------------------------------------------------------------------------------
def test_ac16_recount_finds_late_records(harness, logs):
    metrics = FakeMetrics()
    clock = FakeClock(T0)
    audit = FakeAudit(records_in(START, 10))
    h = harness(
        audit=audit,
        clock=clock,
        metrics=metrics,
        **start_at(DSIEM_METRICS_COMPARTMENT_OCID="ocid1.compartment.oc1..m", DSIEM_RECOUNT_MIN_AGE_SEC="0"),
    )
    h.forwarder.start()
    assert h.forwarder.run_pass() == "committed"
    audit.add([make_record(900, START + timedelta(seconds=5)), make_record(901, START + timedelta(seconds=6))])
    h.forwarder.run_recount()
    assert h.forwarder.recount_last.result == "late" and h.forwarder.recount_last.difference == 2
    warning = [r for r in logs.records if r.levelno == logging.WARNING and "late records" in r.getMessage()]
    assert warning and warning[0].window == [format_ts(START), format_ts(START + timedelta(seconds=30))]
    h.forwarder.tick(force=True)
    late = [i["value"] for i in metrics.posts[-1] if i["name"] == "late_events_found"]
    assert late == [2]
    h.forwarder.run_recount()
    assert h.forwarder.recount_last.result == "nothing"


def test_ac16_recount_at_page_cap_is_inconclusive(harness):
    audit = FakeAudit(records_in(START, 350))
    h = harness(
        audit=audit,
        clock=FakeClock(T0),
        **start_at(DSIEM_PAGE_LIMIT="100", DSIEM_RECOUNT_MIN_AGE_SEC="0", DSIEM_RECOUNT_MAX_PAGES="2"),
    )
    h.forwarder.start()
    h.forwarder.run_pass()
    h.forwarder.run_recount()
    assert h.forwarder.recount_last.result == "inconclusive"


def test_recount_fewer_and_clean(harness):
    audit = FakeAudit(records_in(START, 10))
    h = harness(audit=audit, clock=FakeClock(T0), **start_at(DSIEM_RECOUNT_MIN_AGE_SEC="0"))
    h.forwarder.start()
    h.forwarder.run_pass()
    audit.records = audit.records[:8]
    h.forwarder.run_recount()
    assert h.forwarder.recount_last.result == "fewer"


# 17 ------------------------------------------------------------------------------------------------------
def test_ac17_empty_trail_listing_is_a_task_error(harness):
    h = harness(audit=FakeAudit(), clock=FakeClock(T0), **start_at())
    h.forwarder.start()
    h.forwarder.run_trail_check()
    assert h.forwarder.counters.task_errors_total["trail_check"] == 1
    assert h.forwarder.trail_counts is None
    assert h.forwarder.heartbeat_event()["trails_not_started"] is None


def test_trail_findings_are_sent_as_notices(harness):
    audit = FakeAudit()
    old = format_ts(T0 - timedelta(days=3))
    audit.trails = [
        {
            "id": "t1",
            "targetId": target_ocid(1),
            "status": "STOPPED",
            "lifecycleState": "ACTIVE",
            "lifecycleDetails": "Stopped: Free monthly limit reached",
            "timeCreated": old,
            "compartmentId": COMPARTMENT,
        },
        {
            "id": "t2",
            "targetId": target_ocid(2),
            "status": "NOT_STARTED",
            "lifecycleState": "INACTIVE",
            "timeCreated": old,
            "compartmentId": COMPARTMENT,
        },
        {"id": "t3", "targetId": target_ocid(3), "status": "NOT_STARTED", "timeCreated": format_ts(T0)},
        {"id": "t4", "targetId": target_ocid(4), "status": "STOPPED", "lifecycleDetails": "stopped by user"},
        {"id": "t5", "targetId": target_ocid(5), "status": "COLLECTING"},
    ]
    audit.targets = [{"id": target_ocid(1), "displayName": "db01"}]
    h = harness(audit=audit, clock=FakeClock(T0), **start_at())
    h.forwarder.start()
    h.forwarder.run_trail_check()
    notices = h.sink.of_type("oci:datasafe:notice")
    assert sorted(n["event"]["notice"] for n in notices) == [
        "trail_free_limit_stop",
        "trail_not_started",
        "trail_stopped",
    ]
    first = next(n for n in notices if n["event"]["trailId"] == "t1")
    assert first["event"]["targetName"] == "db01" and first["event"]["dsiem_env"] == "lab"
    assert h.forwarder.heartbeat_event()["trails_free_limit"] == 1


# 18 ------------------------------------------------------------------------------------------------------
def heartbeat_times(sink) -> list[float]:
    return [e["time"] for e in sink.of_type("oci:datasafe:forwarder")]


def test_ac18_heartbeat_while_caught_up(harness, sink):
    clock = FakeClock(T0)
    h = harness(audit=FakeAudit(), clock=clock, DSIEM_HEARTBEAT_SEC="300")
    h.forwarder.start()
    clock.on_sleep = lambda c: h.stop.set() if c.mono - 1000 >= 1250 else None
    h.forwarder.run()
    times = heartbeat_times(sink)
    assert len(times) == 5  # start, 300, 600, 900, 1200
    assert all(abs((b - a) - 300) <= 1 for a, b in itertools.pairwise(times))


def test_ac18_heartbeat_while_draining_a_backlog(harness, sink):
    clock = FakeClock(T0)
    backlog_start = T0 - timedelta(hours=2)
    audit = FakeAudit(records_in(backlog_start, 400, spacing_ms=15000))

    def slow_api(_index: int) -> None:
        clock.advance(40)  # each API page takes 40 s

    audit.on_call = slow_api
    h = harness(
        audit=audit,
        clock=clock,
        DSIEM_HEARTBEAT_SEC="300",
        DSIEM_START_AT=format_ts(backlog_start),
        DSIEM_WINDOW_MAX_SEC="60",
    )
    h.forwarder.start()
    for _ in range(60):
        h.forwarder.run_pass()
    elapsed = clock.mono - 1000
    beats = heartbeat_times(sink)
    assert elapsed > 1500
    assert len(beats) >= int(elapsed // 300)
    assert all(b - a <= 300 + 40 for a, b in itertools.pairwise(beats))
    assert h.forwarder.heartbeat_event()["lag_sec"] > 0


# 19 ------------------------------------------------------------------------------------------------------
def test_ac19_stop_during_pass_exits_0_and_keeps_position(sink):
    # The stop is set by the delivery itself (as the signal handler would), not by a wall-clock timer that
    # races with a slow runner; the signal handler is tested separately below.
    now = datetime.now(UTC)
    begin = (now - timedelta(minutes=10)).replace(microsecond=0)
    audit = FakeAudit(records_in(begin, 600, spacing_ms=40))
    store = FakeStore()
    stop = StopSignal()
    env = base_env(sink.url, DSIEM_START_AT=format_ts(begin), DSIEM_HEC_BATCH_MAX_BYTES="4096")
    original = HecClient.post
    audit_bodies = 0

    def post_then_stop(self, body):
        nonlocal audit_bodies
        result = original(self, body)
        if b"oci:datasafe:audit" in body:
            audit_bodies += 1
            if audit_bodies == 2:
                stop.set()
        return result

    cloud = make_cloud(audit, store)
    with mock.patch.object(HecClient, "post", post_then_stop):
        code = main(env, lambda s: cloud, io.StringIO(), stop=stop, clock=Clock(), handle_signals=False)
    assert code == 0
    state = json.loads(store.objects["dsiem/fwd-test/position.json"][0])
    assert state["position"] == format_ts(begin)
    assert 0 < len(sink.audit_events()) < 600
    assert audit_bodies == 2  # no request after the stop


def test_ac19_signal_handlers_set_the_stop():
    previous = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)
    try:
        for signum in (signal.SIGTERM, signal.SIGINT):
            stop = StopSignal()
            install_signal_handlers(stop)
            handler = signal.getsignal(signum)
            assert callable(handler) and handler not in previous
            handler(signum, None)  # call the installed handler; no real signal to the test process
            assert stop.is_set()
    finally:
        signal.signal(signal.SIGTERM, previous[0])
        signal.signal(signal.SIGINT, previous[1])


# 20 ------------------------------------------------------------------------------------------------------
def test_ac20_logs_are_json_lines_without_the_token(sink):
    clock = FakeClock(T0)
    stop = StopSignal()
    clock.on_sleep = lambda c: stop.set()
    audit = FakeAudit(records_in(START, 30))
    stream = io.StringIO()
    env = base_env(sink.url, DSIEM_LOG_LEVEL="DEBUG", **start_at())
    code = main(
        env,
        cloud_factory=lambda s: make_cloud(audit, FakeStore()),
        stream=stream,
        clock=clock,
        stop=stop,
        handle_signals=False,
    )
    assert code == 0
    lines = stream.getvalue().splitlines()
    assert len(lines) > 3
    for line in lines:
        parsed = json.loads(line)
        assert {"ts", "level", "msg", "forwarder"} <= set(parsed)
    assert TOKEN not in stream.getvalue()
    assert any("plain environment variable" in json.loads(line)["msg"] for line in lines)


def test_secrets_are_resolved_and_redacted(sink):
    clock = FakeClock(T0)
    stop = StopSignal()
    clock.on_sleep = lambda c: stop.set()
    cloud = make_cloud(FakeAudit(records_in(START, 3)), FakeStore())
    url_ref, token_ref = "ocid1.vaultsecret.oc1..example1", "ocid1.vaultsecret.oc1..example2"
    cloud.secrets.values = {url_ref: sink.url, token_ref: TOKEN}
    env = base_env(**start_at())
    del env["DSIEM_HEC_URL"], env["DSIEM_HEC_TOKEN"]
    env["DSIEM_HEC_URL_SECRET_OCID"] = url_ref
    env["DSIEM_HEC_TOKEN_SECRET_OCID"] = token_ref
    stream = io.StringIO()
    assert main(env, cloud_factory=lambda s: cloud, stream=stream, clock=clock, stop=stop, handle_signals=False) == 0
    assert len(sink.audit_events()) == 3
    assert TOKEN not in stream.getvalue()

    cloud.secrets.values = {}
    assert (
        main(
            env,
            cloud_factory=lambda s: cloud,
            stream=io.StringIO(),
            clock=clock,
            stop=StopSignal(),
            handle_signals=False,
        )
        == 2
    )


def test_hec_auth_error_propagates_from_forwarder(harness, sink):
    h = harness(audit=FakeAudit(records_in(START, 3)), clock=FakeClock(T0), **start_at())
    sink.set_plan("1-99:401")
    with pytest.raises(HecAuthError):
        h.forwarder.start()


def test_forwarder_class_is_importable():
    assert Forwarder.__name__ == "Forwarder"
