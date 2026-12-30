#!/usr/bin/env python3
# ------------------------------------------------------------------------------
# OraDBA - Oracle Database Infrastructure and Security, 5630 Muri, Switzerland
# ------------------------------------------------------------------------------
# Name.......: hecsink.py
# Author.....: Stefan Oehrli (oes) stefan.oehrli@oradba.ch
# Editor.....: Stefan Oehrli
# Date.......: 2026.12.30
# Version....: v0.2.0
# Purpose....: Deterministic stand-in for a Splunk HTTP Event Collector, for
#              tests, CI and lab equivalence runs. Writes accepted events as
#              JSON Lines.
# Notes......: Python standard library only. Built from the public Splunk HEC
#              documentation. Usable in-process (port 0) or as a server.
# License....: Apache License Version 2.0, January 2004 as shown
#              at http://www.apache.org/licenses/
# ------------------------------------------------------------------------------
"""Splunk HEC test sink."""

from __future__ import annotations

import argparse
import json
import os
import signal
import ssl
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

EVENT_PATHS = ("/services/collector/event", "/services/collector/event/1.0")
HEALTH_PATH = "/services/collector/health"


def parse_fail_plan(text: str | None) -> list[tuple[int, int, int]]:
    """``1-3:503,10:429`` -> [(1, 3, 503), (10, 10, 429)]."""
    plan: list[tuple[int, int, int]] = []
    if not text:
        return plan
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        span, _, status = part.partition(":")
        low, _, high = span.partition("-")
        try:
            first, last, code = int(low), int(high or low), int(status)
        except ValueError as exc:
            raise ValueError(f"invalid fail plan entry {part!r}") from exc
        if first < 1 or last < first:
            raise ValueError(f"invalid request range in {part!r}")
        plan.append((first, last, code))
    return plan


def split_events(body: str) -> list[Any]:
    """Parse concatenated or newline-separated JSON values."""
    decoder = json.JSONDecoder()
    events: list[Any] = []
    index = 0
    length = len(body)
    while True:
        while index < length and body[index] in " \t\r\n":
            index += 1
        if index >= length:
            return events
        value, index = decoder.raw_decode(body, index)
        events.append(value)


@dataclass
class SinkConfig:
    tokens: list[str]
    out: Path = Path("out/events.jsonl")
    max_bytes: int = 1_000_000
    fail_plan: list[tuple[int, int, int]] = field(default_factory=list)
    reject_field: tuple[str, str] | None = None
    # Splunk may index the events before an invalid one and still answer 400 for the request.
    partial_reject: bool = False
    latency_ms: int = 0
    control: bool = False
    healthy: bool = True


class SinkState:
    def __init__(self, config: SinkConfig) -> None:
        self.config = config
        self.lock = threading.Lock()
        self.seq = 0
        self.requests = 0
        self.accepted = 0
        self.rejected: dict[str, int] = {}
        config.out.parent.mkdir(parents=True, exist_ok=True)
        self.out = config.out.open("a", encoding="utf-8")

    def next_seq(self) -> int:
        with self.lock:
            self.seq += 1
            self.requests += 1
            return self.seq

    def planned_status(self, seq: int) -> int | None:
        for first, last, code in self.config.fail_plan:
            if first <= seq <= last:
                return code
        return None

    def count_rejected(self, status: int) -> None:
        with self.lock:
            self.rejected[str(status)] = self.rejected.get(str(status), 0) + 1

    def store(self, events: list[dict[str, Any]], seq: int, token: str) -> None:
        received = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        with self.lock:
            for event in events:
                line = dict(event)
                line["_sink"] = {"received_at": received, "request_seq": seq, "token_suffix": token[-4:]}
                self.out.write(json.dumps(line, ensure_ascii=False) + "\n")
            self.out.flush()
            self.accepted += len(events)

    def stats(self) -> dict[str, Any]:
        with self.lock:
            return {
                "requests": self.requests,
                "accepted_events": self.accepted,
                "rejected_requests": dict(self.rejected),
            }

    def close(self) -> None:
        self.out.close()


class Handler(BaseHTTPRequestHandler):
    server: SinkServer
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        return

    def _reply(self, status: int, body: dict[str, Any] | None) -> None:
        data = json.dumps(body).encode("utf-8") if body is not None else b""
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _log(self, seq: int, status: int, events: int, size: int, started: float) -> None:
        line = {
            "ts": datetime.now(UTC).isoformat(),
            "seq": seq,
            "status": status,
            "events": events,
            "bytes": size,
            "ms": round((time.monotonic() - started) * 1000, 1),
        }
        # Request log on stderr: stdout of a process embedding the sink stays untouched.
        sys.stderr.write(json.dumps(line) + "\n")
        sys.stderr.flush()

    def do_GET(self) -> None:
        state = self.server.state
        if self.path == HEALTH_PATH:
            if state.config.healthy:
                self._reply(200, {"text": "HEC is healthy", "code": 17})
            else:
                self._reply(503, {"text": "HEC is unhealthy, queues are full", "code": 18})
        elif self.path == "/sink/stats":
            self._reply(200, state.stats())
        else:
            self._reply(404, {"text": "The requested URL was not found on this server.", "code": 404})

    def do_POST(self) -> None:
        state = self.server.state
        started = time.monotonic()
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if self.path == "/sink/control":
            self._control(raw)
            return
        if self.path not in EVENT_PATHS:
            self._reply(404, {"text": "The requested URL was not found on this server.", "code": 404})
            return
        seq = state.next_seq()
        if state.config.latency_ms:
            time.sleep(state.config.latency_ms / 1000)
        status, body, events, token = self._evaluate(seq, raw)
        if events:
            state.store(events, seq, token)
        if status != 200:
            state.count_rejected(status)
        self._reply(status, body)
        self._log(seq, status, len(events), len(raw), started)

    def _evaluate(self, seq: int, raw: bytes) -> tuple[int, dict[str, Any] | None, list[dict[str, Any]], str]:
        config = self.server.state.config
        header = self.headers.get("Authorization")
        if header is None:
            return 401, {"text": "Token is required", "code": 2}, [], ""
        scheme, _, token = header.partition(" ")
        if scheme != "Splunk" or not token.strip():
            return 401, {"text": "Invalid authorization", "code": 3}, [], ""
        token = token.strip()
        if token not in config.tokens:
            return 403, {"text": "Invalid token", "code": 4}, [], token
        planned = self.server.state.planned_status(seq)
        if planned == 503:
            return 503, {"text": "Server is busy", "code": 9}, [], token
        if planned is not None:
            return planned, None if planned == 429 else {"text": "Planned failure", "code": 8}, [], token
        if len(raw) > config.max_bytes:
            text = f"Content-Length of {len(raw)} too large (maximum is {config.max_bytes})"
            return 413, {"text": text, "code": 27}, [], token
        if not raw.strip():
            return 400, {"text": "No data", "code": 5}, [], token
        try:
            values = split_events(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return 400, {"text": "Invalid data format", "code": 6, "invalid-event-number": 0}, [], token
        for index, value in enumerate(values):
            if not isinstance(value, dict):
                return 400, {"text": "Invalid data format", "code": 6, "invalid-event-number": index}, [], token
            if "event" not in value:
                return 400, {"text": "Event field is required", "code": 12, "invalid-event-number": index}, [], token
            if value["event"] in ("", None, {}, []):
                return (
                    400,
                    {"text": "Event field cannot be blank", "code": 13, "invalid-event-number": index},
                    [],
                    token,
                )
            if config.reject_field is not None:
                name, expected = config.reject_field
                event = value["event"]
                if isinstance(event, dict) and str(event.get(name)) == expected and name in event:
                    stored = values[:index] if config.partial_reject else []
                    return 400, {"text": "Invalid data format", "code": 6, "invalid-event-number": index}, stored, token
        return 200, {"text": "Success", "code": 0}, values, token

    def _control(self, raw: bytes) -> None:
        state = self.server.state
        if not state.config.control:
            self._reply(404, {"text": "control endpoint disabled", "code": 404})
            return
        try:
            request = json.loads(raw or b"{}")
            if "fail_plan" in request:
                state.config.fail_plan = parse_fail_plan(request["fail_plan"])
            if "healthy" in request:
                state.config.healthy = bool(request["healthy"])
            if "reject_field" in request:
                value = request["reject_field"]
                state.config.reject_field = tuple(value.split("=", 1)) if value else None  # type: ignore[assignment]
            if "partial_reject" in request:
                state.config.partial_reject = bool(request["partial_reject"])
        except (ValueError, AttributeError) as exc:
            self._reply(400, {"text": str(exc), "code": 6})
            return
        self._reply(200, {"text": "ok", "code": 0})


class SinkServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], config: SinkConfig) -> None:
        super().__init__(address, Handler)
        self.state = SinkState(config)
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return self.server_address[1]

    def start_background(self) -> SinkServer:
        self._thread = threading.Thread(target=self.serve_forever, name="hec-sink", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self.shutdown()
        self.server_close()
        self.state.close()


def build_server(listen: str, config: SinkConfig, cert: str | None = None, key: str | None = None) -> SinkServer:
    host, _, port = listen.rpartition(":")
    server = SinkServer((host or "127.0.0.1", int(port)), config)
    if cert and key:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
    return server


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    env = os.environ
    parser = argparse.ArgumentParser(prog="hecsink", description="Splunk HEC test sink")
    parser.add_argument("--listen", default=env.get("HECSINK_LISTEN", "127.0.0.1:8088"))
    parser.add_argument("--token", action="append", default=None, help="accepted token (repeatable)")
    parser.add_argument("--out", default=env.get("HECSINK_OUT", "out/events.jsonl"))
    parser.add_argument("--max-bytes", type=int, default=int(env.get("HECSINK_MAX_BYTES", "1000000")))
    parser.add_argument("--tls-cert", default=env.get("HECSINK_TLS_CERT"))
    parser.add_argument("--tls-key", default=env.get("HECSINK_TLS_KEY"))
    parser.add_argument("--fail-plan", default=env.get("HECSINK_FAIL_PLAN"))
    parser.add_argument("--reject-field", default=env.get("HECSINK_REJECT_FIELD"), help="name=value")
    parser.add_argument(
        "--partial-reject",
        action="store_true",
        default=env.get("HECSINK_PARTIAL_REJECT", "").lower() == "true",
        help="with --reject-field: store the events before the rejected one, then answer 400",
    )
    parser.add_argument("--latency-ms", type=int, default=int(env.get("HECSINK_LATENCY_MS", "0")))
    parser.add_argument("--control", action="store_true", default=env.get("HECSINK_CONTROL", "").lower() == "true")
    args = parser.parse_args(argv)
    if not args.token:
        env_tokens = [t.strip() for t in env.get("HECSINK_TOKEN", "").split(",") if t.strip()]
        if not env_tokens:
            parser.error("at least one --token (or HECSINK_TOKEN) is required")
        args.token = env_tokens
    if args.reject_field and "=" not in args.reject_field:
        parser.error("--reject-field must be name=value")
    try:
        args.plan = parse_fail_plan(args.fail_plan)
    except ValueError as exc:
        parser.error(str(exc))
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config = SinkConfig(
        tokens=args.token,
        out=Path(args.out),
        max_bytes=args.max_bytes,
        fail_plan=args.plan,
        reject_field=tuple(args.reject_field.split("=", 1)) if args.reject_field else None,  # type: ignore[arg-type]
        partial_reject=args.partial_reject,
        latency_ms=args.latency_ms,
        control=args.control,
    )
    server = build_server(args.listen, config, args.tls_cert, args.tls_key)
    sys.stdout.write(json.dumps({"msg": "hec-sink listening", "listen": args.listen, "out": args.out}) + "\n")
    sys.stdout.flush()

    def on_term(_signum: int, _frame: object) -> None:
        # serve_forever() must be stopped from another thread.
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, on_term)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        server.state.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
