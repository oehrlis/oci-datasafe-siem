"""Acceptance criteria of docs/spec/scripts.md for the helper tools."""

from __future__ import annotations

import io
import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import oci
import pytest
from conftest import TOKEN
from fakes import COMPARTMENT, FakeAudit, FakeStore, make_record

from dsiem_forwarder.cloud import ApiError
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


def test_hec_smoke_against_sink(sink, capsys, monkeypatch):
    monkeypatch.setenv("DSIEM_HEC_TOKEN", TOKEN)
    code = hec_smoke.main(["--url", sink.url, "--insecure", "--json"])
    result = json.loads(capsys.readouterr().out)
    assert code == 0 and result["ok"]
    assert sink.events()[0]["event"]["marker"] == result["marker"]
    monkeypatch.setenv("DSIEM_HEC_TOKEN", "wrong")
    assert hec_smoke.main(["--url", sink.url, "--insecure"]) == 1


# bash wrappers with stub terraform / docker ---------------------------------------------------------------
STUB_TERRAFORM = """#!/usr/bin/env bash
echo "$*" >>"${STUB_LOG}"
for a in "$@"; do
    case "${a}" in
        -out=*) echo plan >"${a#-out=}" ;;
        show) echo '{"resource_changes":[{"change":{"actions":["create"]}}]}' ;;
    esac
done
"""

STUB_DOCKER = """#!/usr/bin/env bash
echo "$*" >>"${STUB_LOG}"
while [[ $# -gt 0 ]]; do
    [[ "$1" == "--metadata-file" ]] && printf '{"containerimage.digest": "%s"}' "${STUB_DIGEST:-}" >"$2"
    shift
done
"""

DIGEST = "sha256:" + "ab" * 32


@pytest.fixture
def stubs(tmp_path):
    """A PATH with stub terraform and docker, their call log and a private TMPDIR."""
    bin_dir = tmp_path / "stubs"
    bin_dir.mkdir()
    for name, text in (("terraform", STUB_TERRAFORM), ("docker", STUB_DOCKER)):
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    log = tmp_path / "calls.log"
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "STUB_LOG": str(log),
        "STUB_DIGEST": DIGEST,
        "TMPDIR": str(tmp),
    }

    class Stubs:
        def __init__(self) -> None:
            self.env, self.tmp, self.log = env, tmp, log

        def calls(self) -> list[str]:
            return log.read_text().splitlines() if log.exists() else []

    return Stubs()


def run_script(script: Path, args: list[str], stubs, stdin=subprocess.DEVNULL) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["/bin/bash", str(script), *args], capture_output=True, text=True, check=False, env=stubs.env, stdin=stdin
    )


@pytest.fixture
def stack(tmp_path):
    path = tmp_path / "forwarder"
    path.mkdir()
    return path


TF_DEPLOY = ROOT / "bin" / "tf-deploy"
IMAGE_BUILD = ROOT / "bin" / "image-build"


def test_tf_deploy_dry_run_never_applies_and_removes_the_plan(stubs, stack):
    result = run_script(TF_DEPLOY, ["--stack", str(stack), "--dry-run"], stubs)
    assert result.returncode == 0, result.stderr
    assert any(" plan " in f" {c} " for c in stubs.calls())
    assert not any(" apply " in f" {c} " for c in stubs.calls())
    assert list(stubs.tmp.iterdir()) == []


def test_tf_deploy_yes_applies_exits_0_and_removes_the_plan(stubs, stack):
    result = run_script(TF_DEPLOY, ["--stack", str(stack), "--yes"], stubs)
    assert result.returncode == 0, result.stderr
    assert "OK: applied" in result.stdout
    assert any(" apply " in f" {c} " for c in stubs.calls())
    assert list(stubs.tmp.iterdir()) == []


def test_tf_deploy_without_terminal_exits_2_before_any_terraform_call(stubs, stack):
    result = run_script(TF_DEPLOY, ["--stack", str(stack)], stubs)
    assert result.returncode == 2 and "no terminal" in result.stderr
    assert stubs.calls() == []


def test_tf_deploy_declined_confirmation_exits_1_and_does_not_apply(stubs, stack):
    pty = pytest.importorskip("pty")  # needs a pseudo terminal: not available on every platform
    master, slave = pty.openpty()
    try:
        proc = subprocess.Popen(
            ["/bin/bash", str(TF_DEPLOY), "--stack", str(stack)],
            stdin=slave,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=stubs.env,
        )
        os.write(master, b"no\n")
        _out, err = proc.communicate(timeout=30)
    finally:
        os.close(master)
        os.close(slave)
    assert proc.returncode == 1, err
    assert "not applied" in err
    assert not any(" apply " in f" {c} " for c in stubs.calls())


def test_tf_deploy_destroy_adds_the_flag_and_names_destroy(stubs, stack):
    result = run_script(TF_DEPLOY, ["--stack", str(stack), "--destroy", "--dry-run"], stubs)
    assert result.returncode == 0, result.stderr
    assert any(" plan " in f" {c} " and " -destroy" in c for c in stubs.calls())
    assert "DESTROY" in result.stdout


def test_tf_deploy_destroy_yes_needs_the_stack_name(stubs, stack):
    refused = run_script(TF_DEPLOY, ["--stack", str(stack), "--destroy", "--yes"], stubs)
    assert refused.returncode == 2 and "--confirm-destroy forwarder" in refused.stderr
    assert stubs.calls() == []
    wrong = run_script(TF_DEPLOY, ["--stack", str(stack), "--destroy", "--yes", "--confirm-destroy", "other"], stubs)
    assert wrong.returncode == 2 and stubs.calls() == []
    ok = run_script(TF_DEPLOY, ["--stack", str(stack), "--destroy", "--yes", "--confirm-destroy", "forwarder"], stubs)
    assert ok.returncode == 0, ok.stderr
    assert "OK: destroyed" in ok.stdout
    assert any(" apply " in f" {c} " for c in stubs.calls())


def test_tf_deploy_confirm_destroy_without_destroy_is_a_usage_error(stubs, stack):
    result = run_script(TF_DEPLOY, ["--stack", str(stack), "--confirm-destroy", "forwarder", "--dry-run"], stubs)
    assert result.returncode == 2 and stubs.calls() == []


def test_tf_deploy_usage_error_goes_to_stderr(stubs):
    result = run_script(TF_DEPLOY, [], stubs)
    assert result.returncode == 2 and result.stdout == "" and "Usage" in result.stderr


@pytest.fixture
def repo_copy(tmp_path):
    """A minimal repository layout around a copy of bin/image-build (REPO_ROOT follows the script)."""
    root = tmp_path / "repo"
    (root / "bin").mkdir(parents=True)
    (root / "tools" / "hec-sink").mkdir(parents=True)
    script = root / "bin" / "image-build"
    script.write_text(IMAGE_BUILD.read_text())
    script.chmod(0o755)
    (root / "Containerfile").write_text("FROM scratch\n")
    (root / "tools" / "hec-sink" / "Containerfile").write_text("FROM scratch\n")
    (root / "VERSION").write_text("1.2.3\n")
    return root


def test_image_build_dry_run_never_calls_docker_and_names_skipped_checks(stubs, repo_copy):
    result = run_script(repo_copy / "bin" / "image-build", ["--registry", "r.example/ns", "--sink", "--dry-run"], stubs)
    assert result.returncode == 0, result.stderr
    assert stubs.calls() == []
    assert "skipped checks" in result.stdout and "registry login" in result.stdout
    assert (
        "r.example/ns/dsiem-forwarder:1.2.3" in result.stdout
        and "org.opencontainers.image.version=1.2.3" in result.stdout
    )
    assert "dsiem-hec-sink:1.2.3" in result.stdout


@pytest.mark.parametrize("version", [None, "", "\n"])
def test_image_build_missing_or_empty_version_exits_3(stubs, repo_copy, version):
    if version is None:
        (repo_copy / "VERSION").unlink()
    else:
        (repo_copy / "VERSION").write_text(version)
    result = run_script(repo_copy / "bin" / "image-build", ["--registry", "r.example/ns", "--dry-run"], stubs)
    assert result.returncode == 3 and "VERSION" in result.stderr
    assert stubs.calls() == []


def test_image_build_dry_run_checks_the_containerfile(stubs, repo_copy):
    (repo_copy / "Containerfile").unlink()
    result = run_script(repo_copy / "bin" / "image-build", ["--registry", "r.example/ns", "--dry-run"], stubs)
    assert result.returncode == 3 and "Containerfile not found" in result.stderr


def test_image_build_reads_the_digest_from_the_build_metadata(stubs, repo_copy):
    result = run_script(repo_copy / "bin" / "image-build", ["--registry", "r.example/ns"], stubs)
    assert result.returncode == 0, result.stderr
    assert f"r.example/ns/dsiem-forwarder@{DIGEST}" in result.stdout
    assert len(stubs.calls()) == 2 and "--metadata-file" in stubs.calls()[1]
    assert list(stubs.tmp.iterdir()) == []


@pytest.mark.parametrize("digest", ["", "latest", "sha256:abc", "sha256:" + "AB" * 32])
def test_image_build_rejects_a_malformed_digest(stubs, repo_copy, digest):
    stubs.env["STUB_DIGEST"] = digest
    result = run_script(repo_copy / "bin" / "image-build", ["--registry", "r.example/ns"], stubs)
    assert result.returncode == 3
    assert "@" not in result.stdout


# token options, cloud errors, settle delay ----------------------------------------------------------------
def test_hec_smoke_token_from_env_and_stdin_and_never_from_argv(sink, capsys, monkeypatch):
    url = ["--url", sink.url, "--insecure"]
    monkeypatch.delenv("DSIEM_HEC_TOKEN", raising=False)
    with pytest.raises(SystemExit) as info:  # --token is gone: argparse reports an unknown/ambiguous option
        hec_smoke.main([*url, "--token", TOKEN])
    assert info.value.code == 2
    assert hec_smoke.main(url) == 2  # no token source at all
    monkeypatch.setenv("DSIEM_HEC_TOKEN", TOKEN)
    assert hec_smoke.main(url) == 0
    monkeypatch.delenv("DSIEM_HEC_TOKEN")
    monkeypatch.setattr("sys.stdin", io.StringIO(TOKEN + "\n"))
    assert hec_smoke.main([*url, "--token-stdin"]) == 0
    monkeypatch.setattr("sys.stdin", io.StringIO("\n"))
    assert hec_smoke.main([*url, "--token-stdin"]) == 2
    assert hec_smoke.main([*url, "--token-stdin", "--token-secret", "ocid1.vaultsecret.oc1..x"]) == 2
    capsys.readouterr()


def test_hec_smoke_ca_file_and_insecure_exclude_each_other(sink, monkeypatch):
    monkeypatch.setenv("DSIEM_HEC_TOKEN", TOKEN)
    assert hec_smoke.main(["--url", sink.url, "--insecure", "--ca-file", "/nonexistent.pem"]) == 2


def test_rejected_list_resend_takes_the_token_from_the_environment(sink, monkeypatch):
    store = FakeStore()
    record = make_record(1, POSITION)
    payload = {"rejected_at": "x", "hec_status": 400, "hec_response": "bad", "record": record}
    store.put(f"{PREFIX}rejected/2026-12-01/120000000-abcd0123.json", json.dumps(payload).encode())
    base = [*STATE_ARGS, "--from", "2026-12-01", "--to", "2026-12-01", "--resend", "--environment", "lab"]
    resend = [*base, "--url", sink.url, "--insecure"]
    monkeypatch.delenv("DSIEM_HEC_TOKEN", raising=False)
    assert rejected_list.main(resend, store=store) == 2
    with pytest.raises(SystemExit) as info:
        rejected_list.main([*resend, "--token", TOKEN], store=store)
    assert info.value.code == 2
    monkeypatch.setenv("DSIEM_HEC_TOKEN", TOKEN)
    assert rejected_list.main(resend, store=store) == 0
    assert sink.audit_events()[0]["event"]["id"] == "rec-000001"


class RaisingStore(FakeStore):
    def __init__(self, error: Exception) -> None:
        super().__init__()
        self.error = error

    def get(self, name: str):
        raise self.error

    def list(self, prefix: str):
        raise self.error


@pytest.mark.parametrize(
    "error",
    [ApiError("get_object x: HTTP 503 ServiceUnavailable"), oci.exceptions.ServiceError(503, "X", {}, "down")],
    ids=["api-error", "raw-service-error"],
)
def test_cloud_failures_end_as_runtime_error_exit_3(error, capsys):
    store = RaisingStore(error)
    assert state_show.main(STATE_ARGS, store=store) == 3
    assert rejected_list.main([*STATE_ARGS, "--from", "2026-12-01", "--to", "2026-12-01"], store=store) == 3
    err = capsys.readouterr().err
    assert "ERROR:" in err and "Traceback" not in err


def test_state_set_refuses_a_position_inside_the_settle_delay(capsys):
    store = store_with_state(60)
    newest = NOW - timedelta(seconds=180)
    args = [*STATE_ARGS, "--dry-run"]
    assert state_set.main([*args, "--position", format_ts(newest + timedelta(seconds=1))], store=store, now=NOW) == 2
    assert "settle delay" in capsys.readouterr().err
    assert state_set.main([*args, "--position", format_ts(newest)], store=store, now=NOW) == 0
    assert state_set.main([*args, "--position", format_ts(NOW), "--settle-sec", "0"], store=store, now=NOW) == 0
