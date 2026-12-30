# ------------------------------------------------------------------------------
# OraDBA - Oracle Database Infrastructure and Security, 5630 Muri, Switzerland
# ------------------------------------------------------------------------------
# Name.......: alerts.tftest.hcl
# Purpose....: Naming, event rules, function configuration and IAM of the
#              alerts module against a mocked provider (no cloud access)
# License....: Apache License Version 2.0
# ------------------------------------------------------------------------------

mock_provider "oci" {
  override_data {
    target = data.oci_core_subnet.alerts
    values = { compartment_id = "ocid1.compartment.oc1..network" }
  }
}

variables {
  tenancy_ocid            = "ocid1.tenancy.oc1..example"
  region_code             = "zrh"
  environment_code        = "lab"
  alerts_compartment_ocid = "ocid1.compartment.oc1..alerts"
  events_compartment_ocid = "ocid1.compartment.oc1..datasafe"
  subnet_ocid             = "ocid1.subnet.oc1..example"
  function_image          = "zrh.ocir.io/examplens/dsiem-alert-forwarder@sha256:0000"
  hec_url_secret_ocid     = "ocid1.vaultsecret.oc1..example-url"
  hec_token_secret_ocid   = "ocid1.vaultsecret.oc1..example-hec"
  env_map                 = { "ocid1.compartment.oc1..prod" = "prod" }
}

run "display_names_follow_the_convention" {
  command = apply

  assert {
    condition = alltrue([
      for n in output.display_names :
      can(regex("^[a-z]+-[a-z]{3}-(prod|test|dev|lab)-dsiem-[a-z0-9-]+-[0-9]{2}$", n)) && length(n) <= 63
    ])
    error_message = "A display name breaks the naming convention: ${join(", ", output.display_names)}"
  }

  assert {
    condition     = length(output.display_names) == 10
    error_message = "Expected stream, two rules, application, function, log group, log, connector, dynamic group and policy."
  }
}

run "both_rules_write_into_the_stream_in_the_datasafe_subtree" {
  command = apply

  assert {
    condition     = alltrue([for r in oci_events_rule.datasafe : r.compartment_id == "ocid1.compartment.oc1..datasafe"])
    error_message = "Events rules must sit in the Data Safe subtree root, or they match nothing (F9)."
  }

  assert {
    condition     = contains(jsondecode(oci_events_rule.datasafe["alerts"].condition).eventType, "com.oraclecloud.datasafe.generateauditalert")
    error_message = "The alerts rule must select generated audit alerts."
  }

  assert {
    condition     = contains(jsondecode(oci_events_rule.datasafe["control"].condition).eventType, "com.oraclecloud.datasafe.auditcollectionwarning")
    error_message = "The control rule must carry the free limit warning."
  }
}

run "no_control_rule_with_an_empty_list" {
  command = plan

  variables {
    control_event_types = []
  }

  assert {
    condition     = join(",", keys(oci_events_rule.datasafe)) == "alerts"
    error_message = "An empty control_event_types must remove the control rule."
  }
}

run "function_gets_dsiem_configuration_only" {
  command = plan

  assert {
    condition     = alltrue([for k in keys(output.function_config) : startswith(k, "DSIEM_")])
    error_message = "Every function setting must carry the DSIEM_ prefix."
  }

  assert {
    condition     = jsondecode(output.function_config["DSIEM_ENV_MAP"])["ocid1.compartment.oc1..prod"] == "prod"
    error_message = "env_map must reach the function as JSON."
  }

  assert {
    condition     = output.function_config["DSIEM_HEC_TLS_VERIFY"] == "true"
    error_message = "TLS verification must be on by default."
  }

  assert {
    condition     = output.function_config["DSIEM_LOG_ONLY"] == "false"
    error_message = "Log-only mode must be off unless switched on explicitly."
  }
}

run "secrets_are_scoped_to_the_two_hec_secrets" {
  command = plan

  assert {
    condition = length([
      for s in output.policy_statements : s if strcontains(s, "secret-bundles") && !strcontains(s, "target.secret.id")
    ]) == 0
    error_message = "Secret access must be restricted to the HEC URL and token secrets."
  }

  assert {
    condition     = length([for s in output.policy_statements : s if strcontains(s, "manage")]) == 0
    error_message = "The alert path needs no manage permission."
  }
}

run "image_must_be_pinned_by_digest" {
  command = plan

  variables {
    function_image = "zrh.ocir.io/examplens/dsiem-alert-forwarder:latest"
  }

  expect_failures = [var.function_image]
}

run "iam_can_be_left_to_the_caller" {
  command = plan

  variables {
    create_iam = false
  }

  assert {
    condition     = length(oci_identity_policy.alerts) == 0 && length(output.policy_statements) == 8
    error_message = "create_iam = false must create no IAM but still output the statements."
  }
}
