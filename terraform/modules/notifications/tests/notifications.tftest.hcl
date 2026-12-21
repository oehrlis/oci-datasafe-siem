# ------------------------------------------------------------------------------
# OraDBA - Oracle Database Infrastructure and Security, 5630 Muri, Switzerland
# ------------------------------------------------------------------------------
# Name.......: notifications.tftest.hcl
# Purpose....: Topics, rules and subscriptions of the notifications module
#              against a mocked provider (no cloud access)
# License....: Apache License Version 2.0
# ------------------------------------------------------------------------------

mock_provider "oci" {}

variables {
  region_code             = "zrh"
  environment_code        = "lab"
  topics_compartment_ocid = "ocid1.compartment.oc1..topics"
  events_compartment_ocid = "ocid1.compartment.oc1..datasafe"
}

run "three_severities_without_subscriptions_by_default" {
  command = apply

  assert {
    condition = alltrue([
      for n in output.display_names :
      can(regex("^[a-z]+-[a-z]{3}-(prod|test|dev|lab)-dsiem-[a-z0-9-]+-[0-9]{2}$", n)) && length(n) <= 63
    ])
    error_message = "A display name breaks the naming convention: ${join(", ", output.display_names)}"
  }

  assert {
    condition     = join(",", sort(keys(output.topic_ocids))) == "critical,info,warning"
    error_message = "Expected one topic per default severity."
  }

  assert {
    condition     = length(oci_ons_subscription.this) == 0
    error_message = "No subscription may be created unless requested."
  }

  assert {
    condition     = alltrue([for r in oci_events_rule.severity : r.compartment_id == "ocid1.compartment.oc1..datasafe"])
    error_message = "Rules must sit in the Data Safe subtree root (F9)."
  }
}

run "empty_severity_gets_no_topic_and_subscriptions_on_request" {
  command = plan

  variables {
    severities    = { critical = ["com.oraclecloud.datasafe.stopaudittrail.end"], info = [] }
    subscriptions = { critical = [{ protocol = "EMAIL", endpoint = "ops@example.com" }] }
  }

  assert {
    condition     = join(",", keys(oci_ons_notification_topic.severity)) == "critical"
    error_message = "A severity with an empty list must get no topic."
  }

  assert {
    condition     = length(oci_ons_subscription.this) == 1
    error_message = "The requested subscription is missing."
  }
}
