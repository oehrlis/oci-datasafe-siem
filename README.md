# oci-datasafe-siem

Oracle Data Safe collects the audit trails of your databases, but it does not send them to a SIEM. This repository
closes that gap for Splunk:

- **Audit records:** a small, long-running forwarder on an OCI Container Instance reads audit records through the
  public Data Safe API in bounded collection-time windows and delivers them at least once to a Splunk HTTP Event
  Collector (HEC), with its own heartbeat, metrics and alarms.
- **Alerts and control-plane events:** Data Safe alerts, assessment drift and changes such as a stopped audit trail
  arrive as OCI Events and reach the HEC through Streaming, a Service Connector and a small function. A second
  module routes them by severity to ONS topics for people.

```mermaid
flowchart LR
    subgraph DB["Oracle databases"]
        T1[("Targets<br/>ADB, DB system,<br/>ExaCC, on-premises")]
    end
    subgraph OCI["OCI tenancy"]
        DS["Oracle Data Safe<br/>audit trails, alerts"]
        subgraph FWD["Audit records (pull)"]
            F["Forwarder<br/>Container Instance<br/>src/dsiem_forwarder"]
            ST[("State bucket<br/>position per partition")]
        end
        subgraph ALR["Alerts and events (push)"]
            EV["Events rules"] --> SR["Stream"] --> SC["Service Connector"] --> FN["Function<br/>alert-forwarder"]
            EV --> ONS["ONS topics<br/>by severity"]
        end
        MON["Metrics, alarms,<br/>logs"]
    end
    SPL["Splunk HEC<br/>oci:datasafe:*"]
    OPS(["Operators"])

    T1 -- "unified audit" --> DS
    DS -- "ListAuditEvents<br/>bounded windows" --> F
    F <--> ST
    F -- "audit, heartbeat,<br/>notices" --> SPL
    DS -- "OCI Events" --> EV
    FN -- "alert, event" --> SPL
    F --> MON --> OPS
    ONS --> OPS
```

Status: **0.2.0, first public version.** Tested against in-memory fakes and the HEC test sink, and in a lab tenancy
against the previous implementation (see below). Not yet run for weeks in production in this form.

## Origin and method

The forwarder was written by a **clean-room method**. An earlier, non-public implementation with the same purpose
exists. To make this code demonstrably independent of it, one session read the earlier code and wrote a functional
specification only ([docs/spec/](docs/spec/)); a gate checked the specification for names from the earlier code; a
second session that never had access to the earlier code built this repository from the specification and public
Oracle and Splunk documentation. A lab run then compared both implementations against the same Data Safe target:
the new forwarder delivered every record the earlier one delivered, plus records the earlier one missed.

- Method and record: [docs/provenance.md](docs/provenance.md)
- Lab comparison: [docs/verification-2026-12.md](docs/verification-2026-12.md)
- What the Data Safe API taught us: [docs/data-safe-api-findings.md](docs/data-safe-api-findings.md)

The alert function, the Splunk configuration and the notification rules come from the author's own earlier work
and were brought to the conventions of this repository.

## What is in this repository

| Path | Content |
| --- | --- |
| `src/dsiem_forwarder/` | The audit forwarder (Python 3.12, OCI SDK, `requests`) |
| `src/dsiem_tools/` | Operator tools: `hec-smoke`, `state-show`, `state-set`, `rejected-list`, `recount`, `sink-compare`, `trail-report` |
| `functions/alert-forwarder/` | OCI Function: Data Safe events from a stream to the HEC |
| `bin/` | Bash wrappers: `tf-deploy` (Terraform), `image-build` (multi-arch images) |
| `tools/hec-sink/` | Deterministic HEC stand-in for tests, CI and lab comparison runs |
| `terraform/modules/forwarder/` | Container instances, NSG, IAM, state bucket, secrets, logs, alarms |
| `terraform/modules/alerts/` | Events rules, stream, Service Connector, function, IAM |
| `terraform/modules/notifications/` | ONS topics and Events rules by severity |
| `terraform/examples/` | Example root modules for the forwarder and the alert path |
| `splunk/` | Sourcetypes and CIM aliases for a Splunk app |
| `docs/` | Architecture, configuration, operations, alert path, findings; `docs/spec/` is the frozen clean-room specification |
| `tests/` | Unit and acceptance tests; acceptance tests carry the criterion numbers of the clean-room specification |

## Quick start (local, no cloud)

```bash
make venv
make lint test build
```

Run the sink and send a test event:

```bash
python3 tools/hec-sink/hecsink.py --token 00000000-0000-0000-0000-000000000000 --out /tmp/events.jsonl &
DSIEM_HEC_TOKEN=00000000-0000-0000-0000-000000000000 \
  .venv/bin/python -m dsiem_tools.hec_smoke --url http://127.0.0.1:8088 --insecure
```

## Deployment in short

1. Build and push the image: `bin/image-build --registry zrh.ocir.io/<namespace>` - note the digest.
2. Create two Vault secrets with the HEC URL and token (or let the module create them).
3. Copy `terraform/examples/forwarder/terraform.tfvars.example` to `terraform.tfvars`, fill in OCIDs and the
   image digest.
4. `bin/tf-deploy --stack terraform/examples/forwarder --var-file terraform/examples/forwarder/terraform.tfvars`
5. Check the first heartbeat (sourcetype `oci:datasafe:forwarder`) and `state-show`.
6. Optional: the alert path and notifications, see [docs/alerts.md](docs/alerts.md).

Details: [docs/operations.md](docs/operations.md), [docs/configuration.md](docs/configuration.md),
[docs/architecture.md](docs/architecture.md), [splunk/README.md](splunk/README.md).

## License

Apache License 2.0, see [LICENSE](LICENSE).
