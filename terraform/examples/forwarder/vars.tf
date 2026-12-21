# ------------------------------------------------------------------------------
# OraDBA - Oracle Database Infrastructure and Security, 5630 Muri, Switzerland
# ------------------------------------------------------------------------------
# Name.......: vars.tf
# Purpose....: Inputs of the example root module
# License....: Apache License Version 2.0
# ------------------------------------------------------------------------------
variable "oci_profile" {
  description = "Profile in ~/.oci/config."
  type        = string
  default     = "DEFAULT"
}

variable "tenancy_ocid" {
  description = "Tenancy OCID."
  type        = string
}

variable "region" {
  description = "Region identifier."
  type        = string
  default     = "eu-zurich-1"
}

variable "region_code" {
  description = "Region code for display names."
  type        = string
  default     = "zrh"
}

variable "environment_code" {
  description = "prod, test, dev or lab."
  type        = string
  default     = "lab"
}

variable "forwarder_compartment_ocid" {
  description = "Forwarder compartment."
  type        = string
}

variable "source_compartment_ocid" {
  description = "Source compartment subtree."
  type        = string
}

variable "subnet_ocid" {
  description = "Existing private subnet."
  type        = string
}

variable "availability_domain" {
  description = "Availability domain name."
  type        = string
}

variable "service_cidr_label" {
  description = "Oracle Services Network label."
  type        = string
  default     = "all-zrh-services-in-oracle-services-network"
}

variable "hec_egress_cidr" {
  description = "HEC CIDR."
  type        = string
}

variable "hec_port" {
  description = "HEC port."
  type        = number
  default     = 8088
}

variable "hec_url_secret_ocid" {
  description = "Existing secret with the HEC URL."
  type        = string
}

variable "hec_token_secret_ocid" {
  description = "Existing secret with the HEC token."
  type        = string
}

variable "image_url" {
  description = "Forwarder image reference (by digest)."
  type        = string
}

variable "alarm_emails" {
  description = "Alarm e-mail recipients."
  type        = list(string)
  default     = []
}

variable "forwarders" {
  description = "Forwarder instances (see the module)."
  type        = any
  default = {
    fwd = { environment_label = "lab" }
  }
}
