# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.3.0] - 2026-12-30

Fixes from the repository audit of 2026-12-29 (62 findings, no release blocker).

### Upgrade notes

- **Alert function:** log-only mode needs `log_only = true` (`DSIEM_LOG_ONLY=true`). A missing, empty or
  `PLACEHOLDER` HEC URL secret is now an error: every invocation fails and the batch stays in the stream.
- **Forwarder:** a series of HEC rejections stops the pass with exit code 3 instead of parking the whole stream:
  every event of a batch rejected, or `DSIEM_HEC_REJECT_STOP` (default 50) events in a row. Nothing of that batch
  is parked and the position is not committed. Single rejected records are still parked.
- **Forwarder and alert function:** a HEC answer counts as accepted only with HTTP 200 and the body `{"code": 0}`;
  redirects are not followed. The function lets the connector retry every other answer (it accepted any 2xx
  before).
- **Tools:** `--token` is gone from `hec-smoke` and `rejected-list`; use `--token-secret`, `--token-stdin` or
  `DSIEM_HEC_TOKEN`.
- **`tf-deploy`:** `--destroy --yes` needs `--confirm-destroy <stack directory name>`.
- **Terraform:** `image_url` must carry a digest; `extra_env` refuses HEC token and URL keys;
  `forwarder_environment` is a sensitive output.

### Added

- `DSIEM_HEC_REJECT_STOP` and `DSIEM_RECOUNT_WINDOWS` (forwarder); `DSIEM_LOG_ONLY` (alert function, module input
  `log_only`).
- The forwarder catches up targets that join after the start, pauses instead of looping at the minimum window width
  and says when it starts without state.
- State: after a 412 the forwarder reads the state back and recognises its own applied write (new payload field
  `instance`).
- Alert function: 400 and 413 split the batch and drop single rejected events with an error line; 401 and 403 read
  the secrets again once (token rotation); the HEC URL must use https unless TLS verification is off.
- Terraform: optional egress NSG for the alert function, egress CIDR and port validation, dynamic group of the
  function scoped by function OCID, `connector_ocid` optional, commented `backend "oci"` block in the example.
- CI: actions pinned to commit SHAs with weekly Dependabot updates, binaries installed by `bin/ci-install-tools` and
  checked against sha256 values, one version list `tools.versions`, `scan` job with bandit and `trivy config`.
- Runtime images install from hashed `requirements.lock` files with `--require-hashes` (`make lock`); the function
  lock is exactly the runtime closure of its `constraints.txt` (no fdk test tooling in the image).
- Tools: `--ca-file`; `hec-smoke` posts through the forwarder's `HecClient`; `tools/hec-sink --partial-reject`.
- `docs/spec/README.md`: marks the clean-room specification as a frozen record (state of `573359a`) and points to
  the maintained pages.
- `docs/configuration.md` is the complete operator reference: every `DSIEM_` variable with default and range, and
  the forwarder exit codes with cause and action.
- Prerequisites in `README.md` and `CONTRIBUTING.md` (tool per make target, versions in `tools.versions`).
- Release steps in `CONTRIBUTING.md`; supported versions and a reporting fallback in `SECURITY.md`.
- `docs/operations.md`: tool authentication and IAM needs, placeholders and their origin, stopping and starting the
  container instance around `state-set`; Terraform state and secrets section.
- Tests: rejection series, state safety, `ocicloud` adapter, forwarder resilience, redaction with positive control,
  INV-4 and INV-7 over all Terraform modules, provider lock consistency, configuration reference and Splunk
  sourcetypes against the code, alert function error paths and token redaction.
- Overview diagram in `README.md` (audit pull path, event push path, Splunk, operators).
- Review lens `docs/review-lens.md`: crown jewels, invariants `INV-1` to `INV-8`, threat model and non-goals for
  the periodic repository audit.
- Pre-commit hook `.pre-commit-config.yaml`: gitleaks 8.30.1 scans the staged changes with `.gitleaks.toml` before
  every commit; `CONTRIBUTING.md` explains `pre-commit install`.
- `.gitleaks.toml` detects OCI pre-authenticated request URLs, OCIDs of every resource type, API key fingerprints
  and Oracle password literals (`IDENTIFIED BY`, SQL*Plus `define`, `user/pw@`, URL credentials, `mkstore`/`orapwd`)
  in addition to the default rules.

### Changed

- `.claude/settings.json` denies the renamed earlier code base (`oci-datasafe-siem-legacy`) instead of the
  repository's own name, and uses home-relative paths.
- The alert function (`terraform/modules/alerts`) gets its image through `source_details`
  (`source_type = "CONTAINER_IMAGE"`) instead of the `image` attribute deprecated in OCI provider 10. No deployment
  is affected: the module had not been rolled out anywhere yet.
- CI actions on the Node 24 runtime: `actions/checkout@v7`, `actions/setup-python@v7`,
  `hashicorp/setup-terraform@v4`, `gitleaks/gitleaks-action@v3` (removes the Node 20 deprecation annotations).
- Behaviour is defined by tests and `docs/`, no longer by `docs/spec/` (`CONTRIBUTING.md`).
- The HEC URL in the shared secret may be the base URL or the full event endpoint, for forwarder and function alike;
  the HEC host stays out of logs and park objects; 408 is retried like 429 and 5xx.
- `ocicloud` list, delete and the namespace lookup raise `ApiError`: forwarder exit code 2 instead of 1, tools exit
  code 3. The operator tools use the forwarder's `ObjectStore` protocol (`ToolStore` is gone); forwarder and
  `rejected-list` build one audit envelope.
- `make venv` installs the package editable without dependencies, so the operator tools are in `.venv/bin`.
- `bin/image-build` requires `VERSION`, reads the digest from the build metadata, checks its inputs in `--dry-run`
  and prints the exact command; `state-set` refuses positions inside the settle delay.
- Alert function constraints aligned with the forwarder (`oci` 2.195.0); pyproject lower bounds raised to the
  tested pins; ruff targets py311 for `functions/`; CI runner `ubuntu-24.04`.
- The tool exit code table in `docs/operations.md` is "Exit codes of the CLI tools" and links to the forwarder exit
  codes; only a plain `DSIEM_HEC_TOKEN` is logged as a warning (the documentation claimed it for `DSIEM_HEC_URL`
  too).

### Fixed

- An empty ETag no longer switches off the conditional state write silently: it is an error.
- Records of a target that joins between two target refreshes are no longer skipped.
- The alert function no longer reports success in log-only mode without a HEC, and one rejected event no longer
  blocks the whole batch.

- `make test-python` accepts an interpreter name on the `PATH` (`PYTHON=python` in CI), not only a file path.
- `make secrets` scans the history of all refs (`--log-opts=--all`), not only the checked-out branch.
- `bin/tf-deploy` no longer ends with exit code 1 after a successful run and no longer leaves the plan file behind
  (the EXIT trap read a variable local to `main`). It runs on bash 3.2 (macOS `/bin/bash`) without `--var-file`
  or `--destroy`, checks for `python3` before the plan, stops with exit code 2 when it needs a confirmation but has
  no terminal, ends with exit code 1 when the confirmation is declined, and prints the usage to stderr on errors.

### Removed

- `tools/spec-gate.py` and `tools/spec-gate-allow.txt`: they served the one clean-room check of the specification,
  which is frozen now; last content in `573359a` (`git show 573359a:tools/spec-gate.py`).
- `functions/alert-forwarder/func.yaml`: unused (the image is built with `make build-alert`), its version was never
  checked; last content in `cf75395^1` (`git show cf75395^1:functions/alert-forwarder/func.yaml`).
- Dead code in the forwarder package and unused settings fields (`log_level`, `environment_allowed`).

## [0.2.0] - 2026-12-21

### Added

- Alert path: OCI Function `functions/alert-forwarder` (Data Safe OCI Events from a stream to the HEC, sourcetypes
  `oci:datasafe:alert` and `oci:datasafe:event`, `DSIEM_` configuration with strict parsing, log-only mode, tests)
  and Terraform module `terraform/modules/alerts` (Events rules in the Data Safe subtree, stream, Service Connector,
  function application, invoke log, least-privilege IAM, tests against a mocked provider).
- Terraform module `terraform/modules/notifications`: ONS topics and Events rules by severity, no subscriptions
  unless requested; example root `terraform/examples/alerts` for both modules.
- Splunk configuration `splunk/default/props.conf` for the five sourcetypes with CIM field aliases.
- Documentation: `docs/alerts.md`, `docs/data-safe-api-findings.md` (findings F1-F10 of the Data Safe API,
  production measurements given qualitatively), origin and method in `README.md`, merge record in
  `docs/provenance.md`.
- Makefile: `build-alert`; lint and test cover all Terraform modules and examples and the function.

### Changed

- `docs/verification-2026-12.md` and `docs/run-report.md` name no lab tenancy, compartment or target and no local
  paths; phase 3 of the run report is condensed to its result.

## [0.1.0] - 2026-12-18

### Added

- Functional specification in `docs/spec/` and the specification gate (`tools/spec-gate.py`).
- Audit forwarder `dsiem_forwarder`: bounded collection-time windows with settle delay, adaptive window width by
  page budget, partition modes `all`, `targets`, `tag`, `untagged` with filters split by length, at-least-once
  delivery to Splunk HEC with batching, unlimited back-off for transient errors and isolation of rejected records,
  conditional state writes in Object Storage, late-record recount, audit trail health check, heartbeat event,
  custom metrics, JSON logs with optional OCI Logging shipper.
- HEC test sink `tools/hec-sink/` (standard library only) with fail plan, poison-record simulation and container
  image.
- Operator tools `hec-smoke`, `state-show`, `state-set`, `rejected-list`, `recount`, `sink-compare`,
  `trail-report`; Bash wrappers `tf-deploy` and `image-build`.
- Terraform module `terraform/modules/forwarder` (no network creation) with example root module and tests against a
  mocked provider.
- Container image of the forwarder (base image pinned by digest, binary wheels only, non-root).
- Makefile (`lint`, `test`, `build`, `secrets`), GitHub Actions workflow, documentation in `docs/`.
