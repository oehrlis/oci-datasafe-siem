# ------------------------------------------------------------------------------
# OraDBA - Oracle Database Infrastructure and Security, 5630 Muri, Switzerland
# ------------------------------------------------------------------------------
# Name.......: main.tf
# Purpose....: Example root module: provider plus one call of the forwarder
#              module. Copy terraform.tfvars.example to terraform.tfvars.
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

  # Remote state (recommended beyond a lab). Without a backend the state is a
  # local terraform.tfstate next to this file. The state holds OCIDs and the
  # tenancy layout, and with create_secrets = true also the HEC URL and token
  # (base64): keep it in a private, versioned bucket that only the deploying
  # group can read, created outside this stack. The native oci backend needs
  # Terraform >= 1.12; older versions use the S3-compatible API of Object
  # Storage (backend "s3"). See docs/operations.md, section State.
  #
  # backend "oci" {
  #   bucket    = "bkt-<region>-<env>-dsiem-tfstate-01"
  #   namespace = "<namespace>"
  #   key       = "dsiem/forwarder/terraform.tfstate"
  #   region    = "eu-zurich-1"
  # }
}

provider "oci" {
  region              = var.region
  config_file_profile = var.oci_profile
}

module "forwarder" {
  source = "../../modules/forwarder"

  tenancy_ocid               = var.tenancy_ocid
  region                     = var.region
  region_code                = var.region_code
  environment_code           = var.environment_code
  forwarder_compartment_ocid = var.forwarder_compartment_ocid
  source_compartment_ocid    = var.source_compartment_ocid
  subnet_ocid                = var.subnet_ocid
  availability_domain        = var.availability_domain
  service_cidr_label         = var.service_cidr_label
  hec_egress_cidr            = var.hec_egress_cidr
  hec_port                   = var.hec_port
  hec_url_secret_ocid        = var.hec_url_secret_ocid
  hec_token_secret_ocid      = var.hec_token_secret_ocid
  image_url                  = var.image_url
  alarm_emails               = var.alarm_emails
  forwarders                 = var.forwarders
}

# Module API of the forwarder module (outputs.tf): region, container_instance_ids,
# state_bucket, log_ids, dynamic_group_name, alarm_ids, forwarder_environment
# (sensitive) and display_names. The example passes on what an operator needs;
# log_ids, alarm_ids and dynamic_group_name are there for callers that wire
# their own log routing, alarm subscriptions or IAM.
output "forwarder" {
  description = "Module outputs (no secret values)."
  value = {
    region                 = module.forwarder.region
    container_instance_ids = module.forwarder.container_instance_ids
    state_bucket           = module.forwarder.state_bucket
  }
}

output "forwarder_environment" {
  description = "Environment of each container instance (secret OCIDs only); sensitive because extra_env is free-form."
  value       = module.forwarder.forwarder_environment
  sensitive   = true
}
