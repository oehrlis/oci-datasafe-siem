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
  function_image          = "zrh.ocir.io/examplens/dsiem-alert-forwarder@sha256:0000000000000000000000000000000000000000000000000000000000000000"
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

run "short_digest_is_rejected" {
  command = plan

  variables {
    function_image = "zrh.ocir.io/examplens/dsiem-alert-forwarder@sha256:0000"
  }

  expect_failures = [var.function_image]
}

# INV-4: any-user only for the Service Connector, by principal type and compartment.
run "any_user_is_restricted_to_the_service_connector" {
  command = apply

  assert {
    condition = alltrue([
      for s in output.policy_statements : !startswith(s, "allow any-user") || (
        strcontains(s, " where all {") && strcontains(s, "request.principal.type = 'serviceconnector'")
        && strcontains(s, "request.principal.compartment.id = 'ocid1.compartment.oc1..alerts'")
      )
    ])
    error_message = "Every any-user statement must carry the Service Connector principal type and compartment."
  }

  assert {
    condition     = length([for s in output.policy_statements : s if strcontains(s, "request.principal.id")]) == 0
    error_message = "Without connector_ocid the statements must not name a connector."
  }

  assert {
    condition     = oci_identity_dynamic_group.alerts[0].matching_rule == "ALL {resource.type = 'fnfunc', resource.id = '${oci_functions_function.alert_forwarder.id}'}"
    error_message = "The dynamic group must match the alert forwarder function only."
  }
}

run "connector_ocid_narrows_the_any_user_statements" {
  command = plan

  variables {
    connector_ocid = "ocid1.serviceconnector.oc1..example"
  }

  assert {
    condition = length([
      for s in output.policy_statements : s
      if startswith(s, "allow any-user") && strcontains(s, "request.principal.id = 'ocid1.serviceconnector.oc1..example'")
    ]) == 3
    error_message = "All three any-user statements must be narrowed to the connector."
  }
}

run "connector_ocid_must_be_a_connector" {
  command = plan

  variables {
    connector_ocid = "ocid1.fnfunc.oc1..example"
  }

  expect_failures = [var.connector_ocid]
}

# F-38: optional egress NSG of the function application.
run "no_nsg_without_hec_egress_cidr" {
  command = plan

  assert {
    condition     = length(oci_core_network_security_group.alerts) == 0 && length(oci_functions_application.alerts.network_security_group_ids) == 0
    error_message = "Without hec_egress_cidr the module creates no NSG."
  }
}

run "hec_egress_cidr_gives_the_application_an_egress_nsg" {
  command = apply

  variables {
    hec_egress_cidr    = "192.0.2.10/32"
    hec_port           = 443
    service_cidr_label = "all-zrh-services-in-oracle-services-network"
  }

  assert {
    condition     = oci_functions_application.alerts.network_security_group_ids == toset([oci_core_network_security_group.alerts[0].id])
    error_message = "The function application must use the module's NSG."
  }

  assert {
    condition = (
      oci_core_network_security_group_security_rule.alerts_egress_hec[0].direction == "EGRESS"
      && oci_core_network_security_group_security_rule.alerts_egress_hec[0].destination == "192.0.2.10/32"
      && oci_core_network_security_group_security_rule.alerts_egress_hec[0].tcp_options[0].destination_port_range[0].min == 443
      && oci_core_network_security_group_security_rule.alerts_egress_osn[0].destination_type == "SERVICE_CIDR_BLOCK"
    )
    error_message = "The NSG must allow egress to the HEC CIDR and port and to the Oracle Services Network only."
  }

  assert {
    condition     = contains(output.policy_statements, "allow service faas to use virtual-network-family in compartment id ocid1.compartment.oc1..alerts")
    error_message = "The Functions service needs the network family in the NSG compartment."
  }

  assert {
    condition     = length(output.display_names) == 11
    error_message = "The NSG name must be part of the naming check."
  }
}

run "hec_egress_to_the_internet_is_rejected" {
  command = plan

  variables {
    hec_egress_cidr = "0.0.0.0/0"
  }

  expect_failures = [var.hec_egress_cidr]
}

run "hec_port_out_of_range_is_rejected" {
  command = plan

  variables {
    hec_port = 0
  }

  expect_failures = [var.hec_port]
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
