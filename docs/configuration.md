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
`DSIEM_PARTITION_TAG`). The Terraform module fills `DSIEM_PARTITION_CLAIMED` automatically.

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
