"""Secret redaction with positive controls: each test first shows that the token would appear."""

from __future__ import annotations

import io
import logging
from datetime import UTC, datetime, timedelta

from conftest import TOKEN, base_env
from fakes import FakeAudit, FakeClock, FakeStore, make_cloud, make_record

from dsiem_forwarder.__main__ import main
from dsiem_forwarder.jsonlog import setup_logging
from dsiem_forwarder.timefmt import StopSignal, format_ts

T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
START = T0 - timedelta(minutes=10)


def log_token_everywhere(log: logging.Logger) -> None:
    log.warning(f"message with {TOKEN}", extra={"header": f"Splunk {TOKEN}"})
    try:
        raise RuntimeError(f"request failed with {TOKEN}")
    except RuntimeError:
        log.exception("exception with the token in the trace")


def test_formatter_masks_a_registered_secret_in_message_fields_and_trace():
    stream = io.StringIO()
    formatter = setup_logging("fwd", "DEBUG", stream)
    log = logging.getLogger("dsiem.test")
    log_token_everywhere(log)
    assert stream.getvalue().count(TOKEN) >= 3  # control: without registration the token is visible
    stream.seek(0)
    stream.truncate()
    formatter.add_secret(TOKEN)
    log_token_everywhere(log)
    output = stream.getvalue()
    assert TOKEN not in output
    assert output.count("***") >= 3


def run_main_logging_the_token(env: dict[str, str], cloud) -> str:
    clock = FakeClock(T0)
    stop = StopSignal()

    def leak(_clock: FakeClock) -> None:
        log_token_everywhere(logging.getLogger("dsiem.test"))
        stop.set()

    clock.on_sleep = leak
    stream = io.StringIO()
    assert main(env, cloud_factory=lambda s: cloud, stream=stream, clock=clock, stop=stop, handle_signals=False) == 0
    return stream.getvalue()


def test_main_registers_the_plain_token(sink):
    cloud = make_cloud(FakeAudit([make_record(1, START + timedelta(seconds=1))]), FakeStore())
    output = run_main_logging_the_token(base_env(sink.url, DSIEM_START_AT=format_ts(START)), cloud)
    assert "message with ***" in output
    assert TOKEN not in output


def test_main_registers_the_token_from_the_vault(sink):
    cloud = make_cloud(FakeAudit([make_record(1, START + timedelta(seconds=1))]), FakeStore())
    url_ref, token_ref = "ocid1.vaultsecret.oc1..example1", "ocid1.vaultsecret.oc1..example2"
    cloud.secrets.values = {url_ref: sink.url, token_ref: TOKEN}
    env = base_env(DSIEM_START_AT=format_ts(START))
    del env["DSIEM_HEC_URL"], env["DSIEM_HEC_TOKEN"]
    env |= {"DSIEM_HEC_URL_SECRET_OCID": url_ref, "DSIEM_HEC_TOKEN_SECRET_OCID": token_ref}
    output = run_main_logging_the_token(env, cloud)
    assert "message with ***" in output
    assert TOKEN not in output
