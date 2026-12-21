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

output "forwarder" {
  description = "Module outputs (no secret values)."
  value = {
    container_instance_ids = module.forwarder.container_instance_ids
    state_bucket           = module.forwarder.state_bucket
    environment            = module.forwarder.forwarder_environment
  }
}
