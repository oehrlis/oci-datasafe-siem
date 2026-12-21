"""Shared plumbing for the helper tools: options, exit codes, cloud access, output."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

EXIT_OK = 0
EXIT_FINDING = 1
EXIT_USAGE = 2
EXIT_RUNTIME = 3


class ToolError(Exception):
    """Runtime failure of a tool (exit 3)."""


class UsageError(Exception):
    """Wrong or inconsistent options (exit 2)."""


class ToolStore(Protocol):
    def get(self, name: str) -> tuple[bytes, str] | None: ...

    def put(self, name: str, data: bytes, if_match: str | None = None, if_none_match: str | None = None) -> str: ...

    def list(self, prefix: str) -> list[str]: ...

    def delete(self, name: str) -> None: ...


def parser(prog: str, description: str) -> argparse.ArgumentParser:
    """Argument parser with the options every tool shares."""
    p = argparse.ArgumentParser(prog=prog, description=description)
    p.add_argument("--profile", default="DEFAULT", help="OCI config profile (auth=config)")
    p.add_argument("--region", default=None, help="OCI region, overrides the profile")
    p.add_argument("--auth", choices=("config", "instance", "resource"), default="config", help="OCI authentication")
    p.add_argument("--config-file", default=None, help="OCI config file (default ~/.oci/config)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    return p


def run(body: Callable[[], int]) -> int:
    """Map tool exceptions to the documented exit codes."""
    try:
        return body()
    except UsageError as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        return EXIT_USAGE
    except ToolError as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        return EXIT_RUNTIME
    except KeyboardInterrupt:
        return EXIT_RUNTIME


def oci_config(args: argparse.Namespace) -> tuple[dict[str, Any], Any]:
    from dsiem_forwarder.ocicloud import resolve_auth

    try:
        config, signer, _ = resolve_auth(args.auth, args.config_file, args.profile, args.region)
    except Exception as exc:
        raise ToolError(f"OCI authentication ({args.auth}) failed: {exc}") from exc
    return config, signer


def object_store(args: argparse.Namespace, bucket: str, namespace: str | None) -> ToolStore:
    from dsiem_forwarder.ocicloud import build_object_store

    config, signer = oci_config(args)
    return build_object_store(config, signer, bucket, namespace)


def audit_api(args: argparse.Namespace, timeout: int = 120) -> Any:
    import oci

    from dsiem_forwarder.ocicloud import OciAudit, bounded_retry

    config, signer = oci_config(args)
    kwargs: dict[str, Any] = {"timeout": (10, timeout), "retry_strategy": bounded_retry(timeout * 3)}
    if signer is not None:
        kwargs["signer"] = signer
    return OciAudit(oci.data_safe.DataSafeClient(config, **kwargs))


def parse_time_arg(value: str, base: datetime | None = None) -> datetime:
    """ISO-8601, or a relative offset like ``-6h``, ``+30m``, ``-2d`` (relative to ``base`` or now)."""
    from dsiem_forwarder.timefmt import parse_ts

    text = value.strip()
    if text[:1] in "+-" and text[-1:] in "smhd" and text[1:-1].isdigit():
        amount = int(text[1:-1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[text[-1]]
        origin = base or datetime.now(UTC)
        return origin + timedelta(seconds=amount if text[0] == "+" else -amount)
    try:
        return parse_ts(text)
    except ValueError as exc:
        raise UsageError(f"not an ISO-8601 time or relative offset: {value!r}") from exc


def print_table(rows: Sequence[dict[str, Any]], columns: Sequence[str]) -> None:
    """Pipe-separated rows without alignment padding (copy-paste friendly)."""
    print(" | ".join(columns))
    for row in rows:
        print(" | ".join(str(row.get(c, "")) for c in columns))


def info(message: str) -> None:
    """Notes about skipped or filtered input go to stderr, so ``--json`` output stays clean."""
    sys.stderr.write(f"INFO: {message}\n")


def print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, default=str))
