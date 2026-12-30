# Audit forwarder - functional specification

> Frozen clean-room record (state of `573359a`), not maintained. Current behaviour: [README.md](README.md).

Status: draft 1, 2026-12-18. Language: English. Normative words: **must**, **must not**, **should**, **may**.

This document describes **behaviour and interfaces** of the audit forwarder ("the forwarder"): a long-running
process that reads Oracle Data Safe audit records through the public Data Safe API and delivers them to a Splunk
HTTP Event Collector (HEC). It deliberately does not prescribe modules, classes or function names. Sources are
listed in [sources.md](sources.md); requirements derived from the project's own API findings paper are in
[requirements-from-findings.md](requirements-from-findings.md) and referenced here as `FR-<n>`.

## Purpose and scope

- Read audit records of all Data Safe target databases in a configured compartment subtree (or a configured
  partition of it, see "Partitioning") and forward each record to Splunk HEC exactly as Data Safe returns it,
  wrapped in the HEC event envelope.
- Run unattended for months on an OCI Container Instance, as a single instance per partition.
- Guarantee **at-least-once** delivery: no record that Data Safe makes visible within the settle delay is ever
  skipped; duplicates are allowed and bounded.
- Report its own health through a heartbeat event in Splunk, OCI Monitoring custom metrics and structured logs.
- Out of scope: Data Safe alerts (handled by the event-driven function pipeline), Splunk indexer acknowledgement
  (see "Future options"), any write access to Data Safe.

## Terms

| Term | Meaning |
| --- | --- |
| collection time | `timeCollected` of an audit record: when Data Safe stored it. Records arrive in batches that share one stamp (FR-3) |
| event time | `auditEventTime`: when the action happened in the database |
| settle delay | Seconds a collection time must lie in the past before records with that stamp are read |
| horizon | `now - settle delay`, evaluated once at the start of a pass |
| position | Collection time up to which (exclusive) every record of the partition has been delivered. Persisted |
| window | Half-open interval `[position, end)` on collection time, read in one pass |
| pass | One read of one window over all query groups, followed by delivery and, on success, a position commit |
| query group | Subset of the partition that fits into one API filter (see "Partitioning") |
| partition | The set of targets one forwarder instance owns |
| rejected record | A record the HEC refuses permanently; it is parked in Object Storage instead of blocking delivery |

## Runtime environment

- Python 3.12 or later, OCI Python SDK, an HTTP client library. No other runtime services.
- Authentication to OCI, in this order: resource principal (when the container runtime provides it), then instance
  principal (when explicitly enabled), then the local OCI config file and profile (for development only). The
  chosen method must be logged once at start.
- All configuration comes from environment variables (next section). Secrets come from OCI Vault, never from the
  image.

## Configuration

Every variable carries the prefix `DSIEM_`. Values are trimmed. Boolean values accept `true|false|yes|no|1|0`
case-insensitively; **any other value is a configuration error** (no silent default). Integer values must parse
and lie in the stated range, else configuration error. Durations are in seconds unless the name says otherwise.

### Identity and scope

| Variable | Default | Meaning |
| --- | --- | --- |
| `DSIEM_ENVIRONMENT` | - (required) | Environment label of the source databases. Must be one of `DSIEM_ENVIRONMENT_ALLOWED`. Written into every event (field `dsiem_env`) and into the HEC `source` |
| `DSIEM_ENVIRONMENT_ALLOWED` | `prod,test,dev,lab` | Comma-separated list of permitted labels, each matching `^[a-z][a-z0-9-]{1,15}$` |
| `DSIEM_WORKER_NAME` | `worker-01` | Name of this instance; metric dimension, heartbeat field, partition owner name |
| `DSIEM_STACK_NAME` | `default` | Name of the deployment stack; metric dimension so several stacks can share one metric namespace |
| `DSIEM_SOURCE_COMPARTMENT_OCID` | - (required) | Root of the compartment subtree that is read |

### Partition variables

| Variable | Default | Meaning |
| --- | --- | --- |
| `DSIEM_PARTITION_MODE` | `all` | `all`, `targets`, `tag` or `untagged` - see "Partitioning" |
| `DSIEM_PARTITION_TARGETS` | - | Mode `targets`: comma-separated target database OCIDs |
| `DSIEM_PARTITION_TAG` | `dsiem-partition` | Modes `tag`/`untagged`: tag that names the owning forwarder. `key` = freeform tag, `namespace.key` = defined tag |
| `DSIEM_PARTITION_VALUE` | `DSIEM_WORKER_NAME` | Mode `tag`: tag value this instance owns |
| `DSIEM_PARTITION_CLAIMED` | - | Mode `untagged`: comma-separated tag values owned by other running instances |
| `DSIEM_FILTER_MAX_CHARS` | `3000` | Upper bound for the length of one API filter expression (range 500-8000), FR-7 |
| `DSIEM_TARGET_REFRESH_SEC` | `900` | Interval for re-listing targets in modes other than `all` (range 60-86400) |

### Reading

| Variable | Default | Meaning |
| --- | --- | --- |
| `DSIEM_PAGE_LIMIT` | `2000` | Page size for the audit event list call (range 100-5000), FR-1 |
| `DSIEM_LIST_LIMIT` | `500` | Page size for target and audit-trail list calls (range 10-1000), FR-6 |
| `DSIEM_SETTLE_DELAY_SEC` | `180` | Settle delay (range 30-3600), FR-3 |
| `DSIEM_WINDOW_INITIAL_SEC` | `30` | Window width of the first pass after start (range 1-3600) |
| `DSIEM_WINDOW_MIN_SEC` | `5` | Lower bound of the adaptive window width |
| `DSIEM_WINDOW_MAX_SEC` | `300` | Upper bound of the adaptive window width, FR-2 |
| `DSIEM_WINDOW_PAGE_BUDGET` | `20` | Target number of pages per query group and pass (range 2-500) |
| `DSIEM_POLL_GAP_SEC` | `120` | Minimum time between the starts of two passes once the position has reached the horizon (range 10-3600) |
| `DSIEM_START_AT` | - | ISO-8601 UTC time where a first run begins (only read when no state object exists) |
| `DSIEM_START_FROM_HISTORY` | `false` | First run without `DSIEM_START_AT`: `true` reads the full retained history, `false` starts at the horizon |
| `DSIEM_API_TIMEOUT_SEC` | `120` | Read timeout per API call (range 10-900), FR-2 |

### State variables

| Variable | Default | Meaning |
| --- | --- | --- |
| `DSIEM_STATE_BUCKET` | - (required) | Object Storage bucket for the state object and rejected records |
| `DSIEM_STATE_PREFIX` | `dsiem/<DSIEM_WORKER_NAME>/` | Object name prefix; the state object is `<prefix>position.json`, rejected records go below `<prefix>rejected/` |
| `DSIEM_STATE_NAMESPACE` | looked up | Object Storage namespace; looked up through the API when unset |

### Delivery

| Variable | Default | Meaning |
| --- | --- | --- |
| `DSIEM_HEC_URL_SECRET_OCID` | - | Vault secret holding the HEC base URL (`https://host:port`) |
| `DSIEM_HEC_TOKEN_SECRET_OCID` | - | Vault secret holding the HEC token |
| `DSIEM_HEC_URL` / `DSIEM_HEC_TOKEN` | - | Plain values for local runs and tests. Used only when the matching secret OCID is unset; the forwarder logs a warning when a plain token is used |
| `DSIEM_HEC_INDEX` | - | Splunk index. Empty: field omitted, the token's default index applies |
| `DSIEM_HEC_SOURCETYPE_AUDIT` | `oci:datasafe:audit` | Sourcetype of audit records |
| `DSIEM_HEC_SOURCETYPE_HEARTBEAT` | `oci:datasafe:forwarder` | Sourcetype of heartbeat events |
| `DSIEM_HEC_SOURCETYPE_NOTICE` | `oci:datasafe:notice` | Sourcetype of notices the forwarder generates (trail health) |
| `DSIEM_HEC_BATCH_MAX_BYTES` | `524288` | Maximum request body size (range 4096-10485760). Must stay below the HEC `max_content_length` |
| `DSIEM_HEC_TIMEOUT_SEC` | `30` | Timeout per HEC request (range 1-300) |
| `DSIEM_HEC_RETRY_MAX_SEC` | `120` | Ceiling of the retry back-off (range 1-3600) |
| `DSIEM_HEC_TLS_VERIFY` | `true` | Certificate verification. `false` is allowed but logged as a warning on every start |
| `DSIEM_HEC_CA_FILE` | - | Path to a CA bundle for the HEC certificate; takes precedence over the system store |

### Observability

| Variable | Default | Meaning |
| --- | --- | --- |
| `DSIEM_HEARTBEAT_SEC` | `300` | Interval of heartbeat event and metric publication (range 30-3600) |
| `DSIEM_METRICS_COMPARTMENT_OCID` | - | Compartment for custom metrics. Empty: no metrics, logged once at start |
| `DSIEM_METRICS_NAMESPACE` | `dsiem_forwarder` | Custom metric namespace (OCI rules: letters, digits, underscore; must not start with `oci_`) |
| `DSIEM_LOG_OCID` | - | OCI Logging custom log that receives the forwarder's own log lines in addition to stdout |
| `DSIEM_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `DSIEM_RECOUNT_EVERY_SEC` | `1800` | Interval of the late-record recount; `0` disables (logged) |
| `DSIEM_RECOUNT_MIN_AGE_SEC` | `3600` | Minimum age of a window before it is recounted |
| `DSIEM_RECOUNT_MAX_PAGES` | `25` | Page cap of one recount; reaching it makes the recount inconclusive |
| `DSIEM_RECOUNT_KEEP` | `200` | Number of window records kept in the state object for recounts |
| `DSIEM_TRAIL_CHECK_SEC` | `86400` | Interval of the audit trail health check; `0` disables (logged). First run after the first successful pass |
| `DSIEM_TRAIL_CHECK_COMPARTMENT_OCID` | `DSIEM_SOURCE_COMPARTMENT_OCID` | Compartment subtree for the trail health check |
| `DSIEM_TRAIL_ENV_MAP` | - | JSON object compartment OCID -> environment label, for trails outside the source compartment |

Validation happens before the first API call, after the log handler is set up, so a configuration error is
readable in the log. All problems are collected and reported together, then the process exits with code 2.
Validation must at least check: required values present; `DSIEM_ENVIRONMENT` in the allowed list; HEC URL or
URL secret present; HEC token or token secret present; `DSIEM_WINDOW_MIN_SEC <= DSIEM_WINDOW_INITIAL_SEC <=
DSIEM_WINDOW_MAX_SEC`; partition variables consistent with the mode (for example mode `targets` without targets is
an error, not "read everything"); OCID-shaped values start with `ocid1.`; the HEC URL scheme is `https` unless TLS
verification is disabled.

## Processing model

### Start-up

1. Configure logging (stdout, and the custom log when configured).
2. Validate configuration (exit 2 on error).
3. Create OCI clients with the chosen authentication; resolve the HEC URL and token from Vault (secret bundle
   content is base64; decode to UTF-8, strip whitespace). Failure to resolve a secret is fatal (exit 2).
4. Load the state object (see "State"). When it does not exist, determine the start position:
   `DSIEM_START_AT` if set, else the start of history if `DSIEM_START_FROM_HISTORY=true`, else the horizon.
   Log which rule applied and the resulting position.
5. Resolve the partition (see "Partitioning"). In modes other than `all`, an unresolvable partition at start is
   fatal (exit 2).
6. Log a start summary: forwarder version, worker name, stack, environment, partition mode and size, position,
   settle delay, page limit, window bounds, HEC host (never the token), metrics on/off, custom log on/off.

### The pass

Each pass:

1. Compute the horizon once.
2. If `position >= horizon`: nothing to read; wait (see "Pacing") and start over.
3. Window end = `min(position + width, horizon)`, where `width` is the current adaptive width. The end is
   **always** set - an open-ended query must never be issued (FR-2).
4. For each query group: list audit events with
   - the source compartment and `compartmentIdInSubtree=true` (required, records of child compartments are
     otherwise not returned),
   - `accessLevel=ACCESSIBLE`,
   - a filter `timeCollected ge "<position>" and timeCollected lt "<end>"`, plus the group's target filter when
     the group is not "whole compartment",
   - sort by `timeCollected` ascending, page size `DSIEM_PAGE_LIMIT`,
   - pagination through `opc-next-page` until it is absent.
   Timestamps in the filter use the form `YYYY-MM-DDTHH:MM:SS.mmmZ` (UTC, millisecond precision).
5. Records are delivered in batches while reading (see "Delivery"); memory use must not grow with the window
   size beyond one batch plus one page.
6. When every group of the window has been read to the end and every record has been accepted by the HEC or
   parked as rejected, commit: `position := end`, append a window record (start, end, raw record count returned
   by the API, partition fingerprint) to the recount list, write the state object. The partition fingerprint is
   the first 12 hex characters of the SHA-256 of the mode plus the sorted target OCIDs of all query groups (mode
   only for a group without target filter).
7. If any group could not be completed (API error, shutdown, HEC fatal), **the position must not move**. The next
   pass re-reads the same window. Duplicates are the accepted cost (at-least-once).
8. Adapt the width (next section) from the page counts of this pass.

### Adaptive window width

Cost of a pass is driven by page count, not record count (FR-1); a burst of records sharing one collection stamp
cannot be split by time (FR-3). The width is steered towards `DSIEM_WINDOW_PAGE_BUDGET` pages for the deepest
query group of the pass:

- deepest group used more pages than the budget: new width = current width x budget / pages used, rounded
  down;
- deepest group used fewer than a third of the budget: new width = current width x 2;
- otherwise unchanged;
- always clamped to `[DSIEM_WINDOW_MIN_SEC, DSIEM_WINDOW_MAX_SEC]`.

The width is process-local and starts at `DSIEM_WINDOW_INITIAL_SEC` after every start; it is not persisted.
When the width sits at the minimum and the budget is still exceeded, the forwarder logs a warning once per hour
that names the window and the page count and says that only a narrower partition can help.

### Pacing

- Position behind the horizon by more than the current width: start the next pass immediately.
- Otherwise (caught up): wait until `DSIEM_POLL_GAP_SEC` has passed since the start of the previous pass.
- Waits must be interruptible by the shutdown signal within one second.
- When behind the horizon by more than one hour, log once per whole hour of backlog: the backlog in hours and an
  estimate of the passes needed at the maximum width.

### Partitioning

Several forwarders may share one compartment subtree as long as their partitions do not overlap. Each target
database is read by at most one forwarder. Modes:

| Mode | Partition | Query groups |
| --- | --- | --- |
| `all` | Every target in the subtree | One group without target filter |
| `targets` | The OCIDs in `DSIEM_PARTITION_TARGETS` | Built from the list |
| `tag` | Targets whose partition tag equals `DSIEM_PARTITION_VALUE` | Built from the listed targets |
| `untagged` | Targets whose partition tag is absent, empty, or not in `DSIEM_PARTITION_CLAIMED` | One group without target filter while no listed target carries a claimed value; otherwise built from the listed targets |

Rules:

- Target groups are built by appending `targetId eq "<ocid>"` terms joined with ` or `, in parentheses, until
  the next term would push the whole filter (time bounds included) over `DSIEM_FILTER_MAX_CHARS`; then a new group
  starts (FR-7). A single target always forms a valid group.
- Targets are listed with the target database list call, `compartmentIdInSubtree=true`, page size
  `DSIEM_LIST_LIMIT`, all pages. A listing that fails at any page is discarded as a whole.
- **Fail closed:** if the listing fails, the previous partition stays in force; at start-up it is fatal. The
  forwarder must never fall back to a wider scope than configured, because another forwarder may already
  deliver those targets (duplicates in the SIEM).
- A partition that resolves to zero targets is valid but logged as a warning on every refresh: "owns no target,
  sends no query". No query is issued for an empty partition.
- In mode `untagged`, a target whose tag value names no claimed owner is read by this forwarder and listed by name
  in a warning (likely a typo or a removed forwarder).
- On every refresh, targets that joined or left the partition are logged by name and count.
- Mode `targets` does not need the target listing for reading; it lists targets only to report configured OCIDs
  that do not exist in the subtree (warning with the OCIDs).

### Delivery to Splunk HEC

Endpoint: `<HEC base URL>/services/collector/event`, method POST, header
`Authorization: Splunk <token>`, `Content-Type: application/json`. Body: one or more JSON event objects
concatenated without separator or separated by a newline (no JSON array).

Event envelope for an audit record:

| Envelope field | Value |
| --- | --- |
| `time` | Event time of the record (`auditEventTime`) as epoch seconds with millisecond fraction. Missing or unparseable: omit `time` (HEC then uses receive time) and count it |
| `host` | Target database name of the record (`targetName`); omitted when absent |
| `source` | `oci:datasafe:<environment label>` |
| `sourcetype` | `DSIEM_HEC_SOURCETYPE_AUDIT` |
| `index` | `DSIEM_HEC_INDEX`, only when set |
| `event` | The audit record as a JSON object with the field names of the Data Safe REST API (camelCase, e.g. `auditEventTime`, `targetId`, `timeCollected`), null fields omitted, plus `dsiem_env` (environment label) and `dsiem_forwarder` (worker name). A field of the same name delivered by Data Safe is never overwritten |

Batching: records are packed in read order into request bodies no larger than `DSIEM_HEC_BATCH_MAX_BYTES`. A single
event larger than the limit is sent alone; if the HEC rejects it with 413 or 400 it is parked as rejected.

Response handling (HEC status codes from the public HEC documentation):

| HTTP status | Meaning for the forwarder |
| --- | --- |
| 200 | Batch accepted |
| 400 (invalid data or format) | Isolate: split the batch in halves and resend each, recursively, until the offending single events are found. Every single event rejected with 400 is parked as rejected; the rest is delivered. Never retried as a whole |
| 401, 403 | Token missing, invalid or disabled: fatal, exit 3. Retrying cannot help |
| 413 | Body too large: split the batch in halves and resend; a single event that still gets 413 is parked |
| 429, 500, 502, 503, 504, connection errors, timeouts | Transient: retry the same body with exponential back-off starting at 1 s, doubling, capped at `DSIEM_HEC_RETRY_MAX_SEC`, with up to 20 % jitter, **without limit**. This is the back-pressure: reading stops while the HEC is unavailable |
| any other status | Treated like 400 (isolate and park); logged with status and the first 300 characters of the response body |

A parked (rejected) record is written to Object Storage as one JSON object
`<prefix>rejected/<UTC date>/<UTC time>-<8 hex chars>.json` with fields `rejected_at`, `hec_status`,
`hec_response` (truncated to 1000 characters) and `record`. If parking itself fails, the record is **not** dropped:
the pass fails and the window is re-read later.

### State

One JSON object per forwarder in the state bucket at `<prefix>position.json`:

| Field | Type | Meaning |
| --- | --- | --- |
| `schema` | integer | Format version, starts at `1`. An unknown higher version is fatal (exit 2) |
| `forwarder` | string | Worker name that wrote it |
| `written_at` | string | UTC timestamp of the write |
| `position` | string | Position, UTC with millisecond precision |
| `delivered_total` | integer | Records accepted by the HEC since the state was created |
| `rejected_total` | integer | Records parked as rejected since the state was created |
| `windows` | array | The last `DSIEM_RECOUNT_KEEP` committed windows: objects with `from`, `to`, `count`, `partition` (fingerprint) |

Write protocol (single-writer guarantee):

- The forwarder remembers the ETag of the object it read. Every write is conditional: `If-Match: <etag>`; the
  very first write uses `If-None-Match: *`.
- A write rejected with 412 (precondition failed) means another process wrote the object: log an error naming
  the object, stop processing **without** retrying the write, exit 4. Continuing would let two instances
  overwrite each other's position.
- A write failing for other reasons is retried with back-off (as for transient HEC errors, but limited to 10
  attempts); then the pass fails and the window is re-read later.

The state object is also edited offline by the state tool ([scripts.md](scripts.md)); the forwarder must tolerate
any valid object written by that tool.

### Late-record recount

Records can become visible in a collection window after the forwarder has read it (FR-3). The settle delay makes
this unlikely but cannot prove it. Every `DSIEM_RECOUNT_EVERY_SEC`, after a successful pass:

1. Take the newest committed window older than `DSIEM_RECOUNT_MIN_AGE_SEC` that has not been recounted in this
   process and whose partition fingerprint equals the current one (a window read with another partition is not
   comparable; skipping it is logged at DEBUG with the reason). None: result `nothing`.
2. Read it again with the same partition (records are counted, not delivered), stopping after
   `DSIEM_RECOUNT_MAX_PAGES` pages: result `inconclusive`.
3. Compare with the stored count: more now -> result `late` with the difference, logged as a warning that names
   the window and suggests a longer settle delay; fewer -> result `fewer` (retention or a target that left, not a
   loss), logged as info; equal -> `clean`.
4. Publish the difference (or 0) as metric `late_events_found`.

The recount never blocks delivery for longer than its page cap. Four `inconclusive` results in a row count as one
task error (`task=recount`). The recount does not re-deliver late records; recovering them is an operator action
with the state tool (rewind).

### Audit trail health check

Every `DSIEM_TRAIL_CHECK_SEC` (first time after the first successful pass) the forwarder lists all audit trails in
`DSIEM_TRAIL_CHECK_COMPARTMENT_OCID` with subtree and `accessLevel=ACCESSIBLE`, all pages, and sends one notice
per finding to the HEC (sourcetype `DSIEM_HEC_SOURCETYPE_NOTICE`):

| Finding | Condition | Notice field `notice` |
| --- | --- | --- |
| Free limit reached | Trail is stopped and its `lifecycleDetails` contain "free monthly limit" (case-insensitive) | `trail_free_limit_stop` |
| Never started | Trail `status` is `NOT_STARTED` and the trail is older than 24 hours (FR-8) | `trail_not_started` |
| Stopped | Trail `status` is `STOPPED` for any other reason | `trail_stopped` |

Notice payload: `notice`, `dsiem_env` (from `DSIEM_TRAIL_ENV_MAP` by trail compartment, else the forwarder's own
label when the check compartment is the source compartment, else `unknown`), `dsiem_forwarder`, `stack`,
`trailId`, `targetId`, `targetName` (looked up once per check; absent on lookup failure), `trailState` (the
trail's `status`), `trailLifecycle` (its `lifecycleState`), `trailDetails` (its `lifecycleDetails`), `trailUpdatedAt`,
`checked_at`. The HEC `time` is
`checked_at`. A notice repeats on every check while the condition holds.

A listing that returns zero trails is a failure (missing permission returns an empty list, not an error), not a
clean result: task error `task=trail_check`. Counts per finding are published as metrics and carried in the
heartbeat; before the first check they are reported as null, not 0.

### Heartbeat, metrics and logs

**Heartbeat event** every `DSIEM_HEARTBEAT_SEC` - due-ness is checked after every HEC batch, after every API
page and during waits, so a long pass never suppresses it - sent to the HEC with sourcetype
`DSIEM_HEC_SOURCETYPE_HEARTBEAT` and `time` = now. Fields: `dsiem_env`, `dsiem_forwarder`, `stack`, `version`,
`started_at`, `position`, `horizon`, `lag_sec` (horizon - position, never negative), `source_idle_sec` (now -
newest collection time ever delivered; null when none), `read_total`, `delivered_total`, `rejected_total`,
`passes`, `window_sec`, `deepest_group_pages`, `query_groups`, `partition_mode`, `partition_targets`,
`hec_retry_total`, `recount_last` (result and difference), `trails_free_limit`, `trails_not_started`,
`trails_stopped`, `task_errors` (object per task), `log_dropped`. A heartbeat that cannot be delivered is a task
error, never fatal.

**Custom metrics** (OCI Monitoring, namespace `DSIEM_METRICS_NAMESPACE`, compartment
`DSIEM_METRICS_COMPARTMENT_OCID`, dimensions `stack`, `forwarder`, and `task` where stated), published at each
heartbeat in one request:

| Metric | Unit | Meaning |
| --- | --- | --- |
| `heartbeat` | count | Always 1. Its absence is the liveness alarm |
| `lag_behind_horizon_sec` | seconds | Horizon - position. The alarm metric for "cannot keep up": 0 in steady state however quiet the source is |
| `source_idle_sec` | seconds | Display only; rises on quiet nights by design, never an alarm |
| `events_forwarded` | count | Records accepted since the last heartbeat |
| `events_rejected` | count | Records parked since the last heartbeat |
| `query_pages` | count | Pages of the deepest query group in the last pass |
| `query_groups` | count | Query groups per pass |
| `window_width_sec` | seconds | Current adaptive width |
| `hec_retry_count` | count | Transient HEC retries since the last heartbeat |
| `late_events_found` | count | Difference of the last recount (only after a recount ran) |
| `trails_free_limit`, `trails_not_started`, `trails_stopped` | count | Last trail check (only after it ran) |
| `log_records_dropped` | count | Log lines the custom-log shipper had to drop |
| `task_errors` | count | Per `task` dimension: `pass`, `partition_refresh`, `recount`, `trail_check`, `heartbeat`, `metrics`, `log_export`, `state_write`. Published as 0 for every task so alarms see a series |

A metric publication failure is logged and counted, never fatal, and never blocks delivery.

**Logs:** one JSON object per line on stdout with `ts` (UTC ISO), `level`, `msg`, `forwarder`, and optional
context fields. When `DSIEM_LOG_OCID` is set, the same lines are also sent to OCI Logging (Logging Ingestion
`PutLogs`) from a bounded in-memory queue (1000 lines) by a background sender in batches of at most 100 lines or
every 5 seconds; a full queue drops the oldest line and counts it (`log_records_dropped`). The shipper must
never block the main loop. A per-pass summary line at INFO carries window, pages per group, records read,
delivered, rejected, duration split into API time and HEC time.

### Shutdown and exit codes

- SIGTERM and SIGINT: finish the HEC request in flight, do not start new reads, do **not** commit a partially
  delivered window, flush the log shipper (max 5 s), exit 0.

| Exit code | Cause |
| --- | --- |
| 0 | Orderly shutdown |
| 2 | Configuration or start-up error (including secret resolution, unknown state schema, unresolvable partition at start) |
| 3 | HEC rejected the token (401/403) |
| 4 | State write conflict - another instance writes the same state object |
| 1 | Any other unhandled error (logged with stack trace before exit) |

Errors of a single pass (Data Safe API error after the SDK's own retries, Object Storage read error) are not
fatal: log, count `task_errors{task=pass}`, keep the position, wait `DSIEM_POLL_GAP_SEC`, retry.

### Data Safe API usage rules

- The SDK's built-in retry strategy for list calls must be bounded so that one call cannot block for more than
  `DSIEM_API_TIMEOUT_SEC` x 3 in total (FR-2); an HTTP 400 whose message asks for a smaller time window must not be
  retried at all: halve the width (not below the minimum), log a warning, and retry the pass.
- Target and trail list calls use `DSIEM_LIST_LIMIT`, never the audit page size (FR-6).
- Only read permissions are needed: `read data-safe-audit-events`, `read target-databases`,
  `read data-safe-audit-trails` (see [infrastructure.md](infrastructure.md)).

## Container image

- Base image: official `python` slim image for 3.12 or later, **pinned by digest**.
- Dependencies installed from a requirements file with a constraints file that pins every transitive version
  (reproducible build); no compiler toolchain left in the final image (multi-stage allowed).
- Build fails when the CA bundle `/etc/ssl/certs/ca-certificates.crt` is missing or empty.
- Runs as a dedicated non-root user; application files are not writable by that user.
- No shell as entrypoint; the entrypoint starts the forwarder module directly. Unbuffered output.
- Image labels: OCI annotations `org.opencontainers.image.source`, `.version`, `.licenses=Apache-2.0`.
- Builds on `linux/amd64` and `linux/arm64`.

## Future options (not part of draft 1)

- Indexer acknowledgement (`useACK`): commit only after the HEC ack endpoint confirms indexing.
- Parallel query groups within a pass.

## Acceptance criteria

Each criterion must be covered by an automated test that needs no cloud access (OCI calls replaced by fakes, HEC
by the test sink in [hec-sink.md](hec-sink.md)) unless marked *(lab)*.

1. A missing `DSIEM_ENVIRONMENT`, a label outside the allowed list, or a non-boolean value in a boolean variable
   makes the process exit with code 2 before any API call, and the log names every problem found.
2. Every audit list call carries both a lower and an upper `timeCollected` bound, `compartmentIdInSubtree=true`
   and ascending sort by `timeCollected`.
3. The upper bound of a window is never later than the horizon computed at the start of that pass.
4. The position advances only after every record of the window was accepted (200) or parked; it advances to
   exactly the window end.
5. A process killed after delivering part of a window re-reads that window after restart; no record of the
   window is missing in the sink, duplicates are allowed.
6. With the sink returning 503 for N requests, the forwarder retries the same body, does not advance the
   position meanwhile, and delivers the body once the sink returns 200; `hec_retry_count` reflects the retries.
7. With the sink returning 400 for exactly one event in a batch of 100, the other 99 are delivered, the one is
   parked in Object Storage with status and record, and the position advances.
8. A 401 or 403 from the sink ends the process with exit code 3 without advancing the position.
9. A conditional state write rejected with 412 ends the process with exit code 4; no further HEC request is sent.
10. No request body exceeds `DSIEM_HEC_BATCH_MAX_BYTES`, except a single event that alone is larger.
11. The HEC `time` equals the record's event time; `source` is `oci:datasafe:<label>`; every event carries
    `dsiem_env`; a record field named `dsiem_env` from the source is not overwritten.
12. No generated filter expression is longer than `DSIEM_FILTER_MAX_CHARS`; every partition target appears in
    exactly one query group.
13. In modes other than `all`, a failing target listing keeps the previous partition (or exits 2 at start-up)
    and never produces a query without target filter.
14. A partition with zero targets issues no audit query and logs a warning.
15. The adaptive width shrinks when the page budget is exceeded, grows when under a third of it, and stays within
    its bounds.
16. A recount that finds more records than stored publishes the difference and logs a warning naming the window;
    a recount stopped at the page cap reports `inconclusive`.
17. A trail list call that returns zero trails is reported as task error `trail_check`, not as zero findings.
18. A heartbeat is sent every `DSIEM_HEARTBEAT_SEC` while the forwarder is caught up and while it drains a backlog.
19. SIGTERM during a pass ends the process with exit code 0 within `DSIEM_HEC_TIMEOUT_SEC` + 5 seconds and leaves
    the position at the start of the interrupted window.
20. Log output on stdout is valid JSON per line and never contains the HEC token.
21. *(lab)* Against a real Data Safe target with audit load, the set of record ids delivered over 24 hours equals
    the set returned by an independent recount of the same collection-time range.
