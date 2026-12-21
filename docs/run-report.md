# Clean-room run report

## Phase 1 - specification (2026-12-18)

Role: specifying session. It read the previous code base; the implementing session will not.

### Done

- Repository created (`git init -b main`, no remote): `README.md`, `LICENSE` (Apache-2.0), `.gitignore`,
  `.markdownlint.json`, `docs/spec/`, `tools/`.
- `.claude/settings.json` with deny rules for the previous code base (Read, Edit, and Bash commands naming its
  path). Checked with a separate headless session in this directory, permission mode `bypassPermissions`: the
  Read tool and two Bash commands (`head` on the absolute path, `cat` on the relative path) were all denied.
- Specification in `docs/spec/`: `worker.md` (forwarder behaviour, configuration, state, delivery, observability,
  21 acceptance criteria), `infrastructure.md`, `hec-sink.md`, `scripts.md`, `requirements-from-findings.md`
  (FR-1 to FR-10), `sources.md`, `decisions.md`.
- Gate `tools/spec-gate.py` with allow list `tools/spec-gate-allow.txt` (42 entries, each with its source).
  Result in `docs/spec/gate-report.md`: 66 reference files, 1469 names checked, 0 name hits, 0 forbidden-term
  hits, 0 OCIDs, 0 code blocks - `RESULT: PASS`.
- Gate negative test: a copy of `worker.md` with seven planted items (five old names, one old string value,
  one forbidden term) was reported with all seven hits and `RESULT: FAIL`.
- `markdownlint` clean on all Markdown files; `ruff check` clean on the gate script.

### How the gate was run

The forbidden-term list sits outside this repository (a local file with 17 terms) and is
not reproduced here. The reference paths are passed as arguments:
`tools/spec-gate.py --reference <old>/src --reference <old>/scripts --terms-file <terms>`.

### Assumptions and limits

- The gate cannot match plain dictionary words from the old code (653 names such as "record" or "page") against
  English prose; it checks compound names and non-dictionary words. The specification describes behaviour, so
  shared ordinary words are expected.
- The specification keeps behaviour that is a result of the public API (bounded windows, settle delay, recount,
  conditional writes, fail-closed scope). That is the intended content of a clean-room specification, not a copy.
- Design deliberately differs from the previous code in several places (`decisions.md`): commit per window
  instead of per-target marks, filter split by length, camelCase event fields, new sourcetypes, `DSIEM_` prefix,
  no network stack, a broader trail health check.
- Source URLs were checked for HTTP 200 on 2026-12-18; API operations are named next to the explorer base URL.

### Open points for the owner

- Read `docs/spec/decisions.md` (11 session decisions, all reversible).
- The Splunk app needs stanzas for the new sourcetypes when it is carried over (decision 4).
- The Bash deny patterns also block harmless commands whose text contains the bare name `oci-datasafe-siem`
  followed by a space, quote or end of line. Commands with `oci-datasafe-siem-v2` are not affected.

## Phase 2 - build (2026-12-18)

Role: implementing session. Sources: `docs/spec/` and public documentation only; the earlier code base was not
read, searched or referenced.

### Built

- Repository standard: `Makefile` (`lint`, `test`, `build`, `secrets`, `help`), `VERSION` 0.1.0, `CHANGELOG.md`,
  `CONTRIBUTING.md`, `SECURITY.md`, `README.md`, `docs/` (architecture, configuration, operations, provenance),
  GitHub Actions workflow (`lint`, `test`, `build`, gitleaks), `.gitleaks.toml`.
- `tools/hec-sink/`: HEC test sink (standard library only), container image, tests for criteria 1-6.
- `src/dsiem_forwarder/`: audit forwarder, `Containerfile` (base image by digest, constraints for every
  transitive dependency, binary wheels only, non-root, no shell entrypoint).
- `terraform/modules/forwarder/` with example root and lock files; `terraform test` with a mocked provider.
- Tools `hec-smoke`, `state-show`, `state-set`, `rejected-list`, `recount`, `sink-compare`, `trail-report`
  (Python) and `bin/tf-deploy`, `bin/image-build` (Bash, OraDBA header).
- 19 build assumptions recorded in `docs/spec/decisions.md`, section "Build assumptions".

### Verification

| Check | Result |
| --- | --- |
| `make lint` (ruff, ruff format, shellcheck, shfmt, markdownlint, terraform fmt/validate, tflint 0.66.0, hadolint, version check) | pass |
| `make test`: pytest | 95 passed |
| `make test`: `terraform test` (mocked provider) | 5 passed |
| `make build`: forwarder and sink images, local arm64 | built |
| Forwarder image cross-built for `linux/amd64` | built |
| Forwarder image runs as uid 10001; missing configuration exits 2 with all problems listed | checked |
| `gitleaks dir` on the tree | no leaks |

Acceptance criteria with a test (number in the test name): worker 1-20, sink 1-6, tools 1-5, infrastructure 1-4.
Not testable without a cloud: worker 21 and infrastructure 5 (lab), and the part of infrastructure 1 that runs
`terraform plan` against a real empty compartment.

### Limits and open points

- No cloud access in this phase: the OCI SDK calls (`ocicloud.py`) are covered by unit tests with mocks and by the
  lab run of phase 3, not by a live call.
- The multi-arch push (`bin/image-build`) was not run (no registry login, no push by mandate); only local builds.
- The Splunk app and the alert function pipeline were not part of this phase; they were carried over afterwards (see `CHANGELOG.md`).

BUILD: PASS

## Phase 3 - lab equivalence (2026-12-18)

**Equivalence: established on the delivered set.** Details: [verification-2026-12.md](verification-2026-12.md).

- Lab tenancy of the owner only, never a customer tenancy; one Autonomous Database target. The first two attempts
  stopped in the pre-check: the lab had almost no audit load, and a credential for the load user was not
  available in the unattended run. Nothing was deployed in either attempt.
- Third attempt: a scripted burst load (500 / 2000 / 5000 statements, 7500 expected records, each with a unique
  key) against the target, both workers as local containers, each with its own `tools/hec-sink` and its own state,
  about 85 minutes. Data Safe delivered all 7500 records.
- New forwarder: 7500 of 7500 burst keys, 0 duplicates. Old worker: 6909 of 7500 - the 591 missing records became
  visible late within the same collection second (FR-3), which the recount design of the new forwarder covers.
  Every event id of the old sink is in the new sink.
- Field mapping complete, 0 value mismatches in the common events. Only-old: `eventType`, `db_env`; only-new:
  `dsiem_env`, `dsiem_forwarder`. Envelope `time` identical.
- Lag from the last statement to the sink: new 211-224 s on all bursts; old 220-475 s, growing with burst size.
- Teardown confirmed: load user and audit policy dropped, local credentials deleted.
- Not covered: restart, HEC outage, several targets, 24 h duration, container-instance deployment, real Splunk.

VERIFY: PASS
