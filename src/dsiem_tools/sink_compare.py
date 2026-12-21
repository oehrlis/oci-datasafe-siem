"""sink-compare: compare two HEC sink output files (lab equivalence run)."""

from __future__ import annotations

import json
import sys
from collections import Counter
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from . import common

AUDIT_SOURCETYPE = "oci:datasafe:audit"


def read_lines(text: str, label: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise common.ToolError(f"{label}:{number}: not JSON ({exc})") from exc
    return events


def load_source(location: str, args: Any) -> list[dict[str, Any]]:
    """Local path, or ``oci://<bucket>@<namespace>/<object>``."""
    if location.startswith("oci://"):
        rest = location[len("oci://") :]
        bucket_ns, _, name = rest.partition("/")
        bucket, _, namespace = bucket_ns.partition("@")
        if not bucket or not name:
            raise common.UsageError(f"expected oci://<bucket>@<namespace>/<object>: {location}")
        found = common.object_store(args, bucket, namespace or None).get(name)
        if found is None:
            raise common.ToolError(f"object not found: {location}")
        text = found[0].decode("utf-8")
    else:
        path = Path(location)
        if not path.is_file():
            raise common.ToolError(f"file not found: {location}")
        text = path.read_text(encoding="utf-8")
    if not text.strip():
        raise common.ToolError(f"{location} is empty - nothing to compare")
    return read_lines(text, location)


def audit_events(events: Iterable[dict[str, Any]], sourcetype: str) -> list[dict[str, Any]]:
    return [e for e in events if e.get("sourcetype") == sourcetype and isinstance(e.get("event"), dict)]


def summarise(events: list[dict[str, Any]]) -> dict[str, Any]:
    ids = Counter(str(e["event"].get("id")) for e in events)
    targets = Counter(str(e["event"].get("targetId", "")) for e in events)
    fields: set[str] = set()
    for e in events:
        fields.update(e["event"].keys())
    return {"ids": ids, "targets": targets, "fields": fields}


def compare(left: list[dict[str, Any]], right: list[dict[str, Any]]) -> dict[str, Any]:
    a, b = summarise(left), summarise(right)
    ids_a, ids_b = set(a["ids"]), set(b["ids"])
    targets = sorted(set(a["targets"]) | set(b["targets"]))
    return {
        "equal": ids_a == ids_b,
        "events": [len(left), len(right)],
        "unique_ids": [len(ids_a), len(ids_b)],
        "only_left": sorted(ids_a - ids_b),
        "only_right": sorted(ids_b - ids_a),
        "duplicates_left": sorted(i for i, n in a["ids"].items() if n > 1),
        "duplicates_right": sorted(i for i, n in b["ids"].items() if n > 1),
        "fields_only_left": sorted(a["fields"] - b["fields"]),
        "fields_only_right": sorted(b["fields"] - a["fields"]),
        "per_target": [{"target": t, "left": a["targets"].get(t, 0), "right": b["targets"].get(t, 0)} for t in targets],
    }


def markdown(report: dict[str, Any], left: str, right: str) -> str:
    lines = [
        "# Sink comparison",
        "",
        f"- Left: `{left}`",
        f"- Right: `{right}`",
        f"- Result: **{'EQUAL' if report['equal'] else 'DIFFERENT'}**",
        "",
        "| Measure | Left | Right |",
        "| --- | --- | --- |",
        f"| Audit events | {report['events'][0]} | {report['events'][1]} |",
        f"| Unique record ids | {report['unique_ids'][0]} | {report['unique_ids'][1]} |",
        f"| Ids only on this side | {len(report['only_left'])} | {len(report['only_right'])} |",
        f"| Duplicated ids | {len(report['duplicates_left'])} | {len(report['duplicates_right'])} |",
        f"| Fields only on this side | {len(report['fields_only_left'])} | {len(report['fields_only_right'])} |",
        "",
        "## Per target",
        "",
        "| Target | Left | Right |",
        "| --- | --- | --- |",
    ]
    lines.extend(f"| `{row['target']}` | {row['left']} | {row['right']} |" for row in report["per_target"])
    for key in ("only_left", "only_right", "fields_only_left", "fields_only_right"):
        if report[key]:
            lines.extend(["", f"## {key.replace('_', ' ').capitalize()}", ""])
            lines.extend(f"- `{value}`" for value in report[key][:500])
            if len(report[key]) > 500:
                lines.append(f"- ... {len(report[key]) - 500} more (see JSON report)")
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    p = common.parser("sink-compare", "Compare two sink JSONL files by record id, target and fields.")
    p.add_argument("left", help="first file (local path or oci://bucket@namespace/object)")
    p.add_argument("right", help="second file")
    p.add_argument("--sourcetype", default=AUDIT_SOURCETYPE, help="sourcetype of audit events")
    p.add_argument("--out-md", default=None, help="write the Markdown report to this file")
    p.add_argument("--out-json", default=None, help="write the JSON report to this file")
    args = p.parse_args(argv)

    def body() -> int:
        all_left, all_right = load_source(args.left, args), load_source(args.right, args)
        left = audit_events(all_left, args.sourcetype)
        right = audit_events(all_right, args.sourcetype)
        sys.stderr.write(
            f"INFO: compared sourcetype {args.sourcetype} only; skipped {len(all_left) - len(left)} (left) and "
            f"{len(all_right) - len(right)} (right) other events such as heartbeats and notices\n"
        )
        report = compare(left, right)
        report["skipped_other_sourcetypes"] = [len(all_left) - len(left), len(all_right) - len(right)]
        text = markdown(report, args.left, args.right)
        if args.out_md:
            Path(args.out_md).write_text(text, encoding="utf-8")
        if args.out_json:
            Path(args.out_json).write_text(json.dumps(report, indent=2), encoding="utf-8")
        if args.json:
            common.print_json(report)
        else:
            print(text, end="")
        return common.EXIT_OK if report["equal"] else common.EXIT_FINDING

    return common.run(body)


if __name__ == "__main__":
    raise SystemExit(main())
