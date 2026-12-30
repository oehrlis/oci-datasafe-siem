# Configuration

The forwarder reads only environment variables with the prefix `DSIEM_`. The full list with defaults and ranges is
in [spec/worker.md](spec/worker.md#configuration); this page covers the decisions an operator makes.

Booleans accept `true|false|yes|no|1|0` (case-insensitive). Any other value, an integer out of range or a missing
required value stops the process with exit code 2 and a log line that lists every problem.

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
| `DSIEM_HEC_URL`, `DSIEM_HEC_TOKEN` | Plain values instead of Vault secrets (logged as a warning) |
| `DSIEM_HEC_TLS_VERIFY=false` | Allows `http://` and self-signed certificates (logged as a warning) |
| `DSIEM_OCI_CONFIG_FILE`, `DSIEM_OCI_PROFILE` | Local OCI config instead of resource principal |
| `DSIEM_INSTANCE_PRINCIPAL=true` | Instance principal on a compute instance |
| `DSIEM_START_AT` | First position for a new state object (ISO-8601 UTC) |
