"""rejected-list: list parked records and optionally re-send them to the HEC."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any

from dsiem_forwarder.cloud import ObjectStore
from dsiem_forwarder.envelope import audit_envelope
from dsiem_forwarder.hec import HecClient, encode_event

from . import common
from .state_show import state_args


def day_prefixes(prefix: str, start: date, end: date) -> list[str]:
    days = (end - start).days
    return [f"{prefix}rejected/{start + timedelta(days=i):%Y-%m-%d}/" for i in range(days + 1)]


def main(argv: Sequence[str] | None = None, store: ObjectStore | None = None, hec: HecClient | None = None) -> int:
    p = common.parser("rejected-list", "List parked (rejected) records; optionally re-send them.")
    state_args(p)
    p.add_argument("--from", dest="start", required=True, help="first UTC date (YYYY-MM-DD)")
    p.add_argument("--to", dest="end", required=True, help="last UTC date (YYYY-MM-DD)")
    p.add_argument("--resend", action="store_true", help="re-send to the HEC and move to rejected/resent/")
    p.add_argument("--dry-run", action="store_true", help="with --resend: show what would be sent")
    p.add_argument("--url", help="HEC base URL (with --resend)")
    common.add_token_args(p)
    p.add_argument("--environment", help="environment label for the envelope (with --resend)")
    p.add_argument("--sourcetype", default="oci:datasafe:audit")
    p.add_argument("--index", default=None)
    p.add_argument("--insecure", action="store_true")
    p.add_argument("--ca-file", help="CA bundle to verify the HEC certificate (with --resend)")
    args = p.parse_args(argv)

    def body() -> int:
        try:
            start, end = date.fromisoformat(args.start), date.fromisoformat(args.end)
        except ValueError as exc:
            raise common.UsageError(f"dates must be YYYY-MM-DD: {exc}") from exc
        if end < start:
            raise common.UsageError("--to lies before --from")
        sending = args.resend and not args.dry_run
        client = hec
        if sending and client is None:
            token = common.resolve_token(args)
            if not (args.url and token and args.environment):
                raise common.UsageError(
                    "--resend needs --url, --environment and a token: "
                    f"--token-secret, --token-stdin or ${common.TOKEN_ENV}"
                )
            if args.insecure and args.ca_file:
                raise common.UsageError("--insecure and --ca-file exclude each other")
            client = HecClient(args.url, token, 30, verify=args.ca_file or not args.insecure)
        if args.resend and not args.environment:
            raise common.UsageError("--resend needs --environment")
        used = store or common.object_store(args, args.bucket, args.namespace)
        names = [n for prefix in day_prefixes(args.prefix, start, end) for n in used.list(prefix)]
        by_status: Counter[str] = Counter()
        resent: Counter[str] = Counter()
        rows: list[dict[str, Any]] = []
        for name in names:
            found = used.get(name)
            if found is None:
                common.info(f"{name} vanished while listing; skipped")
                continue
            parked = json.loads(found[0])
            status = str(parked.get("hec_status"))
            by_status[status] += 1
            row = {"object": name, "status": status, "id": parked.get("record", {}).get("id")}
            if args.resend:
                payload = audit_envelope(
                    parked["record"], args.environment, args.sourcetype, args.index, parked.get("forwarder")
                )
                if not sending:
                    row["action"] = f"would send {len(encode_event(payload))} bytes"
                else:
                    assert client is not None
                    result = client.post(encode_event(payload))
                    row["action"] = f"HTTP {result.status}"
                    resent[str(result.status)] += 1
                    if result.status == 200:
                        target = name.replace(f"{args.prefix}rejected/", f"{args.prefix}rejected/resent/", 1)
                        used.put(target, found[0])
                        used.delete(name)
            rows.append(row)
        result = {"objects": len(names), "by_status": dict(by_status), "resent": dict(resent), "rows": rows}
        if args.json:
            common.print_json(result)
        else:
            common.print_table(
                rows, ["object", "status", "id", "action"] if args.resend else ["object", "status", "id"]
            )
            print(f"objects: {len(names)}, by HEC status: {dict(by_status)}")
            if args.resend:
                print("DRY RUN: nothing sent" if not sending else f"re-sent by status: {dict(resent)}")
        if sending and any(code != "200" for code in resent):
            return common.EXIT_FINDING
        return common.EXIT_OK

    return common.run(body)


if __name__ == "__main__":
    raise SystemExit(main())
