# ------------------------------------------------------------------------------
# OraDBA - Oracle Database Infrastructure and Security, 5630 Muri, Switzerland
# ------------------------------------------------------------------------------
# Name.......: versions.tf
# Purpose....: Provider requirements of the notifications module (no provider block:
#              the calling root module passes the provider)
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
