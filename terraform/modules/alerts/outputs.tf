# ------------------------------------------------------------------------------
# OraDBA - Oracle Database Infrastructure and Security, 5630 Muri, Switzerland
# ------------------------------------------------------------------------------
# Name.......: outputs.tf
# Purpose....: Outputs of the alerts module
# License....: Apache License Version 2.0
# ------------------------------------------------------------------------------

output "stream_ocid" {
  description = "OCID of the stream that collects the Data Safe events."
  value       = oci_streaming_stream.alerts.id
}

output "function_ocid" {
  description = "OCID of the alert forwarder function."
  value       = oci_functions_function.alert_forwarder.id
}

output "connector_ocid" {
  description = "OCID of the Service Connector."
  value       = oci_sch_service_connector.alerts.id
}

output "event_rule_ocids" {
  description = "OCIDs of the Events rules by name (alerts, control)."
  value       = { for k, r in oci_events_rule.datasafe : k => r.id }
}

output "policy_statements" {
  description = "Policy statements of the alert path (also when create_iam = false, to apply elsewhere)."
  value       = local.policy_statements
}

output "function_config" {
  description = "Environment of the function application."
  value       = local.function_config
}

output "display_names" {
  description = "Display names produced by this module (checked by the module tests)."
  value = concat(
    [oci_streaming_stream.alerts.name],
    [for r in oci_events_rule.datasafe : r.display_name],
    [oci_functions_application.alerts.display_name, oci_functions_function.alert_forwarder.display_name],
    [oci_logging_log_group.alerts.display_name, oci_logging_log.invoke.display_name],
    [oci_sch_service_connector.alerts.display_name],
    [for n in oci_core_network_security_group.alerts : n.display_name],
    [for g in oci_identity_dynamic_group.alerts : g.name],
    [for p in oci_identity_policy.alerts : p.name],
  )
}
