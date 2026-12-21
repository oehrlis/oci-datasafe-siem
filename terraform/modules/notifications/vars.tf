# ------------------------------------------------------------------------------
# OraDBA - Oracle Database Infrastructure and Security, 5630 Muri, Switzerland
# ------------------------------------------------------------------------------
# Name.......: vars.tf
# Purpose....: Inputs of the notifications module: Data Safe control-plane
#              events to ONS topics by severity, for people, not the SIEM
# License....: Apache License Version 2.0
# ------------------------------------------------------------------------------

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

variable "topics_compartment_ocid" {
  description = "Compartment of the ONS topics."
  type        = string
}

variable "events_compartment_ocid" {
  description = "Compartment of the Events rules. A rule only sees events of its own compartment subtree: use the root of the Data Safe subtree (finding F9)."
  type        = string
}

variable "severities" {
  description = "Event types per severity. One topic and one rule per key; a key with an empty list gets neither."
  type        = map(list(string))
  default = {
    critical = [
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
    ]
    warning = [
      "com.oraclecloud.datasafe.securityassessmentdriftfrombaseline",
      "com.oraclecloud.datasafe.userassessmentdriftfrombaseline",
      "com.oraclecloud.datasafe.registerdatasafetarget.end",
      "com.oraclecloud.datasafe.createalertpolicy.end",
      "com.oraclecloud.datasafe.updatealertpolicy.end",
      "com.oraclecloud.datasafe.deletealertpolicy.end",
      "com.oraclecloud.datasafe.createunifiedauditpolicy.end",
      "com.oraclecloud.datasafe.updateunifiedauditpolicy.end",
      "com.oraclecloud.datasafe.changeretention.end",
      "com.oraclecloud.datasafe.auditcollectionwarning",
      "com.oraclecloud.datasafe.statechangetargetdatabase",
    ]
    info = [
      "com.oraclecloud.datasafe.refreshsecurityassessment.end",
      "com.oraclecloud.datasafe.refreshuserassessment.end",
      "com.oraclecloud.datasafe.userassessmentpasswordexpirydate",
      "com.oraclecloud.datasafe.purgeretention",
      "com.oraclecloud.datasafe.scheduledreportcomplete",
    ]
  }
  validation {
    condition     = alltrue([for k in keys(var.severities) : can(regex("^[a-z]{1,12}$", k))])
    error_message = "Severity keys must be 1-12 lowercase letters (they are part of display names)."
  }
}

variable "subscriptions" {
  description = "Subscriptions to create, e.g. { critical = [{ protocol = \"EMAIL\", endpoint = \"ops@example.com\" }] }. Default none: narrow the event set before anybody gets mail."
  type        = map(list(object({ protocol = string, endpoint = string })))
  default     = {}
}

variable "freeform_tags" {
  description = "Additional freeform tags on every resource."
  type        = map(string)
  default     = {}
}
