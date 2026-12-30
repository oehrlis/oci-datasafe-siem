# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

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

### Fixed

- `make test-python` accepts an interpreter name on the `PATH` (`PYTHON=python` in CI), not only a file path.
- `make secrets` scans the history of all refs (`--log-opts=--all`), not only the checked-out branch.
- `bin/tf-deploy` no longer ends with exit code 1 after a successful run and no longer leaves the plan file behind
  (the EXIT trap read a variable local to `main`). It runs on bash 3.2 (macOS `/bin/bash`) without `--var-file`
  or `--destroy`, checks for `python3` before the plan, stops with exit code 2 when it needs a confirmation but has
  no terminal, ends with exit code 1 when the confirmation is declined, and prints the usage to stderr on errors.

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
