# ------------------------------------------------------------------------------
# OraDBA - Oracle Database Infrastructure and Security, 5630 Muri, Switzerland
# ------------------------------------------------------------------------------
# Name.......: main.tf
# Purpose....: One ONS topic and one Events rule per severity. Subscriptions
#              only on request: the info set alone carries a steady stream of
#              events, and a mailbox nobody reads is not monitoring.
# License....: Apache License Version 2.0
# ------------------------------------------------------------------------------

locals {
  name_prefix = "${var.region_code}-${var.environment_code}-dsiem"
  severities  = { for k, v in var.severities : k => v if length(v) > 0 }

  tags = merge(var.freeform_tags, {
    "dsiem-stack" = var.stack_name
    "dsiem-env"   = var.environment_code
    "managed-by"  = "terraform"
  })

  subscriptions = merge([
    for sev, subs in var.subscriptions : {
      for i, s in subs : "${sev}-${i}" => merge(s, { severity = sev })
    }
  ]...)
}

resource "oci_ons_notification_topic" "severity" {
  for_each = local.severities

  compartment_id = var.topics_compartment_ocid
  name           = "ons-${local.name_prefix}-${each.key}-01"
  description    = "Data Safe ${each.key} events (${var.stack_name})"
  freeform_tags  = local.tags
}

resource "oci_events_rule" "severity" {
  for_each = local.severities

  compartment_id = var.events_compartment_ocid
  display_name   = "rule-${local.name_prefix}-notify${each.key}-01"
  description    = "Data Safe ${each.key} events to ONS"
  is_enabled     = true
  condition      = jsonencode({ eventType = each.value })
  freeform_tags  = local.tags

  actions {
    action {
      action_type = "ONS"
      is_enabled  = true
      topic_id    = oci_ons_notification_topic.severity[each.key].id
    }
  }

  lifecycle {
    ignore_changes = [defined_tags]
  }
}

resource "oci_ons_subscription" "this" {
  for_each = local.subscriptions

  compartment_id = var.topics_compartment_ocid
  topic_id       = oci_ons_notification_topic.severity[each.value.severity].id
  protocol       = each.value.protocol
  endpoint       = each.value.endpoint
  freeform_tags  = local.tags

  lifecycle {
    precondition {
      condition     = contains(keys(local.severities), each.value.severity)
      error_message = "A subscription names a severity without topic: ${each.value.severity}."
    }
  }
}
