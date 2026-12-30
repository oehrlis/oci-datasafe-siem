"""Unit tests for configuration, state format, SDK conversion and the log shipper."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path

import oci
import pytest
from conftest import base_env
from fakes import FakeClock, FakeStore

from dsiem_forwarder import __version__
from dsiem_forwarder.jsonlog import LogShipper
from dsiem_forwarder.ocicloud import _api_error, to_rest_dict
from dsiem_forwarder.partition import tag_value
from dsiem_forwarder.settings import ConfigError, load_settings, log_level_from
from dsiem_forwarder.state import ForwarderState, StateConflict, StateFormatError, StateStore, StateWriteFailed
from dsiem_forwarder.timefmt import StopSignal, format_ts, parse_ts

ROOT = Path(__file__).resolve().parents[1]


def test_version_matches_version_file():
    assert (ROOT / "VERSION").read_text().strip() == __version__


@pytest.mark.parametrize("word,expected", [("TRUE", True), ("yes", True), ("1", True), ("No", False), ("0", False)])
def test_boolean_words(word, expected):
    assert load_settings(base_env(DSIEM_START_FROM_HISTORY=word)).start_from_history is expected


@pytest.mark.parametrize(
    "overrides,fragment",
    [
        ({"DSIEM_PAGE_LIMIT": "9000"}, "outside the range"),
        ({"DSIEM_PAGE_LIMIT": "many"}, "not an integer"),
        ({"DSIEM_WINDOW_MIN_SEC": "60"}, "window bounds"),
        ({"DSIEM_HEC_URL": "http://h:8088", "DSIEM_HEC_TLS_VERIFY": "true"}, "must use https"),
        ({"DSIEM_SOURCE_COMPARTMENT_OCID": "compartment"}, "does not look like an OCID"),
        ({"DSIEM_METRICS_NAMESPACE": "oci_x"}, "METRICS_NAMESPACE"),
        ({"DSIEM_TRAIL_ENV_MAP": "[1]"}, "TRAIL_ENV_MAP"),
        ({"DSIEM_PARTITION_CLAIMED": "a"}, "only valid with"),
        ({"DSIEM_ENVIRONMENT_ALLOWED": "Prod"}, "does not match"),
        ({"DSIEM_LOG_LEVEL": "TRACE"}, "LOG_LEVEL"),
    ],
)
def test_config_problems(overrides, fragment):
    with pytest.raises(ConfigError) as info:
        load_settings(base_env(**overrides))
    assert fragment in " ".join(info.value.problems)


def test_log_level_has_one_source():
    assert log_level_from({"DSIEM_LOG_LEVEL": " debug "}) == "DEBUG"
    assert log_level_from({"DSIEM_LOG_LEVEL": "TRACE"}) == "INFO"  # reported by load_settings, not here
    assert load_settings(base_env(DSIEM_LOG_LEVEL="warning")).log_level == "WARNING"


def test_defaults():
    settings = load_settings(base_env())
    assert settings.page_limit == 2000 and settings.list_limit == 500
    assert settings.state_prefix == "dsiem/fwd-test/"
    assert settings.trail_check_compartment == settings.source_compartment
    assert settings.hec_token and settings.hec_token not in repr(settings)


def test_timestamps():
    moment = parse_ts("2026-12-01T10:00:00.123456Z")
    assert format_ts(moment) == "2026-12-01T10:00:00.123Z"
    assert parse_ts("2026-12-01T10:00:00").tzinfo is not None


def test_state_round_trip_and_unknown_schema():
    state = ForwarderState(position=parse_ts("2026-12-01T10:00:00Z"), forwarder="f")
    loaded = ForwarderState.from_bytes(state.to_bytes(datetime.now(UTC)))
    assert loaded.position == state.position
    with pytest.raises(StateFormatError):
        ForwarderState.from_bytes(json.dumps({"schema": 2, "position": "2026-12-01T10:00:00Z"}).encode())
    with pytest.raises(StateFormatError):
        ForwarderState.from_bytes(b"not json")


def test_state_write_retries_then_fails():
    store = FakeStore()
    clock = FakeClock()
    states = StateStore(store, "p/", clock, StopSignal())
    state = ForwarderState(position=clock.now(), forwarder="f")
    store.fail_puts = 3
    states.save(state)
    assert store.puts[-1]["if_none_match"] == "*"
    store.fail_puts = 20
    with pytest.raises(StateWriteFailed):
        states.save(state)
    store.fail_puts = 0
    store.objects["p/position.json"] = (b"{}", "other")
    with pytest.raises(StateConflict):
        states.save(state)


def test_to_rest_dict_uses_camel_case_and_omits_nulls():
    model = oci.data_safe.models.AuditEventSummary(
        id="x", target_name="db", time_collected=datetime(2026, 12, 1, 10, 0, 0, 5000, tzinfo=UTC)
    )
    assert to_rest_dict(model) == {"id": "x", "targetName": "db", "timeCollected": "2026-12-01T10:00:00.005Z"}


def test_smaller_window_error_is_recognised():
    error = oci.exceptions.ServiceError(400, "InvalidParameter", {}, "Please use a smaller time window")
    assert type(_api_error(error, "list")).__name__ == "WindowTooWide"
    other = oci.exceptions.ServiceError(400, "InvalidParameter", {}, "bad filter")
    assert type(_api_error(other, "list")).__name__ == "ApiError"


def test_defined_and_freeform_tags():
    target = {"freeformTags": {"p": "a"}, "definedTags": {"ns": {"p": " b "}}}
    assert tag_value(target, "p") == "a"
    assert tag_value(target, "ns.p") == "b"
    assert tag_value(target, "ns.q") is None


def test_log_shipper_bounds_queue_and_flushes():
    sent: list[list[str]] = []
    shipper = LogShipper(sent.append, "f")
    for i in range(1200):
        shipper.offer(str(i))
    assert shipper.dropped == 200
    shipper.flush_and_stop(2.0)
    flat = [line for batch in sent for line in batch]
    assert flat[0] == "200" and len(flat) == 1000
    assert all(len(batch) <= 100 for batch in sent)


def test_log_shipper_counts_failures():
    def broken(_lines):
        raise OSError("down")

    shipper = LogShipper(broken, "f")
    shipper.start()
    shipper.offer("x")
    deadline = time.monotonic() + 7
    while shipper.errors == 0 and time.monotonic() < deadline:
        time.sleep(0.05)
    shipper.flush_and_stop(1.0)
    assert shipper.errors >= 1 and shipper.dropped >= 1
