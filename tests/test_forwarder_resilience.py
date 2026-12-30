"""Window limits, fresh starts, partition catch-up and recount coverage."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from fakes import FakeAudit, FakeClock, make_record, target_ocid

from dsiem_forwarder.partition import Partition, QueryGroup, joined_targets
from dsiem_forwarder.timefmt import format_ts, parse_ts

T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
START = T0 - timedelta(minutes=10)
NOTICE = "oci:datasafe:notice"


def tagged(n: int, value: str | None) -> dict:
    tags = {"dsiem-partition": value} if value is not None else {}
    return {"id": target_ocid(n), "displayName": f"db{n:02d}", "freeformTags": tags}


def drain(h) -> None:
    while h.forwarder.run_pass() == "committed":
        pass


# window width at the minimum (F-17) ------------------------------------------------------------------------
def test_window_too_wide_at_the_minimum_fails_the_pass_and_waits(harness):
    audit = FakeAudit([make_record(1, START + timedelta(seconds=1))])
    audit.too_wide_calls = set(range(1, 100))
    clock = FakeClock(T0)
    h = harness(audit=audit, clock=clock, DSIEM_START_AT=format_ts(START), DSIEM_WINDOW_INITIAL_SEC="5")
    h.forwarder.start()
    assert h.forwarder.run_pass() == "failed"
    assert h.forwarder.counters.task_errors_total["pass"] == 1
    calls = len(audit.calls)
    clock.on_sleep = lambda c: h.stop.set()
    h.forwarder.run()
    assert len(audit.calls) == calls + 1  # one more query, then the poll gap, no tight loop
    assert h.state()["position"] == format_ts(START)


# fresh start (F-17) ----------------------------------------------------------------------------------------
def test_fresh_start_at_the_horizon_warns_and_tells_splunk(harness, logs):
    h = harness(audit=FakeAudit(), clock=FakeClock(T0))
    h.forwarder.start()
    assert logs.find("starting at the horizon")[0].levelno == logging.WARNING
    notices = [n["event"] for n in h.sink.of_type(NOTICE)]
    assert [n["notice"] for n in notices] == ["fresh_start_at_horizon"]
    assert notices[0]["position"] == format_ts(T0 - timedelta(seconds=180))
    assert h.forwarder.heartbeat_event()["fresh_start"] == "horizon (no history)"


def test_explicit_start_is_no_warning(harness, logs):
    h = harness(audit=FakeAudit(), clock=FakeClock(T0), DSIEM_START_AT=format_ts(START))
    h.forwarder.start()
    assert not logs.find("starting at the horizon")
    assert h.sink.of_type(NOTICE) == []
    assert h.forwarder.heartbeat_event()["fresh_start"] == "DSIEM_START_AT"
    restarted = harness(audit=FakeAudit(), store=h.store, clock=FakeClock(T0))
    restarted.forwarder.start()
    assert restarted.forwarder.heartbeat_event()["fresh_start"] is None


# partition catch-up (F-18) ---------------------------------------------------------------------------------
def catch_up_setup(harness):
    audit = FakeAudit()
    audit.targets = [tagged(1, "fwd-test"), tagged(2, None)]
    clock = FakeClock(T0)
    h = harness(audit=audit, clock=clock, DSIEM_PARTITION_MODE="tag", DSIEM_START_AT=format_ts(START))
    h.forwarder.start()  # partition resolved at T0 with target 1 only
    drain(h)
    clock.advance(900)
    audit.add(
        [
            make_record(1, T0 - timedelta(seconds=300), target=2),  # before the margin: not caught up
            make_record(2, T0 - timedelta(seconds=120), target=2),  # inside the settle margin
            make_record(3, T0 + timedelta(seconds=60), target=2),  # after the previous resolution
            make_record(4, T0 + timedelta(seconds=60), target=1),
        ]
    )
    drain(h)
    assert h.state()["position"] == format_ts(T0 + timedelta(seconds=720))
    assert {e["event"]["targetId"] for e in h.sink.audit_events()} == {target_ocid(1)}
    audit.targets = [tagged(1, "fwd-test"), tagged(2, "fwd-test")]
    return h, audit


def test_joined_target_is_caught_up_in_committed_windows(harness, logs):
    h, audit = catch_up_setup(harness)
    h.forwarder.refresh_partition()
    pending = h.forwarder.catch_up
    assert pending is not None and pending.targets == (target_ocid(2),)
    assert pending.cursor == T0 - timedelta(seconds=180)
    assert pending.end == T0 + timedelta(seconds=720)
    warning = logs.find("partition gained targets")[0]
    assert warning.levelno == logging.WARNING and warning.target_ids == [target_ocid(2)]
    assert h.forwarder.heartbeat_event()["catch_up_targets"] == 1
    assert h.forwarder.run_catch_up() is True
    assert h.forwarder.catch_up is None
    caught = sorted(e["event"]["id"] for e in h.sink.audit_events() if e["event"]["targetId"] == target_ocid(2))
    assert caught == ["rec-000002", "rec-000003"]
    assert all(target_ocid(2) in c["query"] and target_ocid(1) not in c["query"] for c in audit.calls[-1:])
    assert h.state()["position"] == format_ts(T0 + timedelta(seconds=720))  # the position is not touched


def test_failed_catch_up_blocks_passes_until_it_succeeds(harness):
    h, audit = catch_up_setup(harness)
    h.forwarder.refresh_partition()
    audit.fail_audit_calls = {len(audit.calls) + 1}
    assert h.forwarder.run_catch_up() is False
    assert h.forwarder.catch_up is not None and h.forwarder.counters.task_errors_total["pass"] == 1
    h.forwarder.clock.on_sleep = lambda c: h.stop.set()
    h.forwarder.run()
    assert h.forwarder.catch_up is None
    assert "rec-000003" in {e["event"]["id"] for e in h.sink.audit_events()}


def test_joined_targets():
    one, two = target_ocid(1), target_ocid(2)
    names = {one: "db01", two: "db02"}
    explicit_one = Partition("tag", (QueryGroup((one,)),), names)
    explicit_both = Partition("tag", (QueryGroup((one, two)),), names)
    whole = Partition("untagged", (QueryGroup(),), names)
    empty = Partition("tag", (), names)
    assert joined_targets(explicit_one, explicit_both) == [two]
    assert joined_targets(explicit_both, explicit_one) == []
    assert joined_targets(whole, explicit_one) == []  # the whole compartment already read it
    assert joined_targets(explicit_one, whole) == [two]
    assert joined_targets(empty, explicit_one) == [one]


# untagged without claims (F-43) ----------------------------------------------------------------------------
def test_untagged_without_claims_warns(harness, logs):
    audit = FakeAudit()
    audit.targets = [tagged(1, None)]
    h = harness(audit=audit, clock=FakeClock(T0), DSIEM_PARTITION_MODE="untagged", DSIEM_START_AT=format_ts(START))
    h.forwarder.start()
    assert logs.find("untagged without DSIEM_PARTITION_CLAIMED")[0].levelno == logging.WARNING


# recount coverage (F-46) -----------------------------------------------------------------------------------
def test_recount_names_its_coverage_and_checks_several_windows(harness, logs):
    audit = FakeAudit([make_record(i, START + timedelta(seconds=10 * i)) for i in range(30)])
    h = harness(
        audit=audit,
        clock=FakeClock(T0),
        DSIEM_START_AT=format_ts(START),
        DSIEM_WINDOW_MAX_SEC="30",
        DSIEM_RECOUNT_MIN_AGE_SEC="0",
        DSIEM_RECOUNT_WINDOWS="3",
    )
    h.forwarder.start()
    drain(h)
    windows = h.state()["windows"]
    assert len(windows) >= 5
    late = [make_record(900 + i, parse_ts(w["from"]) + timedelta(seconds=1)) for i, w in enumerate(windows[-2:])]
    audit.add(late)
    h.forwarder.run_recount()
    verdicts = [r for r in logs.records if r.getMessage().startswith(("recount clean", "late records"))]
    assert [r.coverage for r in verdicts] == [f"{n} of {len(windows)} windows" for n in (1, 2, 3)]
    summary = logs.find("recount coverage")[0]
    assert summary.windows_checked == 3 and summary.windows_not_yet_checked == len(windows) - 3
    assert h.forwarder.recount_last.result == "late" and h.forwarder.recount_last.difference == 2
