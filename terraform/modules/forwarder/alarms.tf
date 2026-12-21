# ------------------------------------------------------------------------------
# OraDBA - Oracle Database Infrastructure and Security, 5630 Muri, Switzerland
# ------------------------------------------------------------------------------
# Name.......: alarms.tf
# Purpose....: Notification topic and alarms on the forwarder's custom metrics
# Notes......: No alarm on source_idle_sec: it rises every quiet night.
# License....: Apache License Version 2.0
# ------------------------------------------------------------------------------

locals {
  topic_ocid = var.notification_topic_ocid != "" ? var.notification_topic_ocid : oci_ons_notification_topic.alarm[0].id

  alarm_checks = {
    alive    = { query = "heartbeat[15m]{%s}.absent()", body = "No heartbeat for 15 minutes: the forwarder is down or cannot publish metrics." }
    lag      = { query = "lag_behind_horizon_sec[5m]{%s}.max() > ${var.alarm_lag_threshold_sec}", body = "The forwarder falls behind the horizon: it cannot keep up with the audit volume." }
    errors   = { query = "task_errors[5m]{%s}.max() > 0", body = "The forwarder reports task errors (see the task dimension and the forwarder log)." }
    late     = { query = "late_events_found[1h]{%s}.max() > 0", body = "Late records found in a closed window: consider a longer settle delay and rewind with state-set." }
    rejected = { query = "events_rejected[1h]{%s}.sum() > 0", body = "The HEC rejected records; they are parked in the state bucket below rejected/." }
    trails   = { query = "trails_free_limit[1d]{%s}.max() > 0 || trails_not_started[1d]{%s}.max() > 0", body = "Audit trails are stopped at the free limit or were never started." }
  }

  alarms = merge([
    for k, _ in local.enabled : {
      for check, spec in local.alarm_checks : "${k}-${check}" => {
        key   = k
        check = check
        body  = spec.body
        query = replace(spec.query, "%s", "stack = \"${var.stack_name}\", forwarder = \"${k}\"")
      }
    }
  ]...)
}

resource "oci_ons_notification_topic" "alarm" {
  count          = var.notification_topic_ocid == "" ? 1 : 0
  compartment_id = var.forwarder_compartment_ocid
  name           = "nt-${local.name_prefix}-alarm-01"
  description    = "Alarms of the Data Safe audit forwarder"
  freeform_tags  = local.tags
}

resource "oci_ons_subscription" "alarm_email" {
  for_each       = var.notification_topic_ocid == "" ? toset(var.alarm_emails) : toset([])
  compartment_id = var.forwarder_compartment_ocid
  topic_id       = oci_ons_notification_topic.alarm[0].id
  protocol       = "EMAIL"
  endpoint       = each.value
}

resource "oci_monitoring_alarm" "forwarder" {
  for_each = local.alarms

  compartment_id               = var.forwarder_compartment_ocid
  metric_compartment_id        = var.forwarder_compartment_ocid
  display_name                 = "al-${local.name_prefix}-${each.value.key}-${each.value.check}-01"
  namespace                    = var.metrics_namespace
  query                        = each.value.query
  severity                     = lookup(var.alarm_severities, each.value.check, "WARNING")
  body                         = each.value.body
  destinations                 = [local.topic_ocid]
  is_enabled                   = true
  message_format               = "ONS_OPTIMIZED"
  repeat_notification_duration = "PT4H"
  pending_duration             = each.value.check == "alive" ? "PT5M" : "PT1M"
  freeform_tags                = local.tags
}
