# alert-forwarder

OCI Function that forwards Data Safe OCI Events (alerts, assessment drift, control-plane changes) from a stream to a
Splunk HEC. Deployed by `terraform/modules/alerts`; configuration, IAM and checks are described in
[docs/alerts.md](../../docs/alerts.md).

| File | Purpose |
| --- | --- |
| `func.py` | The function: decode the Service Connector batch, enrich, post to the HEC |
| `Dockerfile` | Image, base images pinned by digest, packages installed with `--require-hashes` |
| `requirements.txt`, `constraints.txt` | Direct dependencies and the pinned closure from the built image |
| `requirements.lock` | `constraints.txt` with hashes, installed with `--no-deps`; generated with `make lock` (not by hand) |

Tests: `tests/test_alert_forwarder.py` (offline, no OCI SDK calls). Image: `make build-alert`.
