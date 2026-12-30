"""Static checks of the Terraform modules (docs/spec/infrastructure.md, criteria 1 and 3).

Criteria 2-4 are covered by terraform/modules/forwarder/tests/forwarder.tftest.hcl
(mocked provider), run by ``make test``. The review lens invariants INV-4 (IAM)
and INV-7 (nothing public) are checked here over every module, and the provider
lock files are compared.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

TERRAFORM = Path(__file__).resolve().parents[1] / "terraform"
MODULE = TERRAFORM / "modules" / "forwarder"
MODULES = sorted(p for p in (TERRAFORM / "modules").iterdir() if p.is_dir())
IAM_MODULES = [TERRAFORM / "modules" / "forwarder", TERRAFORM / "modules" / "alerts"]
RESOURCE = re.compile(r'^resource\s+"([a-z0-9_]+)"\s+"([a-z0-9_]+)"', re.MULTILINE)
STATEMENT = re.compile(r'"(allow [^"]+)"')
STRING_LOCAL = re.compile(r'^\s*([a-z_][a-z0-9_]*)\s*=\s*"([^"]*)"\s*$', re.MULTILINE)
SCOPE = re.compile(r" in compartment id \$\{[^}]+\}( |$)")
TENANCY_ALLOWED = re.compile(r"^allow dynamic-group \S+ to read objectstorage-namespaces in tenancy$")


def resources() -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for path in sorted(MODULE.glob("*.tf")):
        found.extend(RESOURCE.findall(path.read_text()))
    return found


def test_ac1_no_network_resource_except_the_nsg():
    network = {t for t, _ in resources() if t.startswith("oci_core_")}
    assert network == {"oci_core_network_security_group", "oci_core_network_security_group_security_rule"}


def test_ac1_module_has_no_provider_block():
    for path in MODULE.glob("*.tf"):
        assert not re.search(r'^provider\s+"', path.read_text(), re.MULTILINE), path.name


def test_ac3_secret_inputs_are_sensitive_and_not_in_outputs():
    variables = (MODULE / "vars.tf").read_text()
    for name in ("hec_url", "hec_token"):
        block = variables.split(f'variable "{name}"', 1)[1].split("\n}", 1)[0]
        assert "sensitive   = true" in block
    outputs = (MODULE / "outputs.tf").read_text()
    assert "var.hec_token" not in outputs and "var.hec_url" not in outputs


def test_policy_is_least_privilege():
    iam = (MODULE / "iam.tf").read_text()
    statements = re.findall(r'"(allow dynamic-group [^"]+)"', iam)
    assert statements
    assert not any("data-safe-family" in s for s in statements)
    manage = [s for s in statements if " to manage " in s]
    assert manage and all("objects" in s and "target.bucket.name" in s for s in manage)
    secrets = [s for s in statements if "secret-bundles" in s]
    assert len(secrets) == 2 and all("target.secret.id" in s for s in secrets)


# -- INV-4: every policy statement of the forwarder and alerts modules (F-26) --
def resolve_locals(statement: str, values: dict[str, str]) -> str:
    """Replace ``${local.x}`` by the value of a single-line string local; other references stay."""
    for _ in range(5):
        statement = re.sub(r"\$\{local\.([a-z0-9_]+)\}", lambda m: values.get(m.group(1), m.group(0)), statement)
    return statement


def policy_statements(module: Path) -> list[str]:
    """Every ``"allow ..."`` literal of the module, with string locals such as ``sch`` resolved."""
    found: list[str] = []
    for path in sorted(module.glob("*.tf")):
        text = path.read_text()
        values = dict(STRING_LOCAL.findall(text))
        found.extend(resolve_locals(raw, values) for raw in STATEMENT.findall(text))
    return found


STATEMENTS = [(m.name, s) for m in IAM_MODULES for s in policy_statements(m)]


def test_statement_collection_finds_both_modules() -> None:
    per_module = {name: sum(1 for n, _ in STATEMENTS if n == name) for name in ("forwarder", "alerts")}
    # forwarder: 12 in the policy plus the CI push group; alerts: 8 plus the optional faas/NSG statement.
    assert per_module == {"forwarder": 13, "alerts": 9}, per_module


@pytest.mark.parametrize(("module", "statement"), STATEMENTS)
def test_statement_is_scoped_to_a_compartment(module: str, statement: str) -> None:
    if " in tenancy" in statement:
        assert TENANCY_ALLOWED.match(statement), f"{module}: tenancy scope only for objectstorage-namespaces"
    else:
        assert SCOPE.search(statement), f"{module}: no 'in compartment id ${{...}}' scope: {statement}"


@pytest.mark.parametrize(("module", "statement"), STATEMENTS)
def test_statement_grants_no_all_resources(module: str, statement: str) -> None:
    assert "all-resources" not in statement, f"{module}: {statement}"


@pytest.mark.parametrize(("module", "statement"), STATEMENTS)
def test_any_user_only_with_principal_type_and_compartment(module: str, statement: str) -> None:
    if not statement.startswith("allow any-user "):
        return
    where = statement.split(" where ", 1)[1] if " where " in statement else ""
    assert "request.principal.type = 'serviceconnector'" in where, f"{module}: {statement}"
    assert "request.principal.compartment.id = '${var." in where, f"{module}: {statement}"


@pytest.mark.parametrize(("module", "statement"), STATEMENTS)
def test_secret_access_is_limited_by_secret_id(module: str, statement: str) -> None:
    if "secret" in statement:
        assert "read secret-bundles" in statement and "where target.secret.id = '${" in statement, statement


def test_any_user_statements_exist_and_are_checked() -> None:
    any_user = [s for m, s in STATEMENTS if s.startswith("allow any-user ")]
    assert len(any_user) == 3 and all(m == "alerts" for m, s in STATEMENTS if s in any_user)


# -- INV-7: no public IP, bucket or repository in any module (F-27) ------------
def module_text() -> str:
    return "\n".join(p.read_text() for m in MODULES for p in sorted(m.glob("*.tf")))


def test_no_public_ip_bucket_or_repository() -> None:
    text = module_text()
    instances = len(re.findall(r'^resource\s+"oci_container_instances_container_instance"', text, re.MULTILINE))
    buckets = len(re.findall(r'^resource\s+"oci_objectstorage_bucket"', text, re.MULTILINE))
    repos = len(re.findall(r'^resource\s+"oci_artifacts_container_repository"', text, re.MULTILINE))
    assert instances and buckets and repos
    assert re.findall(r"is_public_ip_assigned\s*=\s*(\S+)", text) == ["false"] * instances
    assert re.findall(r"access_type\s*=\s*(\S+)", text) == ['"NoPublicAccess"'] * buckets
    assert re.findall(r"is_public\s*=\s*(\S+)", text) == ["false"] * repos
    assert not re.search(r"assign_public_ip\s*=\s*true", text)


# -- provider lock files (F-51) ------------------------------------------------
LOCK_PROVIDER = re.compile(
    r'provider "registry\.terraform\.io/oracle/oci" \{\s*version\s*=\s*"([^"]+)"\s*constraints\s*=\s*"([^"]+)"'
)


def test_all_lock_files_pin_the_same_oci_provider() -> None:
    locks = sorted(p for p in TERRAFORM.rglob(".terraform.lock.hcl") if ".terraform" not in p.parent.parts)
    assert len(locks) == 5, [str(p) for p in locks]
    pins = {str(p.relative_to(TERRAFORM)): LOCK_PROVIDER.findall(p.read_text()) for p in locks}
    assert all(len(v) == 1 for v in pins.values()), pins
    assert len({v[0] for v in pins.values()}) == 1, pins
