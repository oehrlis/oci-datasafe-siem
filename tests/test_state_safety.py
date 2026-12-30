"""INV-8 and the single-writer guard: commit order, two forwarders, ETag handling and retried writes."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from fakes import FakeAudit, FakeClock, FakeStore, make_record

from dsiem_forwarder.cloud import ApiError
from dsiem_forwarder.state import ForwarderState, StateConflict, StateStore, StateWriteFailed
from dsiem_forwarder.timefmt import StopSignal, format_ts, parse_ts

T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
START = T0 - timedelta(minutes=10)
POSITION = "dsiem/fwd-test/position.json"


def records(count: int, spacing_ms: int = 100) -> list[dict]:
    return [make_record(i, START + timedelta(milliseconds=spacing_ms * i)) for i in range(count)]


def test_position_is_written_only_after_the_sink_holds_every_record_before_it(harness):
    audit = FakeAudit(records(1000, spacing_ms=200))  # spans several windows
    store = FakeStore()
    h = harness(
        audit=audit,
        store=store,
        clock=FakeClock(T0),
        DSIEM_START_AT=format_ts(START),
        DSIEM_PAGE_LIMIT="100",
        DSIEM_HEC_BATCH_MAX_BYTES="8192",
    )
    checked: list[str] = []
    original_put = store.put

    def checking_put(name, data, if_match=None, if_none_match=None):
        if name == POSITION and if_match:
            position = parse_ts(json.loads(data)["position"])
            expected = {r["id"] for r in audit.records if parse_ts(r["timeCollected"]) < position}
            delivered = {e["event"]["id"] for e in h.sink.audit_events()}
            missing = expected - delivered
            assert not missing, f"position {format_ts(position)} written before {len(missing)} records were delivered"
            checked.append(format_ts(position))
        return original_put(name, data, if_match, if_none_match)

    store.put = checking_put
    h.forwarder.start()
    while h.forwarder.run_pass() == "committed":
        pass
    assert len(checked) >= 3


def test_two_forwarders_on_one_state_object_the_second_writer_stops(harness):
    audit = FakeAudit(records(20))
    store = FakeStore()
    first = harness(audit=audit, store=store, clock=FakeClock(T0), DSIEM_START_AT=format_ts(START))
    second = harness(audit=audit, store=store, clock=FakeClock(T0), DSIEM_START_AT=format_ts(START))
    first.forwarder.start()
    second.forwarder.start()  # loads the state object first wrote, with the same ETag
    assert first.forwarder.run_pass() == "committed"
    with pytest.raises(StateConflict):
        second.forwarder.run_pass()
    assert first.state()["forwarder"] == "fwd-test"
    assert first.state()["position"] == format_ts(START + timedelta(seconds=30))


def test_state_without_etag_is_refused_at_load():
    store = FakeStore()
    state = ForwarderState(position=START, forwarder="f")
    store.objects["p/position.json"] = (state.to_bytes(T0), "")
    with pytest.raises(ApiError, match="without an ETag"):
        StateStore(store, "p/", FakeClock(T0), StopSignal()).load()


def test_write_without_returned_etag_fails():
    store = FakeStore()
    store.put = lambda name, data, if_match=None, if_none_match=None: ""
    states = StateStore(store, "p/", FakeClock(T0), StopSignal())
    with pytest.raises(StateWriteFailed, match="no ETag"):
        states.save(ForwarderState(position=START, forwarder="f"))


def test_retry_after_an_applied_write_continues():
    store = FakeStore()
    clock = FakeClock(T0)
    states = StateStore(store, "p/", clock, StopSignal())
    states.save(ForwarderState(position=START, forwarder="f"))
    original_put = store.put
    lost = {"done": False}

    def put_then_lose_the_answer(name, data, if_match=None, if_none_match=None):
        etag = original_put(name, data, if_match, if_none_match)
        if not lost["done"]:
            lost["done"] = True
            raise ApiError("read timeout after the write was applied")
        return etag

    store.put = put_then_lose_the_answer
    newer = ForwarderState(position=START + timedelta(seconds=30), forwarder="f")
    states.save(newer)  # attempt 2 gets 412 against its own write and continues
    assert states.etag == store.objects["p/position.json"][1]
    states.save(ForwarderState(position=START + timedelta(seconds=60), forwarder="f"))
    stored = json.loads(store.objects["p/position.json"][0])
    assert stored["position"] == format_ts(START + timedelta(seconds=60))


def test_412_from_another_writer_still_stops():
    store = FakeStore()
    states = StateStore(store, "p/", FakeClock(T0), StopSignal())
    states.save(ForwarderState(position=START, forwarder="f"))
    other = ForwarderState(position=START + timedelta(seconds=5), forwarder="g").to_bytes(T0)
    store.objects["p/position.json"] = (other, "etag-other")
    with pytest.raises(StateConflict):
        states.save(ForwarderState(position=START + timedelta(seconds=30), forwarder="f"))


def test_fake_store_treats_an_empty_condition_like_the_adapter():
    store = FakeStore()
    store.put("o", b"1")
    assert store.put("o", b"2", if_match="") == "etag-2"  # OciObjectStore sends no If-Match for ""
