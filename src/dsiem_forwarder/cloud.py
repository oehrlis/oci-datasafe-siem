"""Interfaces between the forwarder and OCI.

The forwarder only talks to these small protocols. ``ocicloud`` implements them
with the OCI Python SDK; the tests implement them with in-memory fakes.
Records, targets and trails are plain dictionaries with the field names of the
REST API (camelCase), null fields omitted.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


class ApiError(Exception):
    """A cloud call failed after the SDK's own bounded retries. Not fatal for the process."""


class WindowTooWide(ApiError):
    """Data Safe rejected an audit query with HTTP 400 asking for a smaller time window."""


class PreconditionFailed(Exception):
    """A conditional object write was rejected with HTTP 412."""


class AuditApi(Protocol):
    def list_audit_page(
        self, compartment_id: str, scim_query: str, limit: int, page: str | None
    ) -> tuple[list[dict[str, Any]], str | None]:
        """One page of audit events, ascending by ``timeCollected``; returns records and the next-page token."""
        ...

    def list_targets(self, compartment_id: str, limit: int) -> list[dict[str, Any]]:
        """All target databases in the subtree. Any failing page fails the whole listing."""
        ...

    def list_trails(self, compartment_id: str, limit: int) -> list[dict[str, Any]]:
        """All accessible audit trails in the subtree. Any failing page fails the whole listing."""
        ...


class ObjectStore(Protocol):
    def get(self, name: str) -> tuple[bytes, str] | None:
        """Object content and ETag, or None when the object does not exist."""
        ...

    def put(self, name: str, data: bytes, if_match: str | None = None, if_none_match: str | None = None) -> str:
        """Write an object and return the new ETag. Raises ``PreconditionFailed`` on 412."""
        ...

    def list(self, prefix: str) -> list[str]:
        """Names of all objects below ``prefix`` (the operator tools use it; the forwarder does not)."""
        ...

    def delete(self, name: str) -> None:
        """Delete an object (the operator tools use it; the forwarder does not)."""
        ...


class MetricsApi(Protocol):
    def post(self, namespace: str, compartment_id: str, items: list[dict[str, Any]]) -> None:
        """Publish datapoints: dicts with ``name``, ``value``, ``dimensions``, ``timestamp``."""
        ...


class LogsApi(Protocol):
    def put(self, log_id: str, source: str, lines: list[str]) -> None: ...


class SecretsApi(Protocol):
    def read(self, secret_id: str) -> str:
        """Current secret value decoded to UTF-8 and stripped."""
        ...


@dataclass
class CloudServices:
    audit: AuditApi
    store: ObjectStore
    secrets: SecretsApi | None = None
    metrics: MetricsApi | None = None
    logs: LogsApi | None = None
    auth_method: str = "none"
