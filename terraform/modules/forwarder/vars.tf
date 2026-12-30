# ------------------------------------------------------------------------------
# OraDBA - Oracle Database Infrastructure and Security, 5630 Muri, Switzerland
# ------------------------------------------------------------------------------
# Name.......: vars.tf
# Purpose....: Inputs of the forwarder module (docs/spec/infrastructure.md)
# License....: Apache License Version 2.0
# ------------------------------------------------------------------------------

# -- scope ---------------------------------------------------------------------
variable "tenancy_ocid" {
  description = "Tenancy OCID (dynamic group and, by default, the policy live here)."
  type        = string
}

variable "region" {
  description = "OCI region identifier, e.g. eu-zurich-1."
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
  description = "Stack name passed to DSIEM_STACK_NAME and used as metric dimension."
  type        = string
  default     = "dsiem"
}

variable "forwarder_compartment_ocid" {
  description = "Compartment for container instances, NSG, logs, alarms and topic."
  type        = string
}

variable "source_compartment_ocid" {
  description = "Root of the compartment subtree whose Data Safe audit records are read."
  type        = string
}

variable "trail_check_compartment_ocid" {
  description = "Compartment subtree for the audit trail health check. Empty: the source compartment."
  type        = string
  default     = ""
}

variable "state_compartment_ocid" {
  description = "Compartment of the state bucket. Empty: the forwarder compartment."
  type        = string
  default     = ""
}

variable "policy_compartment_ocid" {
  description = "Compartment that holds the IAM policy (closest common ancestor). Empty: the tenancy."
  type        = string
  default     = ""
}

# -- network -------------------------------------------------------------------
variable "subnet_ocid" {
  description = "Existing private subnet for the container instances. The module creates no network."
  type        = string
}

variable "availability_domain" {
  description = "Availability domain name for the container instances."
  type        = string
}

variable "service_cidr_label" {
  description = "Oracle Services Network CIDR label for egress 443, e.g. all-zrh-services-in-oracle-services-network."
  type        = string
}

variable "hec_egress_cidr" {
  description = "CIDR of the Splunk HEC endpoint, as narrow as possible (a /32 for one host). The whole internet is rejected."
  type        = string
  validation {
    condition     = can(cidrhost(var.hec_egress_cidr, 0)) && !contains(["0.0.0.0/0", "::/0"], var.hec_egress_cidr)
    error_message = "hec_egress_cidr must be a valid CIDR other than 0.0.0.0/0 or ::/0, e.g. 192.0.2.10/32."
  }
}

variable "hec_port" {
  description = "TCP port of the Splunk HEC endpoint."
  type        = number
  default     = 8088
  validation {
    condition     = var.hec_port >= 1 && var.hec_port <= 65535 && floor(var.hec_port) == var.hec_port
    error_message = "hec_port must be an integer between 1 and 65535."
  }
}

# -- secrets -------------------------------------------------------------------
variable "create_secrets" {
  description = "true: create the two secrets from hec_url/hec_token in vault_ocid/key_ocid. false: use the existing secret OCIDs."
  type        = bool
  default     = false
}

variable "vault_ocid" {
  description = "Vault for created secrets."
  type        = string
  default     = ""
}

variable "key_ocid" {
  description = "Master encryption key for created secrets."
  type        = string
  default     = ""
}

variable "secrets_compartment_ocid" {
  description = "Compartment of the secrets (created or existing). Empty: the forwarder compartment."
  type        = string
  default     = ""
}

variable "hec_url" {
  description = "HEC base URL (only with create_secrets)."
  type        = string
  default     = ""
  sensitive   = true
}

variable "hec_token" {
  description = "HEC token (only with create_secrets)."
  type        = string
  default     = ""
  sensitive   = true
}

variable "hec_url_secret_ocid" {
  description = "Existing secret holding the HEC URL (create_secrets = false)."
  type        = string
  default     = ""
}

variable "hec_token_secret_ocid" {
  description = "Existing secret holding the HEC token (create_secrets = false)."
  type        = string
  default     = ""
}

# -- image and storage ---------------------------------------------------------
variable "image_url" {
  description = "Forwarder image pinned by digest: <region>.ocir.io/<namespace>/dsiem-forwarder@sha256:<64 hex>. A tag is rejected: a restart would pull whatever the tag points to."
  type        = string
  validation {
    condition     = can(regex("@sha256:[0-9a-f]{64}$", var.image_url))
    error_message = "image_url must be pinned by digest (@sha256: followed by 64 lowercase hex characters), not by tag."
  }
}

variable "ocir_compartment_ocid" {
  description = "Compartment of the OCIR repository (image pull permission). Empty: the forwarder compartment."
  type        = string
  default     = ""
}

variable "state_kms_key_ocid" {
  description = "Optional Vault key for the state bucket. Empty: Oracle-managed keys."
  type        = string
  default     = ""
}

variable "rejected_retention_days" {
  description = "Days after which parked (rejected) records are deleted."
  type        = number
  default     = 90
}

variable "log_retention_days" {
  description = "Retention of the custom logs in days (30, 60, 90, ...)."
  type        = number
  default     = 30
}

variable "container_shape" {
  description = "Container instance shape."
  type        = string
  default     = "CI.Standard.E4.Flex"
}

# -- observability -------------------------------------------------------------
variable "metrics_namespace" {
  description = "Custom metric namespace."
  type        = string
  default     = "dsiem_forwarder"
  validation {
    condition     = can(regex("^[A-Za-z][A-Za-z0-9_]*$", var.metrics_namespace)) && !startswith(var.metrics_namespace, "oci_")
    error_message = "metrics_namespace: letters, digits, underscore; must not start with oci_."
  }
}

variable "notification_topic_ocid" {
  description = "Existing notification topic for alarms. Empty: a topic is created."
  type        = string
  default     = ""
}

variable "alarm_emails" {
  description = "E-mail subscriptions for a created topic."
  type        = list(string)
  default     = []
}

variable "alarm_lag_threshold_sec" {
  description = "Lag behind the horizon (seconds) that raises the lag alarm."
  type        = number
  default     = 1800
}

variable "alarm_severities" {
  description = "Severity per alarm check."
  type        = map(string)
  default = {
    alive    = "CRITICAL"
    lag      = "WARNING"
    errors   = "WARNING"
    late     = "WARNING"
    rejected = "WARNING"
    trails   = "INFO"
  }
}

# -- optional OCIR -------------------------------------------------------------
variable "create_ocir_repository" {
  description = "Create the private OCIR repository dsiem-forwarder."
  type        = bool
  default     = false
}

variable "create_ci_push_group" {
  description = "Create a group (and policy) allowed to push images to the repository compartment."
  type        = bool
  default     = false
}

variable "ci_push_user_ocid" {
  description = "Existing user to add to the CI push group."
  type        = string
  default     = ""
}

# -- forwarders ----------------------------------------------------------------
variable "forwarders" {
  description = "Forwarder instances keyed by a short component name (fwd, fwd-ops, ...)."
  type = map(object({
    enabled           = optional(bool, true)
    environment_label = string
    partition_mode    = optional(string, "all")
    partition_targets = optional(list(string), [])
    partition_value   = optional(string, "")
    extra_env         = optional(map(string), {})
    ocpus             = optional(number, 1)
    memory_gb         = optional(number, 4)
  }))
  validation {
    condition     = alltrue([for k, v in var.forwarders : can(regex("^[a-z][a-z0-9-]{1,20}$", k))])
    error_message = "Forwarder keys must be lowercase letters, digits and hyphens (2-21 characters)."
  }
  validation {
    condition     = alltrue([for v in values(var.forwarders) : contains(["all", "targets", "tag", "untagged"], v.partition_mode)])
    error_message = "partition_mode must be all, targets, tag or untagged."
  }
  validation {
    condition     = length([for v in values(var.forwarders) : v if v.enabled && contains(["all", "untagged"], v.partition_mode)]) <= 1
    error_message = "At most one enabled forwarder may use partition_mode all or untagged per source compartment."
  }
  validation {
    condition     = alltrue([for v in values(var.forwarders) : v.partition_mode != "targets" || length(v.partition_targets) > 0])
    error_message = "partition_mode targets needs partition_targets."
  }
  validation {
    condition     = alltrue(flatten([for v in values(var.forwarders) : [for k in keys(v.extra_env) : startswith(k, "DSIEM_")]]))
    error_message = "extra_env keys must start with DSIEM_."
  }
  validation {
    condition = alltrue(flatten([
      for v in values(var.forwarders) : [for k in keys(v.extra_env) : !contains(["DSIEM_HEC_TOKEN", "DSIEM_HEC_URL"], k)]
    ]))
    error_message = "extra_env must not carry DSIEM_HEC_TOKEN or DSIEM_HEC_URL: the HEC URL and token come from the Vault secrets (INV-6)."
  }
}

variable "freeform_tags" {
  description = "Additional freeform tags for every resource."
  type        = map(string)
  default     = {}
}
