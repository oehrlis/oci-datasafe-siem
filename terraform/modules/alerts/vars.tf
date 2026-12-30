# ------------------------------------------------------------------------------
# OraDBA - Oracle Database Infrastructure and Security, 5630 Muri, Switzerland
# ------------------------------------------------------------------------------
# Name.......: vars.tf
# Purpose....: Inputs of the alerts module: Data Safe events to Splunk HEC via
#              Events, Streaming, Service Connector and a function
# License....: Apache License Version 2.0
# ------------------------------------------------------------------------------

# -- scope ---------------------------------------------------------------------
variable "tenancy_ocid" {
  description = "Tenancy OCID (dynamic group and, by default, the policy live here)."
  type        = string
}

variable "region_code" {
  description = "Three-letter region code used in display names (zrh, fra, iad)."
  type        = string
  validation {
    condition     = can(regex("^[a-z]{3}$", var.region_code))
    error_message = "region_code must be three lowercase letters, e.g. zrh."
  }
}

variable "environment_code" {
  description = "Environment code in display names: prod, test, dev or lab."
  type        = string
  validation {
    condition     = contains(["prod", "test", "dev", "lab"], var.environment_code)
    error_message = "environment_code must be prod, test, dev or lab."
  }
}

variable "stack_name" {
  description = "Stack name, used in descriptions and the dsiem-stack tag."
  type        = string
  default     = "dsiem"
}

variable "alerts_compartment_ocid" {
  description = "Compartment for stream, function application, connector and logs."
  type        = string
}

variable "events_compartment_ocid" {
  description = "Compartment of the Events rules. A rule only sees events of its own compartment subtree: use the root of the Data Safe subtree (finding F9)."
  type        = string
}

variable "policy_compartment_ocid" {
  description = "Compartment that holds the IAM policy (closest common ancestor). Empty: the tenancy."
  type        = string
  default     = ""
}

variable "secrets_compartment_ocid" {
  description = "Compartment of the HEC secrets. Empty: the alerts compartment."
  type        = string
  default     = ""
}

variable "create_iam" {
  description = "Create the dynamic group and policy. False when IAM is managed elsewhere."
  type        = bool
  default     = true
}

# -- network and image ---------------------------------------------------------
variable "subnet_ocid" {
  description = "Existing private subnet for the function application, with egress to the HEC. The module creates no network."
  type        = string
}

variable "function_image" {
  description = "Image of functions/alert-forwarder in OCIR, by digest (region.ocir.io/namespace/repo@sha256:...)."
  type        = string
  validation {
    condition     = can(regex("@sha256:[0-9a-f]+$", var.function_image))
    error_message = "function_image must be pinned by digest (@sha256:...), not by tag."
  }
}

# -- HEC -----------------------------------------------------------------------
variable "hec_url_secret_ocid" {
  description = "Vault secret with the HEC base URL (can be shared with the forwarder module)."
  type        = string
}

variable "hec_token_secret_ocid" {
  description = "Vault secret with the HEC token."
  type        = string
}

variable "hec_index" {
  description = "Splunk index. Empty: the HEC token's default index."
  type        = string
  default     = ""
}

variable "hec_tls_verify" {
  description = "Verify the HEC certificate."
  type        = bool
  default     = true
}

variable "log_only" {
  description = "Log the events instead of forwarding them (DSIEM_LOG_ONLY). Without it, a missing or PLACEHOLDER HEC URL fails every invocation."
  type        = bool
  default     = false
}

variable "env_map" {
  description = "Compartment OCID to environment label (dsiem_env, HEC source oci:datasafe:<env>). Unmapped compartments arrive as unknown."
  type        = map(string)
  default     = {}
}

variable "target_lookup" {
  description = "Target OCID to name and type, added as dsiem_target_name and dsiem_target_type."
  type        = map(object({ name = string, type = string }))
  default     = {}
}

# -- events --------------------------------------------------------------------
variable "alert_event_types" {
  description = "Event types of the alerts rule (Data Safe alerts and assessment drift)."
  type        = list(string)
  default = [
    "com.oraclecloud.datasafe.generateauditalert",
    "com.oraclecloud.datasafe.securityassessmentdriftfrombaseline",
    "com.oraclecloud.datasafe.userassessmentdriftfrombaseline",
  ]
}

variable "control_event_types" {
  description = "Control-plane event types sent to the SIEM as well (audit trail stopped, target removed, free limit warning). Empty list: no control rule."
  type        = list(string)
  default = [
    "com.oraclecloud.datasafe.stopaudittrail.end",
    "com.oraclecloud.datasafe.startaudittrail.end",
    "com.oraclecloud.datasafe.resumeaudittrail.end",
    "com.oraclecloud.datasafe.deregisterdatasafetarget.end",
    "com.oraclecloud.datasafe.deletetargetdatabase.end",
    "com.oraclecloud.datasafe.deleteunifiedauditpolicy.end",
    "com.oraclecloud.datasafe.deleteunifiedauditpolicydefinition.end",
    "com.oraclecloud.datasafe.throttlealertgeneration",
    "com.oraclecloud.datasafe.disabledtargetalertpolicyassociation",
    "com.oraclecloud.datasafe.deletearchiveretrieval.end",
    "com.oraclecloud.datasafe.auditcollectionwarning",
  ]
}

variable "connector_active" {
  description = "State of the Service Connector. False keeps it INACTIVE (events stay in the stream for its retention)."
  type        = bool
  default     = true
}

# -- sizing and retention ------------------------------------------------------
variable "stream_retention_hours" {
  description = "Stream retention: how long events wait when the function or the HEC is down (24-168)."
  type        = number
  default     = 24
  validation {
    condition     = var.stream_retention_hours >= 24 && var.stream_retention_hours <= 168
    error_message = "stream_retention_hours must be between 24 and 168."
  }
}

variable "function_memory_mb" {
  description = "Memory of the function in MB."
  type        = number
  default     = 256
}

variable "function_timeout_sec" {
  description = "Timeout of one invocation in seconds."
  type        = number
  default     = 120
}

variable "log_retention_days" {
  description = "Retention of the function invoke log (30, 60, 90, ... days)."
  type        = number
  default     = 30
}

variable "freeform_tags" {
  description = "Additional freeform tags on every resource."
  type        = map(string)
  default     = {}
}

variable "ocir_compartment_ocid" {
  description = "Compartment of the OCIR repository with the function image. Empty: the alerts compartment."
  type        = string
  default     = ""
}
