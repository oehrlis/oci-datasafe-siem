# Alert path and notifications

Data Safe audit **records** have to be fetched: that is the forwarder ([architecture.md](architecture.md)). Data
Safe **alerts** and control-plane changes arrive as OCI Events, so they take a second, event-driven path. Two
Terraform modules cover it:

| Module | Audience | Path |
| --- | --- | --- |
| `terraform/modules/alerts` | the SIEM | Events rules -> stream -> Service Connector -> function `functions/alert-forwarder` -> HEC |
| `terraform/modules/notifications` | people | Events rules -> ONS topics by severity (critical, warning, info) |

Both are independent of the forwarder module and of each other. The example root `terraform/examples/alerts`
deploys both.

## Alert path to the SIEM

```text
Data Safe ──OCI Event──▶ rule-<r>-<e>-dsiem-alerts-01  ─┐
                         rule-<r>-<e>-dsiem-control-01 ─┴─▶ stream-<r>-<e>-dsiem-alerts-01
                                                              │ Service Connector (sch-...-alerts-01)
                                                              ▼
                                                   fn-<r>-<e>-dsiem-alertfwd-01 ──HTTPS──▶ Splunk HEC
```

- **Two rules, one stream.** The `alerts` rule selects generated audit alerts and assessment drift
  (`alert_event_types`), the `control` rule the control-plane changes that matter to security monitoring: audit
  trail stopped or started, target removed, audit policy deleted, alert throttling and the free limit warning
  `auditcollectionwarning` (`control_event_types`; an empty list removes the rule).
- **Rules sit in the root of the Data Safe subtree** (`events_compartment_ocid`). An Events rule only matches events
  of its own compartment subtree and gives no warning when it can never match (finding F9 in
  [data-safe-api-findings.md](data-safe-api-findings.md)).
- **The stream is the buffer.** When the function or the HEC is down, events wait for `stream_retention_hours`
  (24 h by default). The connector starts at `TRIM_HORIZON`, so a re-created connector re-reads what is still in the
  stream instead of skipping it: duplicates are possible, silent loss is not.
- **The function decides the sourcetype.** Only `generateauditalert` becomes `oci:datasafe:alert`; every other type
  is `oci:datasafe:event`. The mapping is explicit: a substring test on "alert" would also promote alert policy
  changes, which are configuration events.

### Function configuration

The module sets the function application's configuration; every key carries the `DSIEM_` prefix.

| Variable | Module input | Meaning |
| --- | --- | --- |
| `DSIEM_HEC_URL_SECRET_OCID`, `DSIEM_HEC_TOKEN_SECRET_OCID` | `hec_url_secret_ocid`, `hec_token_secret_ocid` | Vault secrets of the HEC; the forwarder can use the same secrets |
| `DSIEM_HEC_INDEX` | `hec_index` | Splunk index, sent only when set |
| `DSIEM_HEC_TLS_VERIFY` | `hec_tls_verify` | `true` by default |
| `DSIEM_ENV_MAP` | `env_map` | Compartment OCID -> environment label: `dsiem_env` and HEC source `oci:datasafe:<env>` |
| `DSIEM_TARGET_LOOKUP` | `target_lookup` | Target OCID -> `{name, type}`: `dsiem_target_name`, `dsiem_target_type`, HEC `host` |
| `DSIEM_DEBUG` | - | `false`; `true` logs full event bodies |

Booleans accept `true|false|yes|no|1|0`; any other value, or a map that is not a JSON object, stops the function
with an error that names the variable. An event from an unmapped compartment is delivered with
`dsiem_env=unknown` and a warning that names the compartment, so a gap in `env_map` is visible.

Without a URL secret, or with the secret value `PLACEHOLDER`, the function runs in **log-only mode**: it logs each
event (envelope only unless `DSIEM_DEBUG=true`, because alert bodies can carry SQL text and user names), forwards
nothing and says so in a warning. A HEC status outside 2xx raises, so the connector retries the batch.

### Image and deployment

```bash
make build-alert                      # local image, linux/amd64 (function shape GENERIC_X86)
docker tag dsiem-alert-forwarder:0.2.0 zrh.ocir.io/<namespace>/dsiem-alert-forwarder:0.2.0
docker push zrh.ocir.io/<namespace>/dsiem-alert-forwarder:0.2.0   # note the digest
bin/tf-deploy --stack terraform/examples/alerts --var-file terraform/examples/alerts/terraform.tfvars
```

`function_image` must be pinned by digest (`@sha256:...`); the module rejects a tag. The function application
needs a private subnet with egress to the HEC; the module creates no network.

### IAM

With `create_iam = true` (default) the module creates the dynamic group of the function and one policy. The output
`policy_statements` lists the statements also when IAM is managed elsewhere:

- `cloudEvents` may push to the stream;
- the Service Connector (restricted by principal type and compartment) may read the stream and invoke the function;
- the Functions service may read the image repository and attach to the subnet;
- the function may read exactly the two HEC secrets.

### Check after deployment

1. Trigger a test alert or stop and start an audit trail of a lab target.
2. `sourcetype="oci:datasafe:*" source="oci:datasafe:*" | stats count by sourcetype, dsiem_env`
3. If nothing arrives: the rule metrics in the Events console (matched events), the connector metrics, then the
   function invoke log (`log-<r>-<e>-dsiem-alertfwd-01`).

## Notifications to people

`terraform/modules/notifications` creates one ONS topic and one Events rule per severity (`severities`, default
critical, warning and info with the Data Safe event types). **No subscriptions are created by default.**

The reason is volume. In a production installation the three default rules matched several hundred events per day,
most of them in the info set. Mail is the wrong sink for that: after the second day nobody reads it, and the one
message that mattered is lost among the rest. A topic without subscription delivers to nobody, which is honest; a
mailbox nobody reads looks like monitoring and is not. Narrow the event sets first, then subscribe, either with the
`subscriptions` input or outside Terraform using the `topic_ocids` output.

The SIEM path above is the place for the full event stream; the notifications module is for the few events a person
must act on.
