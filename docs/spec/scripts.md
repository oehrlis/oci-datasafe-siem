# Helper tools - functional specification

Status: draft 1, 2026-12-18. Describes **what** each helper must do, not how. The previous code base had a larger
set of measurement and reporting scripts; only the tools a user of this repository needs are specified here.
Everything else (load measurements, spreadsheet reports) is dropped.

Common rules for all tools:

- Python 3.12 or later for anything that talks to OCI (OCI Python SDK); Bash only for thin wrappers, with the
  OraDBA header, `set -euo pipefail`, `--help`, and a `--dry-run` for every tool that changes something.
- One entry point per tool under `bin/` or as `make` targets; consistent options: `--profile`, `--region`,
  `--auth {config,instance,resource}`, `--json` for machine-readable output.
- A tool that skips or filters something says so with the count and the reason; a tool that reads a verdict
  from a file fails when the file is missing or empty.
- Exit codes: 0 success, 1 check failed (finding), 2 usage or configuration error, 3 runtime error.

## Tools

| Tool | Purpose | Inputs | Output | Changes state |
| --- | --- | --- | --- | --- |
| `hec-smoke` | Check that a HEC endpoint is reachable and accepts the token: health endpoint, then one test event with a unique marker | URL, token (or secret OCIDs), index, sourcetype, `--insecure` | Status per step, the marker to search for in Splunk | Sends one test event |
| `state-show` | Print a forwarder's state object: position, age of the position, totals, last windows, ETag, object version | Bucket, prefix, namespace | Table or JSON | No |
| `state-set` | Move a forwarder's position (rewind to re-deliver, or skip a gap). Refuses while the forwarder's heartbeat is younger than a threshold unless `--force`; writes conditionally on the ETag it read; prints old and new position | Bucket, prefix, new position (ISO or relative like `-6h`), `--dry-run` | Old/new position, the new ETag | Yes |
| `rejected-list` | List and optionally re-send parked records to the HEC; re-sent objects are moved to `rejected/resent/` | Bucket, prefix, date range, `--resend`, `--dry-run` | Counts per HEC status | Yes with `--resend` |
| `recount` | Independent completeness check: for a collection-time range, count records per target through the Data Safe API (bounded windows, same filter rules as the forwarder) and compare with the windows stored in the state object, or with the record ids in a sink JSONL file | Compartment, range, state object or JSONL file | Per window: API count, delivered count, difference; exit 1 when any record is missing | No |
| `sink-compare` | Compare two sink output files (old and new forwarder, lab equivalence run): number of events, set of record ids, per-target counts, field names per event, events only on one side, duplicates per side | Two JSONL files (local or Object Storage) | Report in Markdown and JSON; exit 1 when the id sets differ | No |
| `trail-report` | List audit trails in a compartment subtree with `status`, `lifecycleState` and `lifecycleDetails`, flagging free-limit stops, never-started and stopped trails | Compartment | Table or JSON | No |
| `tf-deploy` | Wrapper for `terraform init/plan/apply` of the forwarder module with a plan file, summary of resource counts, and an explicit confirmation before apply | Stack directory, var file | Plan summary | Yes (apply) |
| `image-build` | Build and push the forwarder image (and the sink image) for amd64 and arm64, print the digest to use in Terraform | Registry, repository, tag | Digest | Pushes image |

## Acceptance criteria

1. `state-set --dry-run` prints old and new position and writes nothing; without `--dry-run` it writes with
   `If-Match` and fails cleanly on 412.
2. `state-set` refuses while a heartbeat younger than the threshold exists, unless `--force`.
3. `recount` exits 1 when the stored or delivered count is lower than the API count for any window.
4. `sink-compare` reports identical files as equal (exit 0) and reports a single missing id by value (exit 1).
5. Every tool prints usage with `--help` and exits 2 on an unknown option.
