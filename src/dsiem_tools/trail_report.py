"""trail-report: audit trails in a compartment subtree with health findings (FR-8)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from dsiem_forwarder.checks import classify_trail
from dsiem_forwarder.cloud import ApiError, AuditApi

from . import common


def main(argv: Sequence[str] | None = None, api: AuditApi | None = None) -> int:
    p = common.parser("trail-report", "List audit trails with status, lifecycle and findings.")
    p.add_argument("--compartment", required=True, help="compartment OCID (read with subtree)")
    p.add_argument("--limit", type=int, default=500, help="page size of the trail listing")
    p.add_argument("--findings-only", action="store_true", help="print only trails with a finding")
    args = p.parse_args(argv)

    def body() -> int:
        used = api or common.audit_api(args)
        try:
            trails = used.list_trails(args.compartment, args.limit)
        except ApiError as exc:
            raise common.ToolError(str(exc)) from exc
        if not trails:
            raise common.ToolError("no audit trail returned - check the read data-safe-audit-trails permission")
        now = datetime.now(UTC)
        rows: list[dict[str, Any]] = []
        for trail in trails:
            rows.append(
                {
                    "trail": trail.get("id"),
                    "target": trail.get("targetId"),
                    "status": trail.get("status"),
                    "lifecycle": trail.get("lifecycleState"),
                    "details": trail.get("lifecycleDetails", ""),
                    "finding": classify_trail(trail, now) or "",
                }
            )
        findings = [r for r in rows if r["finding"]]
        shown = findings if args.findings_only else rows
        if args.findings_only and len(shown) < len(rows):
            common.info(f"{len(rows) - len(shown)} trail(s) without finding not shown (--findings-only)")
        if args.json:
            common.print_json({"trails": len(rows), "findings": len(findings), "rows": shown})
        else:
            common.print_table(shown, ["trail", "target", "status", "lifecycle", "finding", "details"])
            print(f"trails: {len(rows)}, with finding: {len(findings)}")
        return common.EXIT_FINDING if findings else common.EXIT_OK

    return common.run(body)


if __name__ == "__main__":
    raise SystemExit(main())
