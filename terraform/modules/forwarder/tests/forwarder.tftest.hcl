# ------------------------------------------------------------------------------
# OraDBA - Oracle Database Infrastructure and Security, 5630 Muri, Switzerland
# ------------------------------------------------------------------------------
# Name.......: forwarder.tftest.hcl
# Purpose....: Acceptance criteria 2-4 of docs/spec/infrastructure.md against a
#              mocked provider (no cloud access)
# License....: Apache License Version 2.0
# ------------------------------------------------------------------------------

mock_provider "oci" {
  override_data {
    target = data.oci_objectstorage_namespace.this
    values = { namespace = "examplens" }
  }
  override_data {
    target = data.oci_core_subnet.forwarder
    values = { vcn_id = "ocid1.vcn.oc1..example" }
  }
}

variables {
  tenancy_ocid               = "ocid1.tenancy.oc1..example"
  region                     = "eu-zurich-1"
  region_code                = "zrh"
  environment_code           = "lab"
  forwarder_compartment_ocid = "ocid1.compartment.oc1..forwarder"
  source_compartment_ocid    = "ocid1.compartment.oc1..source"
  subnet_ocid                = "ocid1.subnet.oc1..example"
  availability_domain        = "AD-1"
  service_cidr_label         = "all-zrh-services-in-oracle-services-network"
  hec_egress_cidr            = "192.0.2.10/32"
  image_url                  = "zrh.ocir.io/examplens/dsiem-forwarder@sha256:0000000000000000000000000000000000000000000000000000000000000000"
  create_secrets             = true
  vault_ocid                 = "ocid1.vault.oc1..example"
  key_ocid                   = "ocid1.key.oc1..example"
  hec_url                    = "https://hec.example.com:8088"
  hec_token                  = "do-not-leak-token-value"
  create_ci_push_group       = true
  forwarders = {
    fwd     = { environment_label = "lab", partition_mode = "untagged" }
    fwd-ops = { environment_label = "lab", partition_mode = "tag", partition_value = "ops" }
  }
}

# AC 2: every display name matches the convention and fits into 63 characters.
run "ac2_display_names_follow_the_convention" {
  command = apply

  assert {
    condition = alltrue([
      for n in output.display_names :
      can(regex("^[a-z]+-[a-z]{3}-(prod|test|dev|lab)-dsiem-[a-z0-9-]+-[0-9]{2}$", n)) && length(n) <= 63
    ])
    error_message = "A display name breaks the naming convention: ${join(", ", output.display_names)}"
  }

  assert {
    condition     = length(output.display_names) >= 20
    error_message = "Expected the names of all resources in the check."
  }

  assert {
    condition     = output.forwarder_environment["fwd"]["DSIEM_PARTITION_CLAIMED"] == "ops"
    error_message = "The untagged forwarder must receive the values claimed by tag forwarders."
  }

  assert {
    condition     = output.forwarder_environment["fwd-ops"]["DSIEM_PARTITION_VALUE"] == "ops"
    error_message = "The tag forwarder must receive its partition value."
  }
}

# AC 3: neither the HEC token nor the URL appears in an output.
run "ac3_no_secret_in_outputs" {
  command = apply

  assert {
    condition     = !strcontains(jsonencode(output.forwarder_environment), var.hec_token) && !strcontains(jsonencode(output.forwarder_environment), "hec.example.com")
    error_message = "A secret value reached an output."
  }

  assert {
    condition     = length(output.forwarder_environment["fwd"]["DSIEM_HEC_TOKEN_SECRET_OCID"]) > 0 && !contains(keys(output.forwarder_environment["fwd"]), "DSIEM_HEC_TOKEN")
    error_message = "The environment must carry secret OCIDs only."
  }
}

# AC 4: disabling an instance removes its container instance and alarms, not the bucket or its log.
run "ac4_disable_one_instance" {
  command = apply

  variables {
    forwarders = {
      fwd     = { environment_label = "lab", partition_mode = "untagged" }
      fwd-ops = { environment_label = "lab", partition_mode = "tag", partition_value = "ops", enabled = false }
    }
  }

  assert {
    condition     = keys(oci_container_instances_container_instance.forwarder) == ["fwd"]
    error_message = "Only the enabled instance may keep a container instance."
  }

  assert {
    condition     = length(oci_monitoring_alarm.forwarder) == 6
    error_message = "Alarms of the disabled instance must be removed."
  }

  assert {
    condition     = oci_objectstorage_bucket.state.name == "bkt-zrh-lab-dsiem-state-01" && length(oci_logging_log.forwarder) == 2
    error_message = "Bucket and logs must stay."
  }

  assert {
    condition     = !contains(keys(output.forwarder_environment["fwd"]), "DSIEM_PARTITION_CLAIMED")
    error_message = "A disabled tag forwarder claims nothing."
  }
}

run "two_whole_compartment_forwarders_are_rejected" {
  command = plan

  variables {
    forwarders = {
      a = { environment_label = "lab", partition_mode = "all" }
      b = { environment_label = "lab", partition_mode = "untagged" }
    }
  }

  expect_failures = [var.forwarders]
}

# INV-7: no public IP on any container instance, no public bucket or repository.
run "inv7_nothing_is_public" {
  command = apply

  variables {
    create_ocir_repository = true
  }

  assert {
    condition = length(oci_container_instances_container_instance.forwarder) == 2 && alltrue(flatten([
      for ci in oci_container_instances_container_instance.forwarder : [for v in ci.vnics : v.is_public_ip_assigned == false]
    ]))
    error_message = "Every container instance VNIC must have is_public_ip_assigned = false."
  }

  assert {
    condition     = oci_objectstorage_bucket.state.access_type == "NoPublicAccess"
    error_message = "The state bucket must be NoPublicAccess."
  }

  assert {
    condition     = alltrue([for r in oci_artifacts_container_repository.forwarder : r.is_public == false])
    error_message = "The OCIR repository must be private."
  }
}

run "image_must_be_pinned_by_digest" {
  command = plan

  variables {
    image_url = "zrh.ocir.io/examplens/dsiem-forwarder:latest"
  }

  expect_failures = [var.image_url]
}

run "short_digest_is_rejected" {
  command = plan

  variables {
    image_url = "zrh.ocir.io/examplens/dsiem-forwarder@sha256:0000"
  }

  expect_failures = [var.image_url]
}

run "hec_token_in_extra_env_is_rejected" {
  command = plan

  variables {
    forwarders = {
      fwd = { environment_label = "lab", extra_env = { DSIEM_HEC_TOKEN = "do-not-leak-token-value" } }
    }
  }

  expect_failures = [var.forwarders]
}

run "hec_url_in_extra_env_is_rejected" {
  command = plan

  variables {
    forwarders = {
      fwd = { environment_label = "lab", extra_env = { DSIEM_HEC_URL = "https://hec.example.com:8088" } }
    }
  }

  expect_failures = [var.forwarders]
}

run "hec_egress_to_the_internet_is_rejected" {
  command = plan

  variables {
    hec_egress_cidr = "0.0.0.0/0"
  }

  expect_failures = [var.hec_egress_cidr]
}

run "hec_egress_must_be_a_cidr" {
  command = plan

  variables {
    hec_egress_cidr = "hec.example.com"
  }

  expect_failures = [var.hec_egress_cidr]
}

run "hec_port_out_of_range_is_rejected" {
  command = plan

  variables {
    hec_port = 70000
  }

  expect_failures = [var.hec_port]
}

run "missing_secrets_are_rejected" {
  command = plan

  variables {
    create_secrets = false
  }

  expect_failures = [oci_identity_policy.forwarder]
}
