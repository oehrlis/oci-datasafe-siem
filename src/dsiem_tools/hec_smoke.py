"""hec-smoke: check that a HEC endpoint is reachable and accepts the token."""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

import requests

from dsiem_forwarder.settings import check_hec_url

from . import common


def resolve_secret(args: object, secret_id: str) -> str:
    import oci

    from dsiem_forwarder.ocicloud import OciSecrets

    config, signer = common.oci_config(args)  # type: ignore[arg-type]
    kwargs = {"signer": signer} if signer is not None else {}
    try:
        return OciSecrets(oci.secrets.SecretsClient(config, **kwargs)).read(secret_id)
    except Exception as exc:
        raise common.ToolError(f"cannot read secret {secret_id}: {exc}") from exc


def main(argv: Sequence[str] | None = None, session: requests.Session | None = None) -> int:
    p = common.parser("hec-smoke", "Check a HEC endpoint: health, then one marked test event.")
    p.add_argument("--url", help="HEC base URL, e.g. https://splunk.example.com:8088")
    p.add_argument("--token", help="HEC token (prefer --token-secret)")
    p.add_argument("--url-secret", help="Vault secret OCID holding the URL")
    p.add_argument("--token-secret", help="Vault secret OCID holding the token")
    p.add_argument("--index", default=None)
    p.add_argument("--sourcetype", default="oci:datasafe:forwarder")
    p.add_argument("--insecure", action="store_true", help="skip certificate verification")
    p.add_argument("--timeout", type=int, default=15)
    args = p.parse_args(argv)

    def body() -> int:
        url = args.url or (resolve_secret(args, args.url_secret) if args.url_secret else None)
        token = args.token or (resolve_secret(args, args.token_secret) if args.token_secret else None)
        if not url or not token:
            raise common.UsageError("need --url or --url-secret and --token or --token-secret")
        problem = check_hec_url(url, not args.insecure)
        if problem:
            raise common.UsageError(f"--url {problem}")
        http = session or requests.Session()
        verify = not args.insecure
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
            sent = http.post(
                f"{base}/services/collector/event",
                data=json.dumps(event),
                headers={"Authorization": f"Splunk {token}", "Content-Type": "application/json"},
                timeout=args.timeout,
                verify=verify,
            )
            steps.append({"step": "event", "status": sent.status_code, "body": sent.text[:200]})
            ok = ok and sent.status_code == 200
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
