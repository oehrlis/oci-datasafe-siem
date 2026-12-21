# ------------------------------------------------------------------------------
# OraDBA - Oracle Database Infrastructure and Security, 5630 Muri, Switzerland
# ------------------------------------------------------------------------------
# Name.......: iam.tf
# Purpose....: Dynamic group and least-privilege policy of the forwarder, and
#              the optional CI push group
# License....: Apache License Version 2.0
# ------------------------------------------------------------------------------

locals {
  dg_name = "dg-${local.name_prefix}-fwd-01"

  # Each statement names the forwarder behaviour that needs it.
  policy_statements = [
    # Reading audit records of the source subtree (the pass and the recount).
    "allow dynamic-group ${local.dg_name} to read data-safe-audit-events in compartment id ${var.source_compartment_ocid}",
    # Partition resolution and target names (target database listing).
    "allow dynamic-group ${local.dg_name} to read target-databases in compartment id ${var.source_compartment_ocid}",
    # Audit trail health check, plus target names in the notices.
    "allow dynamic-group ${local.dg_name} to read data-safe-audit-trails in compartment id ${local.trail_check_compartment}",
    "allow dynamic-group ${local.dg_name} to read target-databases in compartment id ${local.trail_check_compartment}",
    # State object (conditional writes) and parked rejected records.
    "allow dynamic-group ${local.dg_name} to manage objects in compartment id ${local.state_compartment} where target.bucket.name = '${local.bucket_name}'",
    "allow dynamic-group ${local.dg_name} to read buckets in compartment id ${local.state_compartment} where target.bucket.name = '${local.bucket_name}'",
    # Object Storage namespace lookup when DSIEM_STATE_NAMESPACE is not set.
    "allow dynamic-group ${local.dg_name} to read objectstorage-namespaces in tenancy",
    # HEC URL and token at start-up, nothing else in the vault.
    "allow dynamic-group ${local.dg_name} to read secret-bundles in compartment id ${local.secrets_compartment} where target.secret.id = '${local.hec_url_secret_ocid}'",
    "allow dynamic-group ${local.dg_name} to read secret-bundles in compartment id ${local.secrets_compartment} where target.secret.id = '${local.hec_token_secret_ocid}'",
    # Shipping the forwarder's own log lines to its custom log.
    "allow dynamic-group ${local.dg_name} to use log-content in compartment id ${var.forwarder_compartment_ocid}",
    # Heartbeat and health metrics, restricted to the forwarder namespace.
    "allow dynamic-group ${local.dg_name} to use metrics in compartment id ${var.forwarder_compartment_ocid} where target.metrics.namespace = '${var.metrics_namespace}'",
    # Pulling the forwarder image from a private OCIR repository.
    "allow dynamic-group ${local.dg_name} to read repos in compartment id ${local.ocir_compartment}",
  ]
}

resource "oci_identity_dynamic_group" "forwarder" {
  compartment_id = var.tenancy_ocid
  name           = local.dg_name
  description    = "Data Safe audit forwarder container instances (${var.stack_name})"
  matching_rule  = "ALL {resource.type = 'computecontainerinstance', resource.compartment.id = '${var.forwarder_compartment_ocid}'}"
  freeform_tags  = local.tags
}

resource "oci_identity_policy" "forwarder" {
  compartment_id = local.policy_compartment
  name           = "pol-${local.name_prefix}-fwd-01"
  description    = "Least privilege for the Data Safe audit forwarder (${var.stack_name})"
  statements     = local.policy_statements
  freeform_tags  = local.tags
  depends_on     = [oci_identity_dynamic_group.forwarder]

  lifecycle {
    precondition {
      condition     = var.create_secrets ? (var.vault_ocid != "" && var.key_ocid != "") : (var.hec_url_secret_ocid != "" && var.hec_token_secret_ocid != "")
      error_message = "Set vault_ocid and key_ocid (create_secrets = true) or hec_url_secret_ocid and hec_token_secret_ocid."
    }
  }
}

resource "oci_identity_group" "ci_push" {
  count          = var.create_ci_push_group ? 1 : 0
  compartment_id = var.tenancy_ocid
  name           = "grp-${local.name_prefix}-cipush-01"
  description    = "CI pipeline pushing forwarder images"
  freeform_tags  = local.tags
}

resource "oci_identity_policy" "ci_push" {
  count          = var.create_ci_push_group ? 1 : 0
  compartment_id = local.policy_compartment
  name           = "pol-${local.name_prefix}-cipush-01"
  description    = "CI image push to the forwarder repository compartment"
  statements     = ["allow group ${oci_identity_group.ci_push[0].name} to manage repos in compartment id ${local.ocir_compartment}"]
  freeform_tags  = local.tags
}

resource "oci_identity_user_group_membership" "ci_push" {
  count    = var.create_ci_push_group && var.ci_push_user_ocid != "" ? 1 : 0
  group_id = oci_identity_group.ci_push[0].id
  user_id  = var.ci_push_user_ocid
}
