# ------------------------------------------------------------------------------
# OraDBA - Oracle Database Infrastructure and Security, 5630 Muri, Switzerland
# ------------------------------------------------------------------------------
# Name.......: main.tf
# Purpose....: Example root module: provider plus the alerts module (events to
#              the SIEM) and the notifications module (events to people).
#              Copy terraform.tfvars.example to terraform.tfvars.
# License....: Apache License Version 2.0
# ------------------------------------------------------------------------------
terraform {
  required_version = ">= 1.7.0"
  required_providers {
    oci = {
      source  = "oracle/oci"
      version = "~> 10.0"
    }
  }

  # Remote state: see the commented backend block and its explanation in
  # terraform/examples/forwarder/main.tf; use a key of its own here, e.g.
  # key = "dsiem/alerts/terraform.tfstate".
}

provider "oci" {
  region              = var.region
  config_file_profile = var.oci_profile
}

module "alerts" {
  source = "../../modules/alerts"

  tenancy_ocid            = var.tenancy_ocid
  region_code             = var.region_code
  environment_code        = var.environment_code
  alerts_compartment_ocid = var.alerts_compartment_ocid
  events_compartment_ocid = var.datasafe_compartment_ocid
  subnet_ocid             = var.subnet_ocid
  function_image          = var.function_image
  hec_url_secret_ocid     = var.hec_url_secret_ocid
  hec_token_secret_ocid   = var.hec_token_secret_ocid
  env_map                 = var.env_map
  hec_egress_cidr         = var.hec_egress_cidr
  hec_port                = var.hec_port
  service_cidr_label      = var.service_cidr_label
  connector_ocid          = var.connector_ocid
}

module "notifications" {
  source = "../../modules/notifications"

  region_code             = var.region_code
  environment_code        = var.environment_code
  topics_compartment_ocid = var.alerts_compartment_ocid
  events_compartment_ocid = var.datasafe_compartment_ocid
}

# Module API (outputs.tf of each module). alerts: stream_ocid, function_ocid,
# connector_ocid, event_rule_ocids, policy_statements, function_config,
# display_names. notifications: topic_ocids, event_rule_ocids, display_names.
# event_rule_ocids and policy_statements are there for callers that manage
# rules or IAM elsewhere (create_iam = false); the example passes on what an
# operator needs, including connector_ocid for the second apply.
output "alerts" {
  description = "Module outputs (no secret values)."
  value = {
    stream_ocid    = module.alerts.stream_ocid
    function_ocid  = module.alerts.function_ocid
    connector_ocid = module.alerts.connector_ocid
    topic_ocids    = module.notifications.topic_ocids
  }
}
