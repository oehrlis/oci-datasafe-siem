"""In-memory stand-ins for the OCI services the forwarder uses."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

from dsiem_forwarder.cloud import ApiError, CloudServices, PreconditionFailed
from dsiem_forwarder.timefmt import StopSignal, format_ts, parse_ts

TIME_RE = re.compile(r'timeCollected ge "([^"]+)" and timeCollected lt "([^"]+)"')
TARGET_RE = re.compile(r'targetId eq "([^"]+)"')
COMPARTMENT = "ocid1.compartment.oc1..source"


def target_ocid(n: int) -> str:
    return f"ocid1.datasafetargetdatabase.oc1.eu-zurich-1.target{n:04d}"


def make_record(n: int, collected: datetime, target: int = 1, event_time: datetime | None = None) -> dict[str, Any]:
    return {
        "id": f"rec-{n:06d}",
        "targetId": target_ocid(target),
        "targetName": f"db{target:02d}",
        "timeCollected": format_ts(collected),
        "auditEventTime": format_ts(event_time or collected - timedelta(seconds=5)),
        "operation": "LOGON",
        "dbUserName": "APP",
    }


class FakeAudit:
    def __init__(self, records: list[dict[str, Any]] | None = None) -> None:
        self.records = sorted(records or [], key=lambda r: r["timeCollected"])
        self.calls: list[dict[str, Any]] = []
        self.targets: list[dict[str, Any]] = []
        self.trails: list[dict[str, Any]] = []
        self.fail_audit_calls: set[int] = set()
        self.too_wide_calls: set[int] = set()
        self.fail_targets = False
        self.fail_trails = False
        self.target_calls = 0
        self.trail_calls = 0
        self.on_call: Any = None

    def add(self, records: list[dict[str, Any]]) -> None:
        self.records = sorted([*self.records, *records], key=lambda r: r["timeCollected"])

    def list_audit_page(self, compartment_id: str, scim_query: str, limit: int, page: str | None):
        index = len(self.calls) + 1
        self.calls.append({"compartment": compartment_id, "query": scim_query, "limit": limit, "page": page})
        if self.on_call is not None:
            self.on_call(index)
        if index in self.too_wide_calls:
            from dsiem_forwarder.cloud import WindowTooWide

            raise WindowTooWide("HTTP 400 InvalidParameter: please use a smaller time window")
        if index in self.fail_audit_calls:
            raise ApiError("HTTP 500 InternalServerError")
        match = TIME_RE.search(scim_query)
        assert match, f"query without time bounds: {scim_query}"
        start, end = parse_ts(match.group(1)), parse_ts(match.group(2))
        targets = set(TARGET_RE.findall(scim_query))
        selected = [
            r
            for r in self.records
            if start <= parse_ts(r["timeCollected"]) < end and (not targets or r["targetId"] in targets)
        ]
        offset = int(page or 0)
        chunk = selected[offset : offset + limit]
        following = offset + limit
        return [dict(r) for r in chunk], (str(following) if following < len(selected) else None)

    def list_targets(self, compartment_id: str, limit: int):
        self.target_calls += 1
        if self.fail_targets:
            raise ApiError("HTTP 500 target listing failed")
        return [dict(t) for t in self.targets]

    def list_trails(self, compartment_id: str, limit: int):
        self.trail_calls += 1
        if self.fail_trails:
            raise ApiError("HTTP 500 trail listing failed")
        return [dict(t) for t in self.trails]


class FakeStore:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.version = 0
        self.puts: list[dict[str, Any]] = []
        self.force_conflict = False
        self.fail_puts = 0
        self.fail_prefix: str | None = None

    def get(self, name: str):
        return self.objects.get(name)

    def put(self, name: str, data: bytes, if_match: str | None = None, if_none_match: str | None = None) -> str:
        self.puts.append({"name": name, "if_match": if_match, "if_none_match": if_none_match})
        if self.fail_prefix and name.startswith(self.fail_prefix):
            raise ApiError("HTTP 503 object storage unavailable")
        if self.fail_puts:
            self.fail_puts -= 1
            raise ApiError("HTTP 503 object storage unavailable")
        current = self.objects.get(name)
        if self.force_conflict:
            raise PreconditionFailed("412 PreconditionFailed")
        # Same semantics as OciObjectStore.put: an empty condition is no condition.
        if if_none_match == "*" and current is not None:
            raise PreconditionFailed("412 object exists")
        if if_match and (current is None or current[1] != if_match):
            raise PreconditionFailed("412 etag mismatch")
        self.version += 1
        etag = f"etag-{self.version}"
        self.objects[name] = (data, etag)
        return etag

    def names(self, prefix: str) -> list[str]:
        return sorted(n for n in self.objects if n.startswith(prefix))

    def list(self, prefix: str) -> list[str]:
        return self.names(prefix)

    def delete(self, name: str) -> None:
        del self.objects[name]


class FakeMetrics:
    def __init__(self) -> None:
        self.posts: list[list[dict[str, Any]]] = []
        self.fail = False

    def post(self, namespace: str, compartment_id: str, items: list[dict[str, Any]]) -> None:
        if self.fail:
            raise ApiError("metrics down")
        self.posts.append(items)


class FakeSecrets:
    def __init__(self, values: dict[str, str]) -> None:
        self.values = values

    def read(self, secret_id: str) -> str:
        if secret_id not in self.values:
            raise ApiError(f"secret {secret_id} not found")
        return self.values[secret_id]


class FakeClock:
    """Time moves only when the forwarder sleeps or a test advances it."""

    def __init__(self, start: datetime | None = None) -> None:
        self.current = start or datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
        self.mono = 1000.0
        self.sleeps: list[float] = []
        self.on_sleep: Any = None

    def now(self) -> datetime:
        return self.current

    def monotonic(self) -> float:
        return self.mono

    def advance(self, seconds: float) -> None:
        self.current += timedelta(seconds=seconds)
        self.mono += seconds

    def sleep(self, seconds: float, stop: StopSignal) -> bool:
        self.sleeps.append(seconds)
        self.advance(max(0.0, seconds))
        if self.on_sleep is not None:
            self.on_sleep(self)
        return stop.is_set()


def make_cloud(audit: FakeAudit | None = None, store: FakeStore | None = None, metrics: FakeMetrics | None = None):
    return CloudServices(
        audit=audit or FakeAudit(),
        store=store or FakeStore(),
        secrets=FakeSecrets({}),
        metrics=metrics,
        auth_method="fake",
    )
