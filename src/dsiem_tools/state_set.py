"""state-set: move a forwarder's position (rewind to re-deliver, or skip a gap).

The forwarder writes its state object after every committed window, so the
object's ``written_at`` is its sign of life. The tool refuses while that is
younger than ``--idle-min`` minutes unless ``--force``. Even with ``--force`` the
write is conditional on the ETag that was read; a running forwarder's next
write then fails with 412 and it stops (exit 4) instead of overwriting.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from dsiem_forwarder.cloud import ApiError, ObjectStore, PreconditionFailed
from dsiem_forwarder.timefmt import format_ts, parse_ts, truncate_ms

from . import common
from .state_show import load_state, state_args


def main(argv: Sequence[str] | None = None, store: ObjectStore | None = None, now: datetime | None = None) -> int:
    p = common.parser("state-set", "Move a forwarder's position (rewind or skip).")
    state_args(p)
    p.add_argument("--position", required=True, help="new position: ISO-8601 UTC or relative to the current one (-6h)")
    p.add_argument("--idle-min", type=int, default=15, help="minimum age of the last state write in minutes")
    p.add_argument(
        "--settle-sec",
        type=int,
        default=180,
        help="settle delay of the forwarder (DSIEM_SETTLE_DELAY_SEC); newest settable position = now minus this",
    )
    p.add_argument("--force", action="store_true", help="write although the forwarder looks alive")
    p.add_argument("--dry-run", action="store_true", help="show old and new position, write nothing")
    args = p.parse_args(argv)

    def body() -> int:
        current_time = now or datetime.now(UTC)
        used = store or common.object_store(args, args.bucket, args.namespace)
        state, etag, name = load_state(used, args.prefix)
        new_position = truncate_ms(common.parse_time_arg(args.position, state.position))
        horizon = truncate_ms(current_time - timedelta(seconds=args.settle_sec))
        if new_position > horizon:
            raise common.UsageError(
                f"new position {format_ts(new_position)} lies after now minus the settle delay "
                f"({args.settle_sec} s, newest allowed {format_ts(horizon)}): records of that range are not final yet "
                "and would never be read"
            )
        print(f"object: {name}")
        print(f"etag: {etag}")
        print(f"old position: {format_ts(state.position)}")
        print(f"new position: {format_ts(new_position)}")
        age_min = None
        if state.written_at:
            age_min = (current_time - parse_ts(state.written_at)).total_seconds() / 60
            print(f"last write: {state.written_at} ({age_min:.1f} min ago)")
        if age_min is not None and age_min < args.idle_min and not args.force:
            print(
                f"REFUSED: the forwarder wrote its state {age_min:.1f} min ago (< {args.idle_min} min); "
                "stop it first or use --force"
            )
            return common.EXIT_FINDING
        if args.dry_run:
            print("DRY RUN: nothing written")
            return common.EXIT_OK
        state.position = new_position
        try:
            new_etag = used.put(name, state.to_bytes(current_time), if_match=etag)
        except PreconditionFailed as exc:
            raise common.ToolError(f"state changed since it was read (412), nothing written: {exc}") from exc
        except ApiError as exc:
            raise common.ToolError(str(exc)) from exc
        print(f"written, new etag: {new_etag}")
        return common.EXIT_OK

    return common.run(body)


if __name__ == "__main__":
    raise SystemExit(main())
