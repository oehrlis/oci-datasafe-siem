# ------------------------------------------------------------------------------
# OraDBA - Oracle Database Infrastructure and Security, 5630 Muri, Switzerland
# ------------------------------------------------------------------------------
# Name.......: outputs.tf
# Purpose....: Outputs of the notifications module
# License....: Apache License Version 2.0
# ------------------------------------------------------------------------------

output "topic_ocids" {
  description = "ONS topic OCIDs by severity, for subscriptions managed elsewhere."
  value       = { for k, t in oci_ons_notification_topic.severity : k => t.id }
}

output "event_rule_ocids" {
  description = "Events rule OCIDs by severity."
  value       = { for k, r in oci_events_rule.severity : k => r.id }
}

output "display_names" {
  description = "Display names produced by this module (checked by the module tests)."
  value = concat(
    [for t in oci_ons_notification_topic.severity : t.name],
    [for r in oci_events_rule.severity : r.display_name],
  )
}
