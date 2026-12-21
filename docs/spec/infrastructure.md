# Infrastructure for the audit forwarder - functional specification

Status: draft 1, 2026-12-18. Scope: what the Terraform configuration must provide so that the forwarder in
[worker.md](worker.md) runs. It replaces the forwarder-related infrastructure and the separate network stack of the
previous code base; the function pipeline for alerts (Events, Functions, Streaming, Service Connector) is out of
scope here and kept as is.

## Principles

- Terraform with the `oracle/oci` provider, version pinned in `required_providers` and a committed lock file.
- One root module for the forwarder, usable stand-alone or as a child module (no provider block inside the module;
  a separate root example passes the provider).
- **No network creation.** The module takes an existing subnet OCID as input. Creating VCN, gateways and route
  tables is the job of the landing zone; an example for a lab network may live under `examples/` but is not part
  of the module.
- Every OCI display name follows `{resource}-{region}-{env}-{stack}-{component}-{instance}`: all lowercase,
  hyphens only, at most 63 characters, two-digit instance suffix. Stack code: `dsiem`. Region code from a variable
  (`zrh` for `eu-zurich-1`, `fra` for `eu-frankfurt-1`, `iad` for `us-ashburn-1`). Environment code: `prod`, `test`,
  `dev` or `lab`.
- Terraform identifiers use the same pattern with underscores.
- Every resource carries freeform tags `dsiem-stack`, `dsiem-env` and `managed-by=terraform`, merged with
  user-supplied tags.

## Forwarder instances

The configuration takes a map of forwarder instances so several partitions can run side by side (see
"Partitioning" in [worker.md](worker.md)). Per entry:

| Input | Required | Meaning |
| --- | --- | --- |
| key | yes | Short component name, becomes part of the display names (`fwd`, `fwd-ops`, ...) |
| `enabled` | no, `true` | `false` removes the container instance but keeps state bucket objects |
| `partition_mode` / `partition_targets` / `partition_value` | no | Passed to `DSIEM_PARTITION_*` |
| `environment_label` | yes | Passed to `DSIEM_ENVIRONMENT` |
| `extra_env` | no | Map of further `DSIEM_*` variables |
| `ocpus` / `memory_gb` | no, 1 / 4 | Container instance shape config |

Validation in Terraform: at most one entry with `partition_mode = "all"` or `"untagged"` per source compartment;
`partition_mode = "untagged"` gets `DSIEM_PARTITION_CLAIMED` filled automatically with the `partition_value` of
every enabled `tag` entry.

## Resources

| Resource | Display name example | Requirements |
| --- | --- | --- |
| Container instance (one per enabled entry) | `ci-zrh-lab-dsiem-fwd-01` | Flex shape `CI.Standard.E4.Flex` (variable), one container, image from OCIR by digest or tag (variable), restart policy `ALWAYS`, environment from the entry plus common values, private IP only in the given subnet, network security group below, graceful shutdown timeout at least 60 s |
| Network security group | `nsg-zrh-lab-dsiem-fwd-01` | Egress TCP 443 to the Oracle Services Network (service CIDR label) and to a configurable HEC CIDR/port; no ingress |
| Dynamic group | `dg-zrh-lab-dsiem-fwd-01` | Matches `resource.type = 'computecontainerinstance'` and `resource.compartment.id = '<forwarder compartment>'` |
| IAM policy | `pol-zrh-lab-dsiem-fwd-01` | Statements in the next section; in the compartment that is the closest common ancestor, or tenancy when needed |
| Object Storage bucket | `bkt-zrh-lab-dsiem-state-01` | Private, no public access, versioning enabled (old states recoverable), optional encryption key from OCI Vault (variable). Lifecycle rule deleting objects under `*/rejected/` after a configurable number of days (default 90) |
| Vault secrets | `sec-zrh-lab-dsiem-hecurl-01`, `sec-zrh-lab-dsiem-hectoken-01` | Either created from sensitive variables in an existing vault and key, or existing secret OCIDs passed in (variable switch). Values never appear in outputs |
| Log group | `lg-zrh-lab-dsiem-fwd-01` | One per stack |
| Custom log | `log-zrh-lab-dsiem-fwd-01` (one per instance) | Retention variable (default 30 days); its OCID goes into `DSIEM_LOG_OCID` |
| Notification topic | input or `nt-zrh-lab-dsiem-alarm-01` | Existing topic OCID or a new topic with optional e-mail subscriptions |
| Alarms | `al-zrh-lab-dsiem-fwd-<check>-01` | See "Alarms" |
| OCIR repository (optional) | `dsiem-forwarder` (repository path, OCIR naming) | Private; immutable tags recommended |
| CI push group (optional) | `grp-zrh-lab-dsiem-cipush-01` | Group, policy allowing `manage repos` on the repository's compartment, optional existing user added; disabled by default |

## IAM statements

For the forwarder dynamic group (placeholders in angle brackets):

- `allow dynamic-group <dg> to read data-safe-audit-events in compartment id <source compartment>`
- `allow dynamic-group <dg> to read target-databases in compartment id <source compartment>`
- `allow dynamic-group <dg> to read data-safe-audit-trails in compartment id <trail check compartment>`
- `allow dynamic-group <dg> to manage objects in compartment id <state compartment> where target.bucket.name = '<bucket>'`
- `allow dynamic-group <dg> to read buckets in compartment id <state compartment> where target.bucket.name = '<bucket>'`
- `allow dynamic-group <dg> to read secret-bundles in compartment id <vault cmp> where target.secret.id = '<url>'`
- `allow dynamic-group <dg> to read secret-bundles in compartment id <vault cmp> where target.secret.id = '<token>'`
- `allow dynamic-group <dg> to use log-content in compartment id <log compartment>`
- `allow dynamic-group <dg> to use metrics in compartment id <metrics compartment> where target.metrics.namespace = '<namespace>'`
- `allow dynamic-group <dg> to read repos in compartment id <ocir compartment>` (image pull)

Least privilege: no `manage` except on the state bucket objects, no `data-safe-family` wildcard, secret access
restricted to the two secrets. Each statement must be justified by a comment in the code that names the forwarder
behaviour needing it.

## Alarms

All alarms on the custom metric namespace, with dimensions `stack` and `forwarder`, one set per enabled instance,
severity and threshold as variables, sent to the notification topic, message format `ONS_OPTIMIZED`, repeat
notification interval 4 h:

| Check | Query (MQL, conceptual) | Default |
| --- | --- | --- |
| `alive` | `heartbeat[10m].count()` absent for 15 minutes | critical |
| `lag` | `lag_behind_horizon_sec[5m].max()` above threshold | 1800 s, warning |
| `errors` | `task_errors[5m].max()` above 0 | warning |
| `late` | `late_events_found[1h].max()` above 0 | warning |
| `rejected` | `events_rejected[1h].sum()` above 0 | warning |
| `trails` | `trails_free_limit[1d].max()` or `trails_not_started[1d].max()` above 0 | info |

`source_idle_sec` must not get an alarm (it rises every quiet night).

## Inputs and outputs

Inputs (minimum): tenancy OCID, region, region code, environment code, forwarder compartment, source compartment,
trail check compartment, state compartment, subnet OCID, HEC egress CIDR and port, vault/key or existing secret
OCIDs, image reference, metrics namespace, notification topic or e-mail list, forwarder map, tags.

Outputs: container instance OCIDs per key, bucket name and namespace, log OCIDs, dynamic group name, alarm OCIDs,
the full environment each instance received **minus** secrets.

## Acceptance criteria

1. `terraform validate` and `tflint` pass; `terraform plan` against an empty compartment shows no network
   resources other than the network security group.
2. Every display name produced by the plan matches `^[a-z]+-[a-z]{3}-(prod|test|dev|lab)-dsiem-[a-z0-9-]+-[0-9]{2}$`
   (OCIR repository path excepted) and is at most 63 characters.
3. No plan output, state output or log contains the HEC token or URL in clear text (sensitive marking).
4. Disabling an instance in the map destroys only its container instance, its alarms and nothing in the bucket.
5. *(lab)* After apply, the forwarder starts, writes its first state object and its first heartbeat reaches the
   sink within `DSIEM_HEARTBEAT_SEC` + 60 s.
