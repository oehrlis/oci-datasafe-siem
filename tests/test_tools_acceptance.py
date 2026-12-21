"""Acceptance criteria of docs/spec/scripts.md for the helper tools."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import TOKEN
from fakes import COMPARTMENT, FakeAudit, FakeStore, make_record

from dsiem_forwarder.hec import HecClient
from dsiem_forwarder.state import ForwarderState, WindowRecord
from dsiem_forwarder.timefmt import format_ts
from dsiem_tools import hec_smoke, recount, rejected_list, sink_compare, state_set, state_show, trail_report

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
POSITION = NOW - timedelta(hours=1)
PREFIX = "dsiem/fwd-01/"
STATE_ARGS = ["--bucket", "b", "--prefix", PREFIX]


def store_with_state(written_ago_min: float, windows: list[WindowRecord] | None = None) -> FakeStore:
    store = FakeStore()
    state = ForwarderState(position=POSITION, forwarder="fwd-01", delivered_total=7, windows=windows or [])
    store.put(f"{PREFIX}position.json", state.to_bytes(NOW - timedelta(minutes=written_ago_min)), if_none_match="*")
    return store


def stored(store: FakeStore) -> dict:
    return json.loads(store.objects[f"{PREFIX}position.json"][0])


# 1 -------------------------------------------------------------------------------------------------------
def test_ac1_state_set_dry_run_writes_nothing(capsys):
    store = store_with_state(60)
    puts = len(store.puts)
    code = state_set.main([*STATE_ARGS, "--position=-6h", "--dry-run"], store=store, now=NOW)
    out = capsys.readouterr().out
    assert code == 0 and len(store.puts) == puts
    assert f"old position: {format_ts(POSITION)}" in out
    assert f"new position: {format_ts(POSITION - timedelta(hours=6))}" in out


def test_ac1_state_set_writes_conditionally_and_fails_cleanly_on_412(capsys):
    store = store_with_state(60)
    code = state_set.main([*STATE_ARGS, "--position", "2026-12-01T05:00:00Z"], store=store, now=NOW)
    assert code == 0
    assert store.puts[-1]["if_match"] == "etag-1"
    assert stored(store)["position"] == "2026-12-01T05:00:00.000Z"
    assert stored(store)["delivered_total"] == 7

    store.force_conflict = True
    code = state_set.main([*STATE_ARGS, "--position=-1h", "--force"], store=store, now=NOW)
    assert code == 3
    assert "412" in capsys.readouterr().err


# 2 -------------------------------------------------------------------------------------------------------
def test_ac2_state_set_refuses_while_forwarder_alive_unless_forced(capsys):
    store = store_with_state(2)
    puts = len(store.puts)
    assert state_set.main([*STATE_ARGS, "--position=-1h"], store=store, now=NOW) == 1
    assert "REFUSED" in capsys.readouterr().out and len(store.puts) == puts
    assert state_set.main([*STATE_ARGS, "--position=-1h", "--force"], store=store, now=NOW) == 0
    assert len(store.puts) == puts + 1


def test_state_set_rejects_future_position():
    store = store_with_state(60)
    assert state_set.main([*STATE_ARGS, "--position=+2h"], store=store, now=NOW) == 2


# 3 -------------------------------------------------------------------------------------------------------
def test_ac3_recount_exits_1_when_stored_count_is_lower(capsys):
    start = POSITION - timedelta(minutes=10)
    audit = FakeAudit([make_record(i, start + timedelta(seconds=i)) for i in range(12)])
    windows = [WindowRecord(format_ts(start), format_ts(start + timedelta(minutes=5)), 10, "x")]
    store = store_with_state(60, windows)
    args = ["--compartment", COMPARTMENT, "--from", format_ts(start), "--to", format_ts(POSITION), *STATE_ARGS]
    assert recount.main(args, api=audit, store=store) == 1
    assert "with missing records: 1" in capsys.readouterr().out

    windows[0].count = 12
    store = store_with_state(60, windows)
    assert recount.main(args, api=audit, store=store) == 0


def test_ac3_recount_against_jsonl_names_missing_ids(tmp_path, capsys):
    start = POSITION - timedelta(minutes=10)
    records = [make_record(i, start + timedelta(seconds=i)) for i in range(5)]
    path = tmp_path / "sink.jsonl"
    path.write_text("\n".join(json.dumps({"sourcetype": "oci:datasafe:audit", "event": r}) for r in records[:4]))
    args = [
        "--compartment",
        COMPARTMENT,
        "--from",
        format_ts(start),
        "--to",
        format_ts(start + timedelta(minutes=1)),
        "--jsonl",
        str(path),
        "--json",
    ]
    assert recount.main(args, api=FakeAudit(records)) == 1
    assert json.loads(capsys.readouterr().out)["missing_ids"] == ["rec-000004"]


# 4 -------------------------------------------------------------------------------------------------------
def write_jsonl(path: Path, ids: list[str], extra: int = 0) -> str:
    lines = [{"sourcetype": "oci:datasafe:audit", "event": {"id": i, "targetId": "t1"}} for i in ids]
    lines += [{"sourcetype": "oci:datasafe:forwarder", "event": {"x": n}} for n in range(extra)]
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n")
    return str(path)


def test_ac4_sink_compare_equal_and_single_missing_id(tmp_path, capsys):
    left = write_jsonl(tmp_path / "a.jsonl", ["1", "2", "3"], extra=2)
    right = write_jsonl(tmp_path / "b.jsonl", ["3", "2", "1", "1"])
    assert sink_compare.main([left, right]) == 0
    assert "EQUAL" in capsys.readouterr().out

    short = write_jsonl(tmp_path / "c.jsonl", ["1", "3"])
    md = tmp_path / "report.md"
    assert sink_compare.main([left, short, "--out-md", str(md), "--out-json", str(tmp_path / "r.json")]) == 1
    report = json.loads((tmp_path / "r.json").read_text())
    assert report["only_left"] == ["2"] and report["only_right"] == []
    assert "`2`" in md.read_text()


def test_sink_compare_empty_file_is_an_error(tmp_path):
    empty = tmp_path / "e.jsonl"
    empty.write_text("")
    left = write_jsonl(tmp_path / "a.jsonl", ["1"])
    assert sink_compare.main([left, str(empty)]) == 3


# 5 -------------------------------------------------------------------------------------------------------
TOOLS = [hec_smoke, state_show, state_set, rejected_list, recount, sink_compare, trail_report]


@pytest.mark.parametrize("tool", TOOLS, ids=lambda t: t.__name__.rsplit(".", 1)[-1])
def test_ac5_help_and_unknown_option(tool, capsys):
    with pytest.raises(SystemExit) as info:
        tool.main(["--help"])
    assert info.value.code == 0 and "usage:" in capsys.readouterr().out
    with pytest.raises(SystemExit) as info:
        tool.main(["--no-such-option"])
    assert info.value.code == 2


@pytest.mark.parametrize("script", ["tf-deploy", "image-build"])
def test_ac5_bash_wrappers_help_and_unknown_option(script):
    path = ROOT / "bin" / script
    shown = subprocess.run([str(path), "--help"], capture_output=True, text=True, check=False)
    assert shown.returncode == 0 and "Usage" in shown.stdout
    wrong = subprocess.run([str(path), "--no-such-option"], capture_output=True, text=True, check=False)
    assert wrong.returncode == 2


# further tool behaviour ----------------------------------------------------------------------------------
def test_state_show_json(capsys):
    store = store_with_state(5, [WindowRecord("a", "b", 3, "p")])
    assert state_show.main([*STATE_ARGS, "--json"], store=store) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["position"] == format_ts(POSITION) and info["last_windows"][0]["count"] == 3


def test_state_show_missing_object():
    assert state_show.main(STATE_ARGS, store=FakeStore()) == 3


def test_rejected_list_and_resend(sink, capsys):
    store = FakeStore()
    record = make_record(1, POSITION)
    payload = {"rejected_at": "x", "hec_status": 400, "hec_response": "bad", "record": record}
    name = f"{PREFIX}rejected/2026-12-01/120000000-abcd0123.json"
    store.put(name, json.dumps(payload).encode())
    base = [*STATE_ARGS, "--from", "2026-12-01", "--to", "2026-12-01"]
    assert rejected_list.main(base, store=store) == 0
    assert "by HEC status: {'400': 1}" in capsys.readouterr().out
    assert rejected_list.main([*base, "--resend", "--dry-run", "--environment", "lab"], store=store) == 0
    assert name in store.objects
    client = HecClient(sink.url, TOKEN, 5, verify=False)
    assert rejected_list.main([*base, "--resend", "--environment", "lab"], store=store, hec=client) == 0
    assert name not in store.objects
    assert store.names(f"{PREFIX}rejected/resent/")
    assert sink.audit_events()[0]["event"]["id"] == "rec-000001"


def test_trail_report_findings_and_empty_listing(capsys):
    audit = FakeAudit()
    audit.trails = [
        {"id": "t1", "status": "STOPPED", "lifecycleDetails": "Free monthly limit reached"},
        {"id": "t2", "status": "COLLECTING"},
    ]
    assert trail_report.main(["--compartment", COMPARTMENT, "--json"], api=audit) == 1
    assert json.loads(capsys.readouterr().out)["findings"] == 1
    audit.trails = []
    assert trail_report.main(["--compartment", COMPARTMENT], api=audit) == 3


def test_hec_smoke_against_sink(sink, capsys):
    code = hec_smoke.main(["--url", sink.url, "--token", TOKEN, "--insecure", "--json"])
    result = json.loads(capsys.readouterr().out)
    assert code == 0 and result["ok"]
    assert sink.events()[0]["event"]["marker"] == result["marker"]
    assert hec_smoke.main(["--url", sink.url, "--token", "wrong", "--insecure"]) == 1
