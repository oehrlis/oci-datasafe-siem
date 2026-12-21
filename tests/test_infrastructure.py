"""Static checks of the Terraform module (docs/spec/infrastructure.md, criteria 1 and 3).

Criteria 2-4 are covered by terraform/modules/forwarder/tests/forwarder.tftest.hcl
(mocked provider), run by ``make test``.
"""

from __future__ import annotations

import re
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1] / "terraform" / "modules" / "forwarder"
RESOURCE = re.compile(r'^resource\s+"([a-z0-9_]+)"\s+"([a-z0-9_]+)"', re.MULTILINE)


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
