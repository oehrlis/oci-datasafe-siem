# ------------------------------------------------------------------------------
# OraDBA - Oracle Database Infrastructure and Security, 5630 Muri, Switzerland
# ------------------------------------------------------------------------------
# Name.......: main.tf
# Purpose....: Data Safe events to Splunk HEC: Events rules -> stream ->
#              Service Connector -> function (functions/alert-forwarder)
# License....: Apache License Version 2.0
# ------------------------------------------------------------------------------

locals {
  name_prefix = "${var.region_code}-${var.environment_code}-dsiem"

  policy_compartment  = var.policy_compartment_ocid != "" ? var.policy_compartment_ocid : var.tenancy_ocid
  secrets_compartment = var.secrets_compartment_ocid != "" ? var.secrets_compartment_ocid : var.alerts_compartment_ocid
  ocir_compartment    = var.ocir_compartment_ocid != "" ? var.ocir_compartment_ocid : var.alerts_compartment_ocid
  create_nsg          = var.hec_egress_cidr != ""

  tags = merge(var.freeform_tags, {
    "dsiem-stack" = var.stack_name
    "dsiem-env"   = var.environment_code
    "managed-by"  = "terraform"
  })

  # One rule per event set, both into the same stream. The function decides
  # the sourcetype from the event type, the rules only select.
  rules = merge(
    { alerts = { types = var.alert_event_types, description = "Data Safe alerts and assessment drift to the SIEM stream" } },
    length(var.control_event_types) > 0 ? {
      control = { types = var.control_event_types, description = "Data Safe control-plane events to the SIEM stream" }
    } : {},
  )

  function_config = {
    DSIEM_HEC_URL_SECRET_OCID   = var.hec_url_secret_ocid
    DSIEM_HEC_TOKEN_SECRET_OCID = var.hec_token_secret_ocid
    DSIEM_HEC_INDEX             = var.hec_index
    DSIEM_HEC_TLS_VERIFY        = var.hec_tls_verify ? "true" : "false"
    DSIEM_ENV_MAP               = jsonencode(var.env_map)
    DSIEM_TARGET_LOOKUP         = jsonencode(var.target_lookup)
    DSIEM_DEBUG                 = "false"
    DSIEM_LOG_ONLY              = var.log_only ? "true" : "false"
  }
}

data "oci_core_subnet" "alerts" {
  subnet_id = var.subnet_ocid
}

# -- stream --------------------------------------------------------------------
resource "oci_streaming_stream" "alerts" {
  compartment_id     = var.alerts_compartment_ocid
  name               = "stream-${local.name_prefix}-alerts-01"
  partitions         = 1
  retention_in_hours = var.stream_retention_hours
  freeform_tags      = local.tags
}

# -- events rules --------------------------------------------------------------
resource "oci_events_rule" "datasafe" {
  for_each = local.rules

  compartment_id = var.events_compartment_ocid
  display_name   = "rule-${local.name_prefix}-${each.key}-01"
  description    = each.value.description
  is_enabled     = true
  condition      = jsonencode({ eventType = each.value.types })
  freeform_tags  = local.tags

  actions {
    action {
      action_type = "OSS"
      is_enabled  = true
      stream_id   = oci_streaming_stream.alerts.id
    }
  }

  lifecycle {
    ignore_changes = [defined_tags]
  }
}

# -- network security group: egress only (optional) ----------------------------
# NSG rules add to the subnet's security list; the NSG is the module's own
# statement of where the function may connect, the security list must not be
# wider for it to be a boundary.
resource "oci_core_network_security_group" "alerts" {
  count          = local.create_nsg ? 1 : 0
  compartment_id = var.alerts_compartment_ocid
  vcn_id         = data.oci_core_subnet.alerts.vcn_id
  display_name   = "nsg-${local.name_prefix}-alertfwd-01"
  freeform_tags  = local.tags
}

resource "oci_core_network_security_group_security_rule" "alerts_egress_hec" {
  count                     = local.create_nsg ? 1 : 0
  network_security_group_id = oci_core_network_security_group.alerts[0].id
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

# Vault (HEC secrets) through the service gateway.
resource "oci_core_network_security_group_security_rule" "alerts_egress_osn" {
  count                     = local.create_nsg && var.service_cidr_label != "" ? 1 : 0
  network_security_group_id = oci_core_network_security_group.alerts[0].id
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

# -- function ------------------------------------------------------------------
resource "oci_functions_application" "alerts" {
  compartment_id             = var.alerts_compartment_ocid
  display_name               = "fnapp-${local.name_prefix}-alerts-01"
  subnet_ids                 = [var.subnet_ocid]
  network_security_group_ids = [for n in oci_core_network_security_group.alerts : n.id]
  config                     = local.function_config
  shape                      = "GENERIC_X86"
  freeform_tags              = local.tags

  lifecycle {
    ignore_changes = [defined_tags]
  }
}

resource "oci_functions_function" "alert_forwarder" {
  application_id     = oci_functions_application.alerts.id
  display_name       = "fn-${local.name_prefix}-alertfwd-01"
  memory_in_mbs      = var.function_memory_mb
  timeout_in_seconds = var.function_timeout_sec
  freeform_tags      = local.tags

  # source_details replaces the deprecated top-level image attribute
  # (provider 10); CONTAINER_IMAGE is the source type for an OCIR image.
  source_details {
    source_type = "CONTAINER_IMAGE"
    image       = var.function_image
  }

  lifecycle {
    ignore_changes = [defined_tags]
  }
}

resource "oci_logging_log_group" "alerts" {
  compartment_id = var.alerts_compartment_ocid
  display_name   = "lg-${local.name_prefix}-alerts-01"
  description    = "Logs of the Data Safe alert path (${var.stack_name})"
  freeform_tags  = local.tags
}

resource "oci_logging_log" "invoke" {
  display_name       = "log-${local.name_prefix}-alertfwd-01"
  log_group_id       = oci_logging_log_group.alerts.id
  log_type           = "SERVICE"
  is_enabled         = true
  retention_duration = var.log_retention_days
  freeform_tags      = local.tags

  configuration {
    compartment_id = var.alerts_compartment_ocid
    source {
      category    = "invoke"
      resource    = oci_functions_application.alerts.id
      service     = "functions"
      source_type = "OCISERVICE"
    }
  }
}

# -- connector -----------------------------------------------------------------
resource "oci_sch_service_connector" "alerts" {
  compartment_id = var.alerts_compartment_ocid
  display_name   = "sch-${local.name_prefix}-alerts-01"
  description    = "Data Safe events from the stream to the alert forwarder function"
  state          = var.connector_active ? "ACTIVE" : "INACTIVE"
  freeform_tags  = local.tags

  source {
    kind      = "streaming"
    stream_id = oci_streaming_stream.alerts.id
    cursor {
      kind = "TRIM_HORIZON"
    }
  }

  target {
    kind        = "functions"
    function_id = oci_functions_function.alert_forwarder.id
  }

  depends_on = [oci_identity_policy.alerts]

  lifecycle {
    ignore_changes = [defined_tags]
  }
}
