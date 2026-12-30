"""The OCI adapter layer with stub SDK clients: error mapping, ETags, paging and authentication. No network."""

from __future__ import annotations

import base64
from types import SimpleNamespace
from typing import Any
from unittest import mock

import oci
import pytest

from dsiem_forwarder import ocicloud
from dsiem_forwarder.cloud import ApiError, PreconditionFailed, WindowTooWide
from dsiem_forwarder.ocicloud import OciAudit, OciObjectStore, OciSecrets, resolve_auth


def service_error(status: int, message: str = "failure") -> oci.exceptions.ServiceError:
    return oci.exceptions.ServiceError(status, "Code", {}, message)


def response(data: Any = None, headers: dict[str, str] | None = None, next_page: str | None = None) -> Any:
    return SimpleNamespace(data=data, headers=headers or {}, next_page=next_page)


def store(client: Any) -> OciObjectStore:
    return OciObjectStore(client, "ns", "bkt")


# object storage ------------------------------------------------------------------------------------------
def test_get_returns_content_and_etag_and_none_for_404():
    client = mock.Mock()
    client.get_object.return_value = response(SimpleNamespace(content=b"{}"), {"etag": "e1"})
    assert store(client).get("o") == (b"{}", "e1")
    client.get_object.side_effect = service_error(404)
    assert store(client).get("o") is None
    client.get_object.side_effect = service_error(500)
    with pytest.raises(ApiError, match="get_object o: HTTP 500"):
        store(client).get("o")
    client.get_object.side_effect = oci.exceptions.RequestException("reset")
    with pytest.raises(ApiError):
        store(client).get("o")


def test_put_passes_conditions_and_maps_412():
    client = mock.Mock()
    client.put_object.return_value = response(headers={"etag": "e2"})
    assert store(client).put("o", b"x", if_match="e1") == "e2"
    assert client.put_object.call_args.kwargs["if_match"] == "e1"
    store(client).put("o", b"x", if_none_match="*")
    assert client.put_object.call_args.kwargs["if_none_match"] == "*"
    assert "if_match" not in client.put_object.call_args.kwargs
    client.put_object.side_effect = service_error(412, "etag mismatch")
    with pytest.raises(PreconditionFailed):
        store(client).put("o", b"x", if_match="e1")
    client.put_object.side_effect = service_error(503)
    with pytest.raises(ApiError) as info:
        store(client).put("o", b"x", if_match="e1")
    assert not isinstance(info.value, PreconditionFailed)


def test_conditional_put_without_etag_is_an_error():
    client = mock.Mock()
    client.put_object.return_value = response(headers={})
    with pytest.raises(ApiError, match="no ETag"):
        store(client).put("o", b"x", if_match="e1")
    with pytest.raises(ApiError, match="no ETag"):
        store(client).put("o", b"x", if_none_match="*")
    assert store(client).put("parked", b"x") == ""  # unconditional writes (parking) need no ETag


def test_list_follows_start_tokens_and_errors_map():
    client = mock.Mock()
    pages = {
        None: SimpleNamespace(objects=[SimpleNamespace(name="a"), SimpleNamespace(name="b")], next_start_with="c"),
        "c": SimpleNamespace(objects=[SimpleNamespace(name="c")], next_start_with=None),
    }
    client.list_objects.side_effect = lambda ns, bkt, prefix, start=None: response(pages[start])
    assert store(client).list("p/") == ["a", "b", "c"]
    assert [c.kwargs.get("start") for c in client.list_objects.call_args_list] == [None, "c"]
    client.list_objects.side_effect = service_error(500)
    with pytest.raises(ApiError):
        store(client).list("p/")
    client.delete_object.side_effect = service_error(404)
    with pytest.raises(ApiError, match="delete_object"):
        store(client).delete("o")


def test_namespace_lookup_errors_map(monkeypatch):
    client = mock.Mock()
    monkeypatch.setattr(ocicloud, "_client", lambda *args: client)
    client.get_namespace.return_value = response("ns1")
    assert ocicloud.build_object_store({}, None, "bkt", None).namespace == "ns1"
    assert ocicloud.build_object_store({}, None, "bkt", "given").namespace == "given"
    for failure in (service_error(401, "not authorized"), oci.exceptions.RequestException("reset")):
        client.get_namespace.side_effect = failure
        with pytest.raises(ApiError, match="get_namespace"):
            ocicloud.build_object_store({}, None, "bkt", None)


# Data Safe -----------------------------------------------------------------------------------------------
def test_listing_passes_page_tokens_through():
    client = mock.Mock()
    first = response(SimpleNamespace(items=[{"id": "t1"}]), next_page="token-2")
    second = response(SimpleNamespace(items=[{"id": "t2"}]), next_page=None)
    client.list_target_databases.side_effect = [first, second]
    assert OciAudit(client).list_targets("ocid1.compartment.oc1..example", 10) == [{"id": "t1"}, {"id": "t2"}]
    calls = client.list_target_databases.call_args_list
    assert "page" not in calls[0].kwargs and calls[1].kwargs["page"] == "token-2"
    assert all(c.kwargs["compartment_id_in_subtree"] and c.kwargs["limit"] == 10 for c in calls)


def test_audit_page_token_and_error_mapping():
    client = mock.Mock()
    client.list_audit_events.return_value = response(SimpleNamespace(items=[]), next_page="n")
    assert OciAudit(client).list_audit_page("c", "q", 100, "p1") == ([], "n")
    assert client.list_audit_events.call_args.kwargs["page"] == "p1"
    client.list_audit_events.side_effect = service_error(400, "query too long, use a smaller time window")
    with pytest.raises(WindowTooWide):
        OciAudit(client).list_audit_page("c", "q", 100, None)
    client.list_audit_trails.side_effect = oci.exceptions.ConnectTimeout("slow")
    with pytest.raises(ApiError, match="list_audit_trails"):
        OciAudit(client).list_trails("c", 10)


def test_secret_is_decoded_and_errors_map():
    client = mock.Mock()
    content = base64.b64encode(b" https://hec.example:8088 \n").decode()
    client.get_secret_bundle.return_value = response(
        SimpleNamespace(secret_bundle_content=SimpleNamespace(content=content))
    )
    assert OciSecrets(client).read("ocid1.vaultsecret.oc1..example") == "https://hec.example:8088"
    client.get_secret_bundle.side_effect = service_error(404)
    with pytest.raises(ApiError, match="get_secret_bundle"):
        OciSecrets(client).read("ocid1.vaultsecret.oc1..example")


# authentication ------------------------------------------------------------------------------------------
@pytest.fixture
def signers(monkeypatch):
    resource = SimpleNamespace(region="eu-zurich-1")
    instance = SimpleNamespace(region="eu-frankfurt-1")
    monkeypatch.setattr(oci.auth.signers, "get_resource_principals_signer", lambda: resource)
    monkeypatch.setattr(oci.auth.signers, "InstancePrincipalsSecurityTokenSigner", lambda: instance)
    files: list[tuple[str, str]] = []

    def from_file(path: str, profile: str) -> dict[str, Any]:
        files.append((path, profile))
        return {"region": "us-ashburn-1"}

    monkeypatch.setattr(oci.config, "from_file", from_file)
    return SimpleNamespace(resource=resource, instance=instance, files=files)


def test_resource_principal_wins_when_the_runtime_provides_it(monkeypatch, signers):
    monkeypatch.setenv("OCI_RESOURCE_PRINCIPAL_VERSION", "2.2")
    config, signer, method = resolve_auth(None, instance_principal=True)
    assert method == "resource_principal" and signer is signers.resource and config == {"region": "eu-zurich-1"}


def test_instance_principal_only_when_enabled(monkeypatch, signers):
    monkeypatch.delenv("OCI_RESOURCE_PRINCIPAL_VERSION", raising=False)
    config, signer, method = resolve_auth(None, instance_principal=True)
    assert method == "instance_principal" and signer is signers.instance and config["region"] == "eu-frankfurt-1"


def test_config_file_otherwise(monkeypatch, signers):
    monkeypatch.delenv("OCI_RESOURCE_PRINCIPAL_VERSION", raising=False)
    config, signer, method = resolve_auth(None, "/tmp/oci-config", "LAB", region="eu-zurich-1")
    assert method == "config_file:LAB" and signer is None and config["region"] == "eu-zurich-1"
    assert signers.files == [("/tmp/oci-config", "LAB")]
    _, _, method = resolve_auth(None)
    assert signers.files[-1] == (oci.config.DEFAULT_LOCATION, "DEFAULT") and method == "config_file:DEFAULT"


def test_unknown_auth_method_is_an_error():
    with pytest.raises(ValueError):
        resolve_auth("password")
