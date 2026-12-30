# Configuration

The forwarder reads only environment variables with the prefix `DSIEM_`. This page is the complete operator
reference: the first sections cover the decisions an operator makes, [Reference](#reference) lists every variable
with default and range, [Exit codes](#exit-codes-of-the-forwarder) lists how the process ends.
`tests/test_config_reference.py` keeps the reference in step with `src/dsiem_forwarder/settings.py`.

Values are trimmed; an empty value counts as unset. Booleans accept `true|false|yes|no|1|0` (case-insensitive).
Any other value, an integer out of range or a missing required value stops the process with exit code 2 and a log
line that lists every problem. Durations are in seconds.

## Minimum

| Variable | Example |
| --- | --- |
| `DSIEM_ENVIRONMENT` | `prod` |
| `DSIEM_SOURCE_COMPARTMENT_OCID` | `<compartment-ocid>` |
| `DSIEM_STATE_BUCKET` | `bkt-zrh-prod-dsiem-state-01` |
| `DSIEM_HEC_URL_SECRET_OCID`, `DSIEM_HEC_TOKEN_SECRET_OCID` | `<secret-ocid>` |

The Terraform module sets all of these, plus worker name, stack, state prefix, metrics and custom log.

## Partitioning

| Situation | Setting |
| --- | --- |
| One forwarder for the whole subtree | `DSIEM_PARTITION_MODE=all` (default) |
| A fixed list of databases | `targets` with `DSIEM_PARTITION_TARGETS` |
| Busy databases on their own forwarder | `tag` on that forwarder (`DSIEM_PARTITION_VALUE`), `untagged` with `DSIEM_PARTITION_CLAIMED` on the forwarder for the rest |

Tag the target databases with the freeform tag `dsiem-partition` (or a defined tag `namespace.key`, set
`DSIEM_PARTITION_TAG`). The Terraform module fills `DSIEM_PARTITION_CLAIMED` automatically. `untagged` without
`DSIEM_PARTITION_CLAIMED` reads every target like `all` and logs a warning: correct when no tag forwarder is enabled,
a double delivery when one is.

When a refresh (`DSIEM_TARGET_REFRESH_SEC`) adds targets to the partition, the forwarder reads their records from the
previous refresh minus `DSIEM_SETTLE_DELAY_SEC` up to the committed position again before the next pass (warning
"partition gained targets", heartbeat field `catch_up_targets`). If the process stops before this catch-up
completes, rewind with `state-set` to the `from` value of that warning.

## Delivery safeguards

| Variable | Default | Range | Effect |
| --- | --- | --- | --- |
| `DSIEM_HEC_REJECT_STOP` | `50` | 1-100000 | Rejected records in a row that stop the forwarder (exit code 3, position kept). A batch rejected as a whole stops it as well; a single poison record is parked |
| `DSIEM_RECOUNT_WINDOWS` | `1` | 1-100 | Closed windows checked per recount run (`DSIEM_RECOUNT_EVERY_SEC`); the log names the coverage as "n of N windows" |

The HEC URL (`DSIEM_HEC_URL` or the secret) may be the base URL (`https://host:8088`) or the full endpoint ending in
`/services/collector/event`; the secret can be shared with the alert function. The forwarder accepts a batch only on
HTTP 200 with the HEC body code 0, does not follow redirects, retries 408 like 429 and 5xx, and treats 404 as a
rejection. Its log shows the HEC URL as scheme and port only.

Without a state object and without `DSIEM_START_AT` or `DSIEM_START_FROM_HISTORY`, the forwarder starts at the
horizon: it logs a warning, sends the notice `fresh_start_at_horizon` and sets the heartbeat field `fresh_start`. A
lost or renamed state object (lifecycle rule, new `DSIEM_WORKER_NAME`, new bucket) looks the same; set the position
with `state-set` if records before the horizon are needed.

## Tuning

| Symptom | Lever |
| --- | --- |
| `lag_behind_horizon_sec` grows | Narrower partitions; check `query_pages` against `DSIEM_WINDOW_PAGE_BUDGET` |
| Warning "page budget exceeded at the minimum window width" | Split the partition: a single collection batch is larger than the budget |
| `late_events_found` above 0 | Raise `DSIEM_SETTLE_DELAY_SEC`, then rewind with `state-set` |
| HEC rejects bodies with 413 | Lower `DSIEM_HEC_BATCH_MAX_BYTES` below the HEC `max_content_length` |

## Local and development settings

| Variable | Use |
| --- | --- |
| `DSIEM_HEC_URL`, `DSIEM_HEC_TOKEN` | Plain values instead of Vault secrets. A plain token is logged as a warning on every start (the token value itself is redacted); a plain URL is not |
| `DSIEM_HEC_TLS_VERIFY=false` | Allows `http://` and self-signed certificates (logged as a warning) |
| `DSIEM_OCI_CONFIG_FILE`, `DSIEM_OCI_PROFILE` | Local OCI config instead of resource principal |
| `DSIEM_INSTANCE_PRINCIPAL=true` | Instance principal on a compute instance |
| `DSIEM_START_AT` | First position for a new state object (ISO-8601 UTC) |

OCI authentication, in this order: resource principal when the container runtime provides it, then instance
principal when `DSIEM_INSTANCE_PRINCIPAL=true`, then the OCI config file. The chosen method is logged once at start.

## Reference

### Identity and scope

| Variable | Default | Meaning |
| --- | --- | --- |
| `DSIEM_ENVIRONMENT` | required | Environment label of the source databases, one of `DSIEM_ENVIRONMENT_ALLOWED`. Written into every event (field `dsiem_env`) and into the HEC `source` |
| `DSIEM_ENVIRONMENT_ALLOWED` | `prod,test,dev,lab` | Comma-separated permitted labels, each matching `^[a-z][a-z0-9-]{1,15}$` |
| `DSIEM_WORKER_NAME` | `worker-01` | Name of this instance: metric dimension, heartbeat field, default partition value and state prefix |
| `DSIEM_STACK_NAME` | `default` | Deployment stack; metric dimension so several stacks can share one metric namespace |
| `DSIEM_SOURCE_COMPARTMENT_OCID` | required | Root of the compartment subtree that is read |

### Partition

| Variable | Default | Meaning |
| --- | --- | --- |
| `DSIEM_PARTITION_MODE` | `all` | `all`, `targets`, `tag` or `untagged` |
| `DSIEM_PARTITION_TARGETS` | - | Mode `targets` only: comma-separated target database OCIDs |
| `DSIEM_PARTITION_TAG` | `dsiem-partition` | Modes `tag` and `untagged`: `key` (freeform tag) or `namespace.key` (defined tag) |
| `DSIEM_PARTITION_VALUE` | `DSIEM_WORKER_NAME` | Mode `tag`: tag value this instance owns |
| `DSIEM_PARTITION_CLAIMED` | - | Mode `untagged` only: comma-separated tag values owned by other instances |
| `DSIEM_FILTER_MAX_CHARS` | `3000` | Upper bound for one API filter expression (500-8000) |
| `DSIEM_TARGET_REFRESH_SEC` | `900` | Interval for re-listing targets in modes other than `all` (60-86400) |

### Reading

| Variable | Default | Meaning |
| --- | --- | --- |
| `DSIEM_PAGE_LIMIT` | `2000` | Page size of the audit event list call (100-5000) |
| `DSIEM_LIST_LIMIT` | `500` | Page size of the target and audit trail list calls (10-1000) |
| `DSIEM_SETTLE_DELAY_SEC` | `180` | Settle delay: the horizon is now minus this value (30-3600) |
| `DSIEM_WINDOW_INITIAL_SEC` | `30` | Window width of the first pass (1-3600) |
| `DSIEM_WINDOW_MIN_SEC` | `5` | Lower bound of the adaptive window width (1-3600) |
| `DSIEM_WINDOW_MAX_SEC` | `300` | Upper bound of the adaptive window width (1-86400); min <= initial <= max |
| `DSIEM_WINDOW_PAGE_BUDGET` | `20` | Target pages per query group and pass (2-500) |
| `DSIEM_POLL_GAP_SEC` | `120` | Minimum time between two pass starts once the position has reached the horizon (10-3600) |
| `DSIEM_START_AT` | - | ISO-8601 time where a first run begins; read only when no state object exists |
| `DSIEM_START_FROM_HISTORY` | `false` | First run without `DSIEM_START_AT`: `true` reads the retained history, `false` starts at the horizon |
| `DSIEM_API_TIMEOUT_SEC` | `120` | Read timeout per API call (10-900) |

### State

| Variable | Default | Meaning |
| --- | --- | --- |
| `DSIEM_STATE_BUCKET` | required | Object Storage bucket for the state object and rejected records |
| `DSIEM_STATE_PREFIX` | `dsiem/<DSIEM_WORKER_NAME>/` | Object name prefix: state object `<prefix>position.json`, rejected records below `<prefix>rejected/` |
| `DSIEM_STATE_NAMESPACE` | looked up | Object Storage namespace; looked up through the API when unset |

### Delivery

| Variable | Default | Meaning |
| --- | --- | --- |
| `DSIEM_HEC_URL_SECRET_OCID` | - | Vault secret holding the HEC URL |
| `DSIEM_HEC_TOKEN_SECRET_OCID` | - | Vault secret holding the HEC token |
| `DSIEM_HEC_URL` | - | Plain HEC URL, used only when the URL secret OCID is unset |
| `DSIEM_HEC_TOKEN` | - | Plain HEC token, used only when the token secret OCID is unset; logged as a warning |
| `DSIEM_HEC_INDEX` | - | Splunk index; unset: the token's default index applies |
| `DSIEM_HEC_SOURCETYPE_AUDIT` | `oci:datasafe:audit` | Sourcetype of audit records |
| `DSIEM_HEC_SOURCETYPE_HEARTBEAT` | `oci:datasafe:forwarder` | Sourcetype of heartbeat events |
| `DSIEM_HEC_SOURCETYPE_NOTICE` | `oci:datasafe:notice` | Sourcetype of notices the forwarder generates (trail health, fresh start) |
| `DSIEM_HEC_BATCH_MAX_BYTES` | `524288` | Maximum request body (4096-10485760); keep it below the HEC `max_content_length` |
| `DSIEM_HEC_TIMEOUT_SEC` | `30` | Timeout per HEC request (1-300) |
| `DSIEM_HEC_RETRY_MAX_SEC` | `120` | Ceiling of the retry back-off (1-3600) |
| `DSIEM_HEC_REJECT_STOP` | `50` | Rejected records in a row that stop the forwarder (1-100000), see "Delivery safeguards" |
| `DSIEM_HEC_TLS_VERIFY` | `true` | Certificate verification; `false` is logged as a warning on every start |
| `DSIEM_HEC_CA_FILE` | - | CA bundle for the HEC certificate; takes precedence over the system store |

### Observability, recount and trail check

| Variable | Default | Meaning |
| --- | --- | --- |
| `DSIEM_HEARTBEAT_SEC` | `300` | Interval of heartbeat event and metric publication (30-3600) |
| `DSIEM_METRICS_COMPARTMENT_OCID` | - | Compartment for custom metrics; unset: no metrics, logged once at start |
| `DSIEM_METRICS_NAMESPACE` | `dsiem_forwarder` | Custom metric namespace: letters, digits, underscore, not starting with `oci_` |
| `DSIEM_LOG_OCID` | - | OCI Logging custom log that receives the forwarder's log lines in addition to stdout |
| `DSIEM_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `DSIEM_RECOUNT_EVERY_SEC` | `1800` | Interval of the late-record recount (0-604800); `0` disables it (logged) |
| `DSIEM_RECOUNT_MIN_AGE_SEC` | `3600` | Minimum age of a window before it is recounted (0-2592000) |
| `DSIEM_RECOUNT_MAX_PAGES` | `25` | Page cap of one recount; reaching it makes the recount inconclusive (1-10000) |
| `DSIEM_RECOUNT_KEEP` | `200` | Window records kept in the state object for recounts (1-10000) |
| `DSIEM_RECOUNT_WINDOWS` | `1` | Closed windows checked per recount run (1-100) |
| `DSIEM_TRAIL_CHECK_SEC` | `86400` | Interval of the audit trail health check (0-2592000); `0` disables it (logged) |
| `DSIEM_TRAIL_CHECK_COMPARTMENT_OCID` | `DSIEM_SOURCE_COMPARTMENT_OCID` | Compartment subtree for the trail health check |
| `DSIEM_TRAIL_ENV_MAP` | - | JSON object compartment OCID -> environment label, for trails outside the source compartment |

### OCI authentication

| Variable | Default | Meaning |
| --- | --- | --- |
| `DSIEM_INSTANCE_PRINCIPAL` | `false` | Use the instance principal when no resource principal is available |
| `DSIEM_OCI_CONFIG_FILE` | `~/.oci/config` | OCI config file for local runs |
| `DSIEM_OCI_PROFILE` | `DEFAULT` | Profile in the OCI config file |

## Exit codes of the forwarder

| Code | Cause | Action |
| --- | --- | --- |
| 0 | Orderly shutdown (SIGTERM or SIGINT; the window in flight is not committed) | None |
| 1 | Unhandled error, logged with a stack trace | Read the log; a restart is safe, the position was not moved |
| 2 | Configuration or start-up error: invalid variables, HEC secret resolution, an OCI API error at start (namespace lookup, state read, partition), unknown state schema | Fix the configuration; a restart does not help |
| 3 | HEC refuses delivery: token rejected (401/403), a batch rejected as a whole, or `DSIEM_HEC_REJECT_STOP` records rejected in a row | Fix the token, index, endpoint or HEC state, then restart; the position was kept |
| 4 | State write conflict: another instance writes the same state object | Make sure only one instance uses the state prefix |

Errors of a single pass (Data Safe API error after the SDK's own retries, Object Storage read error) are not fatal:
the forwarder logs them, counts `task_errors{task=pass}`, keeps the position and retries after
`DSIEM_POLL_GAP_SEC`. The operator tools have their own exit codes, see
[operations.md](operations.md#exit-codes-of-the-cli-tools).
