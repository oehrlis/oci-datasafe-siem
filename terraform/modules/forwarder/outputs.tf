# ------------------------------------------------------------------------------
# OraDBA - Oracle Database Infrastructure and Security, 5630 Muri, Switzerland
# ------------------------------------------------------------------------------
# Name.......: outputs.tf
# Purpose....: Outputs of the forwarder module. No secret value is exposed;
#              the environment carries secret OCIDs only.
# License....: Apache License Version 2.0
# ------------------------------------------------------------------------------

output "region" {
  description = "Region the stack was planned for (input to the helper tools: --region)."
  value       = var.region
}

output "container_instance_ids" {
  description = "Container instance OCID per forwarder key."
  value       = { for k, ci in oci_container_instances_container_instance.forwarder : k => ci.id }
}

output "state_bucket" {
  description = "State bucket name and namespace."
  value = {
    name      = oci_objectstorage_bucket.state.name
    namespace = data.oci_objectstorage_namespace.this.namespace
  }
}

output "log_ids" {
  description = "Custom log OCID per forwarder key."
  value       = { for k, l in oci_logging_log.forwarder : k => l.id }
}

output "dynamic_group_name" {
  description = "Dynamic group of the container instances."
  value       = oci_identity_dynamic_group.forwarder.name
}

output "alarm_ids" {
  description = "Alarm OCID per <key>-<check>."
  value       = { for k, a in oci_monitoring_alarm.forwarder : k => a.id }
}

output "forwarder_environment" {
  description = "Environment each instance received (secret OCIDs only, no secret values). Sensitive because extra_env is free-form: read it with terraform output -json."
  value       = local.environment
  sensitive   = true
}

output "display_names" {
  description = "Display names produced by this module (checked by the module tests)."
  value = concat(
    [for ci in oci_container_instances_container_instance.forwarder : ci.display_name],
    [oci_core_network_security_group.nsg_forwarder.display_name],
    [oci_identity_dynamic_group.forwarder.name, oci_identity_policy.forwarder.name],
    [oci_objectstorage_bucket.state.name, oci_logging_log_group.forwarder.display_name],
    [for l in oci_logging_log.forwarder : l.display_name],
    [for a in oci_monitoring_alarm.forwarder : a.display_name],
    [for t in oci_ons_notification_topic.alarm : t.name],
    [for s in oci_vault_secret.hec_url : s.secret_name],
    [for s in oci_vault_secret.hec_token : s.secret_name],
    [for g in oci_identity_group.ci_push : g.name],
  )
}
