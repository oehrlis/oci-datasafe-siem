# ------------------------------------------------------------------------------
# OraDBA - Oracle Database Infrastructure and Security, 5630 Muri, Switzerland
# ------------------------------------------------------------------------------
# Name.......: iam.tf
# Purpose....: Dynamic group and least-privilege policy of the alert path
# License....: Apache License Version 2.0
# ------------------------------------------------------------------------------

locals {
  dg_name = "dg-${local.name_prefix}-alertfwd-01"
  cmp     = var.alerts_compartment_ocid
  # Documented Service Connector pattern: principal type and compartment. With
  # connector_ocid (second apply) the statements are narrowed to this connector.
  # The connector depends on the policy, so its OCID cannot be referenced here.
  sch_id = var.connector_ocid != "" ? ", request.principal.id = '${var.connector_ocid}'" : ""
  sch    = "request.principal.type = 'serviceconnector', request.principal.compartment.id = '${var.alerts_compartment_ocid}'${local.sch_id}"

  # The Functions service attaches the application to the NSG; the NSG lives in
  # the alerts compartment, which may differ from the subnet's compartment.
  faas_nsg_statements = local.create_nsg && var.alerts_compartment_ocid != data.oci_core_subnet.alerts.compartment_id ? [
    "allow service faas to use virtual-network-family in compartment id ${local.cmp}",
  ] : []

  # Each statement names the step of the path that needs it.
  policy_statements = concat([
    # Events rules write matching events into the stream.
    "allow service cloudEvents to use stream-push in compartment id ${local.cmp}",
    # The connector reads the stream and invokes the function.
    "allow any-user to {STREAM_READ, STREAM_CONSUME} in compartment id ${local.cmp} where all {${local.sch}}",
    "allow any-user to use fn-function in compartment id ${local.cmp} where all {${local.sch}}",
    "allow any-user to use fn-invocation in compartment id ${local.cmp} where all {${local.sch}}",
    # The Functions service pulls the image and attaches to the subnet.
    "allow service faas to read repos in compartment id ${local.ocir_compartment}",
    "allow service faas to use virtual-network-family in compartment id ${data.oci_core_subnet.alerts.compartment_id}",
    # The function reads the HEC URL and token, nothing else in the vault.
    "allow dynamic-group ${local.dg_name} to read secret-bundles in compartment id ${local.secrets_compartment} where target.secret.id = '${var.hec_url_secret_ocid}'",
    "allow dynamic-group ${local.dg_name} to read secret-bundles in compartment id ${local.secrets_compartment} where target.secret.id = '${var.hec_token_secret_ocid}'",
  ], local.faas_nsg_statements)
}

# Matches exactly the alert forwarder function, not every function of the
# compartment. The function does not depend on IAM, so its OCID is known here.
resource "oci_identity_dynamic_group" "alerts" {
  count          = var.create_iam ? 1 : 0
  compartment_id = var.tenancy_ocid
  name           = local.dg_name
  description    = "Data Safe alert forwarder function (${var.stack_name})"
  matching_rule  = "ALL {resource.type = 'fnfunc', resource.id = '${oci_functions_function.alert_forwarder.id}'}"
  freeform_tags  = local.tags
}

resource "oci_identity_policy" "alerts" {
  count          = var.create_iam ? 1 : 0
  compartment_id = local.policy_compartment
  name           = "pol-${local.name_prefix}-alertfwd-01"
  description    = "Least privilege for the Data Safe alert path (${var.stack_name})"
  statements     = local.policy_statements
  freeform_tags  = local.tags
  depends_on     = [oci_identity_dynamic_group.alerts]
}
