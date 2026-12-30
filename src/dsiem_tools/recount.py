"""recount: independent completeness check against the Data Safe API.

Counts records per collection-time window (bounded windows, same filter rules as
the forwarder) and compares them either with the windows stored in a state
object or with the record ids in a sink JSONL file. Counts come from listing
records, never from the ungrouped analytics total (FR-4, FR-5).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from dsiem_forwarder.cloud import ApiError, AuditApi, ObjectStore
from dsiem_forwarder.partition import QueryGroup, build_groups
from dsiem_forwarder.reading import iter_pages
from dsiem_forwarder.timefmt import format_ts, parse_ts

from . import common
from .sink_compare import audit_events, load_source
from .state_show import load_state


def api_records(
    api: AuditApi, compartment: str, groups: Sequence[QueryGroup], start: datetime, end: datetime, page_limit: int
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for group in groups:
        for page in iter_pages(api, compartment, group, start, end, page_limit):
            records.extend(page)
    return records


def windows_between(start: datetime, end: datetime, width: int) -> list[tuple[datetime, datetime]]:
    result: list[tuple[datetime, datetime]] = []
    cursor = start
    while cursor < end:
        upper = min(cursor + timedelta(seconds=width), end)
        result.append((cursor, upper))
        cursor = upper
    return result


def main(
    argv: Sequence[str] | None = None,
    api: AuditApi | None = None,
    store: ObjectStore | None = None,
) -> int:
    p = common.parser("recount", "Compare API record counts with a state object or a sink JSONL file.")
    p.add_argument("--compartment", required=True, help="source compartment OCID (read with subtree)")
    p.add_argument("--from", dest="start", required=True, help="range start (ISO-8601 or relative like -24h)")
    p.add_argument("--to", dest="end", required=True, help="range end (ISO-8601 or relative)")
    p.add_argument("--target", action="append", default=[], help="restrict to target OCID (repeatable)")
    p.add_argument("--window-sec", type=int, default=300, help="window width for JSONL comparison")
    p.add_argument("--page-limit", type=int, default=2000, help="audit page size (max 5000)")
    p.add_argument("--filter-max-chars", type=int, default=3000, help="maximum filter length")
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--jsonl", help="sink output file (local path or oci://bucket@namespace/object)")
    source.add_argument("--bucket", help="state bucket (compare with stored windows)")
    p.add_argument("--prefix", help="state prefix, with --bucket")
    p.add_argument("--namespace", default=None)
    args = p.parse_args(argv)

    def body() -> int:
        start, end = common.parse_time_arg(args.start), common.parse_time_arg(args.end)
        if end <= start:
            raise common.UsageError("--to must lie after --from")
        if args.bucket and not args.prefix:
            raise common.UsageError("--bucket needs --prefix")
        groups = build_groups(args.target, args.filter_max_chars) if args.target else (QueryGroup(),)
        used_api = api or common.audit_api(args)
        rows: list[dict[str, Any]] = []
        missing_ids: list[str] = []
        per_target_api: Counter[str] = Counter()
        try:
            if args.bucket:
                used_store = store or common.object_store(args, args.bucket, args.namespace)
                state, _, _ = load_state(used_store, args.prefix)
                inside = [w for w in state.windows if parse_ts(w.start) >= start and parse_ts(w.end) <= end]
                outside = len(state.windows) - len(inside)
                if outside:
                    common.info(f"{outside} stored window(s) outside the range skipped")
                if not inside:
                    raise common.ToolError("no stored window lies inside the range - nothing was checked")
                for window in inside:
                    records = api_records(
                        used_api,
                        args.compartment,
                        groups,
                        parse_ts(window.start),
                        parse_ts(window.end),
                        args.page_limit,
                    )
                    per_target_api.update(str(r.get("targetId", "")) for r in records)
                    rows.append(
                        {
                            "from": window.start,
                            "to": window.end,
                            "api": len(records),
                            "delivered": window.count,
                            "difference": window.count - len(records),
                        }
                    )
            else:
                events = audit_events(load_source(args.jsonl, args), "oci:datasafe:audit")
                delivered: dict[tuple[str, str], set[str]] = {}
                bounds = windows_between(start, end, args.window_sec)
                no_stamp = outside_range = 0
                for event in events:
                    record = event["event"]
                    stamp = record.get("timeCollected")
                    if not stamp:
                        no_stamp += 1
                        continue
                    moment = parse_ts(str(stamp))
                    if not start <= moment < end:
                        outside_range += 1
                        continue
                    for low, high in bounds:
                        if low <= moment < high:
                            delivered.setdefault((format_ts(low), format_ts(high)), set()).add(str(record.get("id")))
                            break
                if no_stamp or outside_range:
                    common.info(
                        f"skipped {no_stamp} event(s) without timeCollected and {outside_range} outside the range"
                    )
                for low, high in bounds:
                    records = api_records(used_api, args.compartment, groups, low, high, args.page_limit)
                    per_target_api.update(str(r.get("targetId", "")) for r in records)
                    api_ids = {str(r.get("id")) for r in records}
                    got = delivered.get((format_ts(low), format_ts(high)), set())
                    missing = sorted(api_ids - got)
                    missing_ids.extend(missing)
                    rows.append(
                        {
                            "from": format_ts(low),
                            "to": format_ts(high),
                            "api": len(api_ids),
                            "delivered": len(got & api_ids),
                            "difference": -len(missing),
                        }
                    )
        except ApiError as exc:
            raise common.ToolError(str(exc)) from exc
        failing = [r for r in rows if r["difference"] < 0]
        result = {
            "windows": rows,
            "windows_checked": len(rows),
            "windows_missing": len(failing),
            "missing_ids": missing_ids,
            "api_per_target": dict(per_target_api),
        }
        if args.json:
            common.print_json(result)
        else:
            common.print_table(rows, ["from", "to", "api", "delivered", "difference"])
            print(f"windows checked: {len(rows)}, with missing records: {len(failing)}")
            for record_id in missing_ids:
                print(f"missing: {record_id}")
        return common.EXIT_FINDING if failing else common.EXIT_OK

    return common.run(body)


if __name__ == "__main__":
    raise SystemExit(main())
