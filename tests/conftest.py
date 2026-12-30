"""Shared fixtures: an in-process HEC sink and forwarder builders."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest
from fakes import COMPARTMENT, FakeAudit, FakeClock, FakeMetrics, FakeStore, make_cloud
from hecsink import SinkConfig, SinkServer, build_server, parse_fail_plan

from dsiem_forwarder.forwarder import Forwarder
from dsiem_forwarder.hec import HecClient
from dsiem_forwarder.settings import load_settings
from dsiem_forwarder.timefmt import StopSignal

TOKEN = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeee0001"


class Sink:
    def __init__(self, server: SinkServer) -> None:
        self.server = server

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.port}"

    def events(self) -> list[dict[str, Any]]:
        path = self.server.state.config.out
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    def audit_events(self) -> list[dict[str, Any]]:
        return [e for e in self.events() if e.get("sourcetype") == "oci:datasafe:audit"]

    def of_type(self, sourcetype: str) -> list[dict[str, Any]]:
        return [e for e in self.events() if e.get("sourcetype") == sourcetype]

    def set_plan(self, plan: str) -> None:
        self.server.state.config.fail_plan = parse_fail_plan(plan)

    @property
    def requests(self) -> int:
        return self.server.state.requests


@pytest.fixture
def sink_factory(tmp_path: Path):
    servers: list[SinkServer] = []

    def factory(**kwargs: Any) -> Sink:
        out = tmp_path / f"sink-{len(servers)}.jsonl"
        config = SinkConfig(tokens=[TOKEN], out=out, **kwargs)
        server = build_server("127.0.0.1:0", config).start_background()
        servers.append(server)
        return Sink(server)

    yield factory
    for server in servers:
        server.stop()


@pytest.fixture
def sink(sink_factory) -> Sink:
    return sink_factory()


def base_env(sink_url: str = "http://127.0.0.1:9", **overrides: str) -> dict[str, str]:
    env = {
        "DSIEM_ENVIRONMENT": "lab",
        "DSIEM_SOURCE_COMPARTMENT_OCID": COMPARTMENT,
        "DSIEM_STATE_BUCKET": "bkt-test",
        "DSIEM_HEC_URL": sink_url,
        "DSIEM_HEC_TOKEN": TOKEN,
        "DSIEM_HEC_TLS_VERIFY": "false",
        "DSIEM_WORKER_NAME": "fwd-test",
        "DSIEM_TRAIL_CHECK_SEC": "0",
        "DSIEM_RECOUNT_EVERY_SEC": "0",
    }
    env.update(overrides)
    return env


class Harness:
    """A forwarder wired to fakes and a sink, driven pass by pass."""

    def __init__(
        self,
        sink: Sink,
        env: dict[str, str],
        audit: FakeAudit,
        store: FakeStore,
        clock: FakeClock,
        metrics: FakeMetrics | None,
    ) -> None:
        self.sink = sink
        self.settings = load_settings(env)
        self.audit = audit
        self.store = store
        self.clock = clock
        self.metrics = metrics
        self.stop = StopSignal()
        self.cloud = make_cloud(audit, store, metrics)
        self.forwarder = Forwarder(
            self.settings,
            self.cloud,
            HecClient(sink.url, TOKEN, timeout=5, verify=False),
            clock=clock,
            stop=self.stop,
        )

    def state(self) -> dict[str, Any]:
        data, _ = self.store.objects[f"{self.settings.state_prefix}position.json"]
        return json.loads(data)


@pytest.fixture
def harness(sink):
    def build(
        audit: FakeAudit | None = None,
        store: FakeStore | None = None,
        clock: FakeClock | None = None,
        metrics: FakeMetrics | None = None,
        target_sink: Sink | None = None,
        **env: str,
    ) -> Harness:
        used_sink = target_sink or sink
        return Harness(
            used_sink,
            base_env(used_sink.url, **env),
            audit or FakeAudit(),
            store or FakeStore(),
            clock or FakeClock(),
            metrics,
        )

    return build


class ListHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)

    def messages(self, level: int = logging.DEBUG) -> list[str]:
        return [r.getMessage() for r in self.records if r.levelno >= level]

    def find(self, fragment: str) -> list[logging.LogRecord]:
        return [r for r in self.records if fragment in r.getMessage()]


@pytest.fixture
def logs():
    handler = ListHandler()
    logger = logging.getLogger("dsiem")
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    yield handler
    logger.removeHandler(handler)


@pytest.fixture(autouse=True)
def quiet_logger():
    logger = logging.getLogger("dsiem")
    yield
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
