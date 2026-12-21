# alert-forwarder

OCI Function that forwards Data Safe OCI Events (alerts, assessment drift, control-plane changes) from a stream to a
Splunk HEC. Deployed by `terraform/modules/alerts`; configuration, IAM and checks are described in
[docs/alerts.md](../../docs/alerts.md).

| File | Purpose |
| --- | --- |
| `func.py` | The function: decode the Service Connector batch, enrich, post to the HEC |
| `func.yaml` | fn CLI metadata (role name only, no region or environment) |
| `Dockerfile` | Image, base images pinned by digest |
| `requirements.txt`, `constraints.txt` | Direct dependencies and the pinned closure from the built image |

Tests: `tests/test_alert_forwarder.py` (offline, no OCI SDK calls). Image: `make build-alert`.
