"""hec-smoke: check that a HEC endpoint is reachable and accepts the token."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

import requests

from dsiem_forwarder.hec import HecClient, encode_event
from dsiem_forwarder.settings import check_hec_url

from . import common


def main(argv: Sequence[str] | None = None, session: requests.Session | None = None) -> int:
    p = common.parser(
        "hec-smoke",
        "Check a HEC endpoint: health, then one marked test event. "
        f"The token comes from --token-secret, --token-stdin or ${common.TOKEN_ENV}.",
    )
    p.add_argument("--url", help="HEC base URL, e.g. https://splunk.example.com:8088")
    p.add_argument("--url-secret", help="Vault secret OCID holding the URL")
    common.add_token_args(p)
    p.add_argument("--index", default=None)
    p.add_argument("--sourcetype", default="oci:datasafe:forwarder")
    p.add_argument("--insecure", action="store_true", help="skip certificate verification")
    p.add_argument("--ca-file", help="CA bundle to verify the HEC certificate (like DSIEM_HEC_CA_FILE)")
    p.add_argument("--timeout", type=int, default=15)
    args = p.parse_args(argv)

    def body() -> int:
        if args.insecure and args.ca_file:
            raise common.UsageError("--insecure and --ca-file exclude each other")
        url = args.url or (common.read_secret(args, args.url_secret) if args.url_secret else None)
        token = common.resolve_token(args)
        if not url or not token:
            raise common.UsageError(
                f"need --url or --url-secret, and a token: --token-secret, --token-stdin or ${common.TOKEN_ENV}"
            )
        problem = check_hec_url(url, not args.insecure)
        if problem:
            raise common.UsageError(f"--url {problem}")
        http = session or requests.Session()
        verify: bool | str = args.ca_file or not args.insecure
        client = HecClient(url, token, args.timeout, verify=verify, session=session)
        base = url.rstrip("/")
        steps: list[dict[str, object]] = []
        ok = True
        try:
            health = http.get(f"{base}/services/collector/health", timeout=args.timeout, verify=verify)
            steps.append({"step": "health", "status": health.status_code, "body": health.text[:200]})
            ok = ok and health.status_code == 200
            marker = f"dsiem-smoke-{uuid.uuid4().hex[:12]}"
            event: dict[str, object] = {
                "time": round(datetime.now(UTC).timestamp(), 3),
                "source": "dsiem:hec-smoke",
                "sourcetype": args.sourcetype,
                "event": {"marker": marker, "tool": "hec-smoke"},
            }
            if args.index:
                event["index"] = args.index
            sent = client.post(encode_event(event))
            if sent.status == 0:
                raise common.ToolError(f"HEC not reachable: {sent.text}")
            steps.append({"step": "event", "status": sent.status, "body": sent.text[:200]})
            ok = ok and sent.status == 200
        except requests.RequestException as exc:
            raise common.ToolError(f"HEC not reachable: {exc}") from exc
        result = {"ok": ok, "steps": steps, "marker": marker}
        if args.json:
            common.print_json(result)
        else:
            for step in steps:
                print(f"{step['step']}: HTTP {step['status']} {step['body']}")
            print(f"marker: {marker}")
            print(f'search: index={args.index or "*"} "{marker}"')
            print("OK" if ok else "FAILED")
        return common.EXIT_OK if ok else common.EXIT_FINDING

    return common.run(body)


if __name__ == "__main__":
    raise SystemExit(main())
