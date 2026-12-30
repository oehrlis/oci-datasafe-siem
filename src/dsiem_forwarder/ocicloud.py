"""OCI SDK implementation of the interfaces in ``cloud``."""

from __future__ import annotations

import base64
import os
import re
from datetime import UTC, datetime
from typing import Any

import oci

from .cloud import ApiError, CloudServices, PreconditionFailed, WindowTooWide
from .settings import Settings
from .timefmt import format_ts

_SMALLER_WINDOW = re.compile(r"(smaller|narrow|reduce|shorter|too (large|wide|long|many))", re.IGNORECASE)


def to_rest_dict(model: Any) -> Any:
    """Convert an SDK model to a dict with REST field names, null fields omitted."""
    if isinstance(model, datetime):
        return format_ts(model if model.tzinfo else model.replace(tzinfo=UTC))
    if isinstance(model, list):
        return [to_rest_dict(item) for item in model]
    if isinstance(model, dict):
        return {key: to_rest_dict(value) for key, value in model.items() if value is not None}
    swagger = getattr(model, "swagger_types", None)
    if swagger is None:
        return model
    result: dict[str, Any] = {}
    for attr in swagger:
        value = getattr(model, attr)
        if value is not None:
            result[model.attribute_map[attr]] = to_rest_dict(value)
    return result


def resolve_auth(
    auth: str | None,
    config_file: str | None = None,
    profile: str = "DEFAULT",
    region: str | None = None,
    instance_principal: bool = False,
) -> tuple[dict[str, Any], Any, str]:
    """Return SDK config, signer and the name of the chosen method.

    Without an explicit choice: resource principal when the runtime provides it,
    then instance principal when enabled, then the local config file.
    """
    if auth is None:
        if os.environ.get("OCI_RESOURCE_PRINCIPAL_VERSION"):
            auth = "resource"
        elif instance_principal:
            auth = "instance"
        else:
            auth = "config"
    if auth == "resource":
        signer = oci.auth.signers.get_resource_principals_signer()
        config: dict[str, Any] = {"region": region or signer.region}
        return config, signer, "resource_principal"
    if auth == "instance":
        signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
        return {"region": region or signer.region}, signer, "instance_principal"
    if auth == "config":
        path = config_file or oci.config.DEFAULT_LOCATION
        config = oci.config.from_file(path, profile)
        if region:
            config["region"] = region
        return config, None, f"config_file:{profile}"
    raise ValueError(f"unknown auth method {auth!r}")


def bounded_retry(total_seconds: int) -> Any:
    """SDK retry strategy limited to three attempts and ``total_seconds`` overall (FR-2)."""
    return oci.retry.RetryStrategyBuilder(
        max_attempts_check=True,
        max_attempts=3,
        total_elapsed_time_check=True,
        total_elapsed_time_seconds=total_seconds,
    ).get_retry_strategy()


def _client(cls: Any, config: dict[str, Any], signer: Any, timeout: float, retry: Any) -> Any:
    kwargs: dict[str, Any] = {"timeout": (10, timeout), "retry_strategy": retry}
    if signer is not None:
        kwargs["signer"] = signer
    return cls(config, **kwargs)


def _api_error(exc: Exception, what: str) -> ApiError:
    if isinstance(exc, oci.exceptions.ServiceError):
        detail = f"{what}: HTTP {exc.status} {exc.code}: {exc.message}"
        if exc.status == 400 and exc.message and _SMALLER_WINDOW.search(exc.message):
            return WindowTooWide(detail)
        return ApiError(detail)
    return ApiError(f"{what}: {type(exc).__name__}: {exc}")


_CALL_ERRORS = (
    oci.exceptions.ServiceError,
    oci.exceptions.RequestException,
    oci.exceptions.ConnectTimeout,
    oci.exceptions.ClientError,
    OSError,
)


class OciAudit:
    def __init__(self, client: Any) -> None:
        self.client = client

    def list_audit_page(
        self, compartment_id: str, scim_query: str, limit: int, page: str | None
    ) -> tuple[list[dict[str, Any]], str | None]:
        kwargs: dict[str, Any] = {
            "compartment_id_in_subtree": True,
            "access_level": "ACCESSIBLE",
            "scim_query": scim_query,
            "sort_by": "timeCollected",
            "sort_order": "ASC",
            "limit": limit,
        }
        if page:
            kwargs["page"] = page
        try:
            response = self.client.list_audit_events(compartment_id, **kwargs)
        except _CALL_ERRORS as exc:
            raise _api_error(exc, "list_audit_events") from exc
        items = getattr(response.data, "items", None) or []
        return [to_rest_dict(item) for item in items], response.next_page

    def _list_all(self, method: str, compartment_id: str, limit: int, **extra: Any) -> list[dict[str, Any]]:
        call = getattr(self.client, method)
        result: list[dict[str, Any]] = []
        page: str | None = None
        while True:
            kwargs: dict[str, Any] = {"compartment_id_in_subtree": True, "limit": limit, **extra}
            if page:
                kwargs["page"] = page
            try:
                response = call(compartment_id, **kwargs)
            except _CALL_ERRORS as exc:
                raise _api_error(exc, method) from exc
            data = response.data
            items = getattr(data, "items", data) or []
            result.extend(to_rest_dict(item) for item in items)
            page = response.next_page
            if not page:
                return result

    def list_targets(self, compartment_id: str, limit: int) -> list[dict[str, Any]]:
        return self._list_all("list_target_databases", compartment_id, limit, access_level="ACCESSIBLE")

    def list_trails(self, compartment_id: str, limit: int) -> list[dict[str, Any]]:
        return self._list_all("list_audit_trails", compartment_id, limit, access_level="ACCESSIBLE")


class OciObjectStore:
    def __init__(self, client: Any, namespace: str, bucket: str) -> None:
        self.client = client
        self.namespace = namespace
        self.bucket = bucket

    def get(self, name: str) -> tuple[bytes, str] | None:
        try:
            response = self.client.get_object(self.namespace, self.bucket, name)
        except oci.exceptions.ServiceError as exc:
            if exc.status == 404:
                return None
            raise _api_error(exc, f"get_object {name}") from exc
        except _CALL_ERRORS as exc:
            raise _api_error(exc, f"get_object {name}") from exc
        return response.data.content, response.headers.get("etag", "")

    def put(self, name: str, data: bytes, if_match: str | None = None, if_none_match: str | None = None) -> str:
        kwargs: dict[str, Any] = {"content_type": "application/json"}
        if if_match:
            kwargs["if_match"] = if_match
        if if_none_match:
            kwargs["if_none_match"] = if_none_match
        try:
            response = self.client.put_object(self.namespace, self.bucket, name, data, **kwargs)
        except oci.exceptions.ServiceError as exc:
            if exc.status == 412:
                raise PreconditionFailed(f"{name}: {exc.message}") from exc
            raise _api_error(exc, f"put_object {name}") from exc
        except _CALL_ERRORS as exc:
            raise _api_error(exc, f"put_object {name}") from exc
        etag = response.headers.get("etag", "")
        if not etag and (if_match or if_none_match):
            raise ApiError(f"put_object {name}: no ETag in the response; the next conditional write is impossible")
        return etag

    def list(self, prefix: str) -> list[str]:
        names: list[str] = []
        start: str | None = None
        while True:
            kwargs: dict[str, Any] = {"prefix": prefix}
            if start:
                kwargs["start"] = start
            try:
                response = self.client.list_objects(self.namespace, self.bucket, **kwargs)
            except _CALL_ERRORS as exc:
                raise _api_error(exc, f"list_objects {prefix}") from exc
            names.extend(obj.name for obj in response.data.objects)
            start = response.data.next_start_with
            if not start:
                return names

    def delete(self, name: str) -> None:
        try:
            self.client.delete_object(self.namespace, self.bucket, name)
        except _CALL_ERRORS as exc:
            raise _api_error(exc, f"delete_object {name}") from exc


class OciMetrics:
    def __init__(self, client: Any) -> None:
        self.client = client

    def post(self, namespace: str, compartment_id: str, items: list[dict[str, Any]]) -> None:
        models = oci.monitoring.models
        data = [
            models.MetricDataDetails(
                namespace=namespace,
                compartment_id=compartment_id,
                name=item["name"],
                dimensions=item["dimensions"],
                datapoints=[models.Datapoint(timestamp=item["timestamp"], value=float(item["value"]))],
            )
            for item in items
        ]
        try:
            response = self.client.post_metric_data(models.PostMetricDataDetails(metric_data=data))
        except _CALL_ERRORS as exc:
            raise _api_error(exc, "post_metric_data") from exc
        failed = getattr(response.data, "failed_metrics_count", 0)
        if failed:
            raise ApiError(f"post_metric_data: {failed} metric(s) rejected")


class OciLogs:
    def __init__(self, client: Any) -> None:
        self.client = client

    def put(self, log_id: str, source: str, lines: list[str]) -> None:
        models = oci.loggingingestion.models
        now = datetime.now(UTC)
        entries = [models.LogEntry(data=line, id=os.urandom(8).hex(), time=now) for line in lines]
        details = models.PutLogsDetails(
            specversion="1.0",
            log_entry_batches=[
                models.LogEntryBatch(entries=entries, source=source, type="dsiem.forwarder", defaultlogentrytime=now)
            ],
        )
        self.client.put_logs(log_id, details)


class OciSecrets:
    def __init__(self, client: Any) -> None:
        self.client = client

    def read(self, secret_id: str) -> str:
        try:
            bundle = self.client.get_secret_bundle(secret_id).data
        except _CALL_ERRORS as exc:
            raise _api_error(exc, "get_secret_bundle") from exc
        content = bundle.secret_bundle_content.content
        return base64.b64decode(content).decode("utf-8").strip()


def build_object_store(config: dict[str, Any], signer: Any, bucket: str, namespace: str | None) -> OciObjectStore:
    client = _client(oci.object_storage.ObjectStorageClient, config, signer, 60, bounded_retry(180))
    if not namespace:
        try:
            namespace = client.get_namespace().data
        except _CALL_ERRORS as exc:
            raise _api_error(exc, "get_namespace") from exc
    return OciObjectStore(client, namespace, bucket)


def build_cloud(settings: Settings) -> CloudServices:
    """Create SDK clients with the chosen authentication."""
    config, signer, method = resolve_auth(
        None, settings.oci_config_file, settings.oci_profile, None, settings.instance_principal
    )
    api_retry = bounded_retry(settings.api_timeout_sec * 3)
    audit = OciAudit(_client(oci.data_safe.DataSafeClient, config, signer, settings.api_timeout_sec, api_retry))
    store = build_object_store(config, signer, settings.state_bucket, settings.state_namespace)
    secrets = OciSecrets(_client(oci.secrets.SecretsClient, config, signer, 30, bounded_retry(90)))
    metrics = None
    if settings.metrics_compartment:
        # PostMetricData is served by the telemetry-ingestion endpoint, not the query endpoint.
        kwargs: dict[str, Any] = {
            "timeout": (10, 15),
            "retry_strategy": oci.retry.NoneRetryStrategy(),
            "service_endpoint": f"https://telemetry-ingestion.{config['region']}.oraclecloud.com",
        }
        if signer is not None:
            kwargs["signer"] = signer
        metrics = OciMetrics(oci.monitoring.MonitoringClient(config, **kwargs))
    logs = None
    if settings.log_ocid:
        logs = OciLogs(_client(oci.loggingingestion.LoggingClient, config, signer, 15, oci.retry.NoneRetryStrategy()))
    return CloudServices(audit=audit, store=store, secrets=secrets, metrics=metrics, logs=logs, auth_method=method)
