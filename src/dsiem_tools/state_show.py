"""state-show: print a forwarder's state object."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from dsiem_forwarder.cloud import ObjectStore
from dsiem_forwarder.state import ForwarderState, StateFormatError
from dsiem_forwarder.timefmt import format_ts

from . import common


def state_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--bucket", required=True, help="state bucket")
    p.add_argument("--prefix", required=True, help="state prefix, e.g. dsiem/fwd-01/")
    p.add_argument("--namespace", default=None, help="Object Storage namespace (looked up when omitted)")


def load_state(store: ObjectStore, prefix: str) -> tuple[ForwarderState, str, str]:
    name = f"{prefix}position.json"
    found = store.get(name)
    if found is None:
        raise common.ToolError(f"state object {name} does not exist")
    data, etag = found
    if not data:
        raise common.ToolError(f"state object {name} is empty")
    try:
        return ForwarderState.from_bytes(data), etag, name
    except StateFormatError as exc:
        raise common.ToolError(str(exc)) from exc


def summary(state: ForwarderState, etag: str, name: str, windows: int, now: datetime) -> dict[str, Any]:
    return {
        "object": name,
        "etag": etag,
        "forwarder": state.forwarder,
        "written_at": state.written_at,
        "position": format_ts(state.position),
        "position_age_sec": round((now - state.position).total_seconds(), 1),
        "delivered_total": state.delivered_total,
        "rejected_total": state.rejected_total,
        "windows_kept": len(state.windows),
        "last_windows": [w.to_json() for w in state.windows[-windows:]],
    }


def main(argv: Sequence[str] | None = None, store: ObjectStore | None = None) -> int:
    p = common.parser("state-show", "Print a forwarder's state object (read-only).")
    state_args(p)
    p.add_argument("--windows", type=int, default=10, help="number of last windows to print")
    args = p.parse_args(argv)

    def body() -> int:
        used = store or common.object_store(args, args.bucket, args.namespace)
        state, etag, name = load_state(used, args.prefix)
        info = summary(state, etag, name, args.windows, datetime.now(UTC))
        if args.json:
            common.print_json(info)
            return common.EXIT_OK
        for key, value in info.items():
            if key != "last_windows":
                print(f"{key}: {value}")
        print("")
        common.print_table(info["last_windows"], ["from", "to", "count", "partition"])
        return common.EXIT_OK

    return common.run(body)


if __name__ == "__main__":
    raise SystemExit(main())
