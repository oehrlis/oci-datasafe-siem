# ------------------------------------------------------------------------------
# OraDBA - Oracle Database Infrastructure and Security, 5630 Muri, Switzerland
# ------------------------------------------------------------------------------
# Name.......: vars.tf
# Purpose....: Inputs of the alerts example root module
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

variable "alerts_compartment_ocid" {
  description = "Compartment for stream, function, connector and topics."
  type        = string
}

variable "datasafe_compartment_ocid" {
  description = "Root of the Data Safe compartment subtree (Events rules live here)."
  type        = string
}

variable "subnet_ocid" {
  description = "Existing private subnet with egress to the HEC."
  type        = string
}

variable "function_image" {
  description = "Alert forwarder image by digest."
  type        = string
}

variable "hec_url_secret_ocid" {
  description = "Vault secret with the HEC base URL."
  type        = string
}

variable "hec_token_secret_ocid" {
  description = "Vault secret with the HEC token."
  type        = string
}

variable "env_map" {
  description = "Compartment OCID to environment label."
  type        = map(string)
  default     = {}
}

variable "hec_egress_cidr" {
  description = "CIDR of the HEC endpoint. Set: the function application gets an egress-only NSG. Empty: no NSG."
  type        = string
  default     = ""
}

variable "hec_port" {
  description = "TCP port of the HEC endpoint (NSG rule)."
  type        = number
  default     = 8088
}

variable "service_cidr_label" {
  description = "Oracle Services Network CIDR label for the NSG (Vault access), e.g. all-zrh-services-in-oracle-services-network."
  type        = string
  default     = ""
}

variable "connector_ocid" {
  description = "Second apply: output alerts.connector_ocid of the first apply, narrows the connector statements to this connector."
  type        = string
  default     = ""
}
