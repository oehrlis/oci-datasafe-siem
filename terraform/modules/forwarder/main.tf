# ------------------------------------------------------------------------------
# OraDBA - Oracle Database Infrastructure and Security, 5630 Muri, Switzerland
# ------------------------------------------------------------------------------
# Name.......: main.tf
# Purpose....: Container instances, network security group, state bucket,
#              secrets and logs of the Data Safe audit forwarder
# Notes......: Display names follow {resource}-{region}-{env}-{stack}-{component}-{instance}
# License....: Apache License Version 2.0
# ------------------------------------------------------------------------------

locals {
  # -- naming ------------------------------------------------------------------
  name_prefix = "${var.region_code}-${var.environment_code}-dsiem"

  trail_check_compartment = var.trail_check_compartment_ocid != "" ? var.trail_check_compartment_ocid : var.source_compartment_ocid
  state_compartment       = var.state_compartment_ocid != "" ? var.state_compartment_ocid : var.forwarder_compartment_ocid
  policy_compartment      = var.policy_compartment_ocid != "" ? var.policy_compartment_ocid : var.tenancy_ocid
  secrets_compartment     = var.secrets_compartment_ocid != "" ? var.secrets_compartment_ocid : var.forwarder_compartment_ocid
  ocir_compartment        = var.ocir_compartment_ocid != "" ? var.ocir_compartment_ocid : var.forwarder_compartment_ocid

  tags = merge(var.freeform_tags, {
    "dsiem-stack" = var.stack_name
    "dsiem-env"   = var.environment_code
    "managed-by"  = "terraform"
  })

  enabled = { for k, v in var.forwarders : k => v if v.enabled }

  # Values claimed by tag-mode forwarders; an untagged forwarder must skip them.
  claimed_values = sort([for k, v in local.enabled : (v.partition_value != "" ? v.partition_value : k) if v.partition_mode == "tag"])

  bucket_name = "bkt-${local.name_prefix}-state-01"

  hec_url_secret_ocid   = var.create_secrets ? oci_vault_secret.hec_url[0].id : var.hec_url_secret_ocid
  hec_token_secret_ocid = var.create_secrets ? oci_vault_secret.hec_token[0].id : var.hec_token_secret_ocid

  # Environment of each instance. Contains secret OCIDs only, never secret values.
  environment = {
    for k, v in local.enabled : k => merge(
      {
        DSIEM_ENVIRONMENT                  = v.environment_label
        DSIEM_WORKER_NAME                  = k
        DSIEM_STACK_NAME                   = var.stack_name
        DSIEM_SOURCE_COMPARTMENT_OCID      = var.source_compartment_ocid
        DSIEM_TRAIL_CHECK_COMPARTMENT_OCID = local.trail_check_compartment
        DSIEM_PARTITION_MODE               = v.partition_mode
        DSIEM_STATE_BUCKET                 = local.bucket_name
        DSIEM_STATE_NAMESPACE              = data.oci_objectstorage_namespace.this.namespace
        DSIEM_STATE_PREFIX                 = "dsiem/${k}/"
        DSIEM_HEC_URL_SECRET_OCID          = local.hec_url_secret_ocid
        DSIEM_HEC_TOKEN_SECRET_OCID        = local.hec_token_secret_ocid
        DSIEM_METRICS_COMPARTMENT_OCID     = var.forwarder_compartment_ocid
        DSIEM_METRICS_NAMESPACE            = var.metrics_namespace
        DSIEM_LOG_OCID                     = oci_logging_log.forwarder[k].id
      },
      v.partition_mode == "targets" ? { DSIEM_PARTITION_TARGETS = join(",", v.partition_targets) } : {},
      v.partition_mode == "tag" ? { DSIEM_PARTITION_VALUE = v.partition_value != "" ? v.partition_value : k } : {},
      v.partition_mode == "untagged" && length(local.claimed_values) > 0 ? { DSIEM_PARTITION_CLAIMED = join(",", local.claimed_values) } : {},
      v.extra_env,
    )
  }
}

data "oci_objectstorage_namespace" "this" {
  compartment_id = var.tenancy_ocid
}

data "oci_core_subnet" "forwarder" {
  subnet_id = var.subnet_ocid
}

# -- network security group: egress only ---------------------------------------
resource "oci_core_network_security_group" "nsg_forwarder" {
  compartment_id = var.forwarder_compartment_ocid
  vcn_id         = data.oci_core_subnet.forwarder.vcn_id
  display_name   = "nsg-${local.name_prefix}-fwd-01"
  freeform_tags  = local.tags
}

# Data Safe, Object Storage, Vault, Monitoring, Logging and OCIR are reached through the service gateway.
resource "oci_core_network_security_group_security_rule" "egress_osn" {
  network_security_group_id = oci_core_network_security_group.nsg_forwarder.id
  direction                 = "EGRESS"
  protocol                  = "6"
  destination_type          = "SERVICE_CIDR_BLOCK"
  destination               = var.service_cidr_label
  description               = "HTTPS to the Oracle Services Network"
  tcp_options {
    destination_port_range {
      min = 443
      max = 443
    }
  }
}

resource "oci_core_network_security_group_security_rule" "egress_hec" {
  network_security_group_id = oci_core_network_security_group.nsg_forwarder.id
  direction                 = "EGRESS"
  protocol                  = "6"
  destination_type          = "CIDR_BLOCK"
  destination               = var.hec_egress_cidr
  description               = "Splunk HTTP Event Collector"
  tcp_options {
    destination_port_range {
      min = var.hec_port
      max = var.hec_port
    }
  }
}

# -- container instances -------------------------------------------------------
resource "oci_container_instances_container_instance" "forwarder" {
  for_each = local.enabled

  compartment_id                       = var.forwarder_compartment_ocid
  availability_domain                  = var.availability_domain
  display_name                         = "ci-${local.name_prefix}-${each.key}-01"
  shape                                = var.container_shape
  container_restart_policy             = "ALWAYS"
  graceful_shutdown_timeout_in_seconds = 60
  freeform_tags                        = local.tags

  shape_config {
    ocpus         = each.value.ocpus
    memory_in_gbs = each.value.memory_gb
  }

  vnics {
    subnet_id             = var.subnet_ocid
    nsg_ids               = [oci_core_network_security_group.nsg_forwarder.id]
    is_public_ip_assigned = false
    display_name          = "vnic-${local.name_prefix}-${each.key}-01"
  }

  containers {
    display_name          = "cnt-${local.name_prefix}-${each.key}-01"
    image_url             = var.image_url
    environment_variables = local.environment[each.key]
  }
}

# -- state bucket --------------------------------------------------------------
resource "oci_objectstorage_bucket" "state" {
  compartment_id = local.state_compartment
  namespace      = data.oci_objectstorage_namespace.this.namespace
  name           = local.bucket_name
  access_type    = "NoPublicAccess"
  versioning     = "Enabled"
  kms_key_id     = var.state_kms_key_ocid != "" ? var.state_kms_key_ocid : null
  freeform_tags  = local.tags
}

resource "oci_objectstorage_object_lifecycle_policy" "state" {
  namespace = data.oci_objectstorage_namespace.this.namespace
  bucket    = oci_objectstorage_bucket.state.name

  rules {
    name        = "delete-rejected-records"
    action      = "DELETE"
    is_enabled  = true
    target      = "objects"
    time_amount = var.rejected_retention_days
    time_unit   = "DAYS"
    object_name_filter {
      inclusion_patterns = ["*/rejected/*"]
    }
  }

  rules {
    name        = "delete-old-versions"
    action      = "DELETE"
    is_enabled  = true
    target      = "previous-object-versions"
    time_amount = 30
    time_unit   = "DAYS"
  }
}

# -- secrets -------------------------------------------------------------------
resource "oci_vault_secret" "hec_url" {
  count          = var.create_secrets ? 1 : 0
  compartment_id = local.secrets_compartment
  vault_id       = var.vault_ocid
  key_id         = var.key_ocid
  secret_name    = "sec-${local.name_prefix}-hecurl-01"
  freeform_tags  = local.tags
  secret_content {
    content_type = "BASE64"
    content      = base64encode(var.hec_url)
  }
}

resource "oci_vault_secret" "hec_token" {
  count          = var.create_secrets ? 1 : 0
  compartment_id = local.secrets_compartment
  vault_id       = var.vault_ocid
  key_id         = var.key_ocid
  secret_name    = "sec-${local.name_prefix}-hectoken-01"
  freeform_tags  = local.tags
  secret_content {
    content_type = "BASE64"
    content      = base64encode(var.hec_token)
  }
}

# -- logs ----------------------------------------------------------------------
resource "oci_logging_log_group" "forwarder" {
  compartment_id = var.forwarder_compartment_ocid
  display_name   = "lg-${local.name_prefix}-fwd-01"
  freeform_tags  = local.tags
}

# Logs exist for every configured entry: a disabled instance keeps its log history.
resource "oci_logging_log" "forwarder" {
  for_each           = var.forwarders
  log_group_id       = oci_logging_log_group.forwarder.id
  display_name       = "log-${local.name_prefix}-${each.key}-01"
  log_type           = "CUSTOM"
  is_enabled         = true
  retention_duration = var.log_retention_days
  freeform_tags      = local.tags
}

# -- optional OCIR repository --------------------------------------------------
resource "oci_artifacts_container_repository" "forwarder" {
  count          = var.create_ocir_repository ? 1 : 0
  compartment_id = local.ocir_compartment
  display_name   = "dsiem-forwarder"
  is_public      = false
  is_immutable   = true
  freeform_tags  = local.tags
}
