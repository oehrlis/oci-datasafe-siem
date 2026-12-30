# Architecture

The forwarder is one Python process per partition, running on an OCI Container Instance. It reads Data Safe
audit records, delivers them to Splunk HEC and keeps its position in Object Storage. This page explains how the
code is organised; every variable and exit code is in [configuration.md](configuration.md). The clean-room
specification in [spec/](spec/README.md) is a frozen record and no longer maintained.

```mermaid
flowchart LR
    DS[Data Safe API<br/>ListAuditEvents] -->|bounded windows| FWD[dsiem_forwarder]
    FWD -->|HEC event endpoint| HEC[Splunk HEC]
    FWD -->|position.json, If-Match| OS[(Object Storage<br/>state bucket)]
    FWD -->|rejected records| OS
    FWD -->|PostMetricData| MON[OCI Monitoring] --> AL[Alarms] --> ONS[Notifications]
    FWD -->|PutLogs| LOG[OCI Logging]
    V[OCI Vault] -->|HEC URL, token| FWD
```

## Processing in one pass

1. Horizon = now - settle delay (once per pass). Window = `[position, min(position + width, horizon))`.
2. For every query group: list audit events with both `timeCollected` bounds, subtree, ascending sort, all pages.
3. Records are wrapped into HEC envelopes and packed into request bodies up to the size limit while reading.
4. Only when every record is accepted (200) or parked as rejected, the state object is written conditionally
   with the window end as new position. Any failure leaves the position where it was: the window is read again
   (at-least-once, duplicates possible and bounded by the window).
5. The width follows the page count of the deepest group: shrink above the budget, double below a third of it.

## Modules

| Module | Responsibility |
| --- | --- |
| `settings.py` | `DSIEM_*` variables, strict validation, all problems reported together |
| `cloud.py` | Small interfaces for Data Safe, Object Storage, Monitoring, Logging, Vault |
| `ocicloud.py` | Their implementation with the OCI SDK, authentication order, bounded retries |
| `reading.py` | Filter construction, page iteration, adaptive width |
| `partition.py` | Partition modes, tag lookup, query groups split by filter length, fingerprint |
| `hec.py` | HEC client, batching, retry with back-off, isolation of rejected events |
| `state.py` | State object format, conditional writes, names of parked records |
| `checks.py` | Late-record recount and trail classification |
| `forwarder.py` | The loop: start-up, passes, commit, recount, trail check, heartbeat, metrics |
| `jsonlog.py` | JSON log lines, secret redaction, bounded OCI Logging shipper |
| `__main__.py` | Entry point, signal handling, exit codes |

The forwarder talks to OCI only through the interfaces in `cloud.py`. Tests replace them with in-memory fakes and
use the HEC sink in-process, so every acceptance criterion except the lab run is tested without cloud access.

## Safety properties

| Property | Mechanism |
| --- | --- |
| No skipped record within the settle delay | Position moves only after full delivery; window ends at the horizon |
| No open-ended query | Every filter carries `ge` and `lt` bounds (FR-2) |
| One writer per state object | `If-None-Match: *` on create, `If-Match: <etag>` afterwards; 412 stops the process (exit 4) |
| No wider scope than configured | A failed target listing keeps the previous partition or stops at start-up |
| A poison record does not block delivery | Batch halving until single events; rejected events parked in Object Storage |
| HEC outage | Unlimited back-off; reading pauses (back-pressure); heartbeat and metrics keep reporting |
| Late records | Periodic recount of closed windows, metric `late_events_found`, rewind with `state-set` |

## Exit codes

| Code | Cause |
| --- | --- |
| 0 | Orderly shutdown (SIGTERM, SIGINT) |
| 1 | Unhandled error |
| 2 | Configuration or start-up error |
| 3 | HEC refuses delivery: token rejected, or a whole batch or `DSIEM_HEC_REJECT_STOP` records in a row rejected (position kept) |
| 4 | State write conflict |

The container instance restarts the process (`restart policy ALWAYS`); exit codes 2-4 need an operator.

## Alert path

Data Safe alerts and control-plane events are not read by the forwarder: they arrive as OCI Events and take a
separate, event-driven path (Events rules, stream, Service Connector, function). See [alerts.md](alerts.md).

## Terraform modules

### Dedicated forwarder compartment

The dynamic group of the forwarder matches every container instance in `forwarder_compartment_ocid`
(`resource.type = 'computecontainerinstance'` and the compartment). Dynamic-group matching rules accept defined tags
but not freeform tags, and a narrowing by container instance OCID would break on every image update, which replaces
the instance. The module therefore relies on a **dedicated compartment**: run nothing but the forwarder container
instances in `forwarder_compartment_ocid`. Any other container instance there would inherit read access to the HEC
token secret, `manage objects` in the state bucket and read access to the audit records.

The alert path does not have this limit: its dynamic group matches the function by OCID (see
[alerts.md](alerts.md)).

### Module outputs

The outputs are the API of the modules for calling root modules; not every output is used by the examples.

| Module | Output | Use |
| --- | --- | --- |
| `forwarder` | `region`, `container_instance_ids`, `state_bucket` | Input to the helper tools (`--region`, `--bucket`) and to checks |
| `forwarder` | `log_ids` | Custom log per forwarder key, for log routing (Service Connector to a SIEM or archive) |
| `forwarder` | `alarm_ids` | Alarm per `<key>-<check>`, for subscriptions or dashboards managed elsewhere |
| `forwarder` | `dynamic_group_name` | For additional policies managed outside the module |
| `forwarder` | `forwarder_environment` | Sensitive: environment of each instance (secret OCIDs only) |
| `alerts` | `stream_ocid`, `function_ocid`, `connector_ocid` | Checks; `connector_ocid` is the input of the second apply |
| `alerts` | `event_rule_ocids`, `policy_statements`, `function_config` | Rules and IAM managed elsewhere (`create_iam = false`) |
| `notifications` | `topic_ocids`, `event_rule_ocids` | Subscriptions and rules managed outside the module |
| all | `display_names` | Naming convention check in the module tests |
