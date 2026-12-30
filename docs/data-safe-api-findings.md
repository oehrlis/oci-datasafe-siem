# Oracle Data Safe API - findings from continuous SIEM delivery

Discussion paper for Oracle Data Safe product management. Generic: no customer identifiers. Source: a production
installation with several hundred Data Safe targets (CDB roots and PDBs), millions of audit records per day with
hourly peaks well above the average, forwarded to Splunk HEC by a custom forwarder on an OCI Container Instance
(Python OCI SDK, `ListAuditEvents`). The forwarder of this repository ([src/dsiem_forwarder/](../src/dsiem_forwarder/))
is a clean-room reimplementation that carries the workarounds below as requirements.

**Measurements from the production installation are given qualitatively** (orders of magnitude, rounded factors).
Mechanisms, API names, HTTP status codes and limits from the public Oracle documentation are stated as observed.
Numbers from the own lab verification ([verification-2026-12.md](verification-2026-12.md)) are quoted as such.
Parameter names of the analytics call (`group_by`, `summary_field`, `time_started`) are those of the Python SDK;
audit record fields are named as in the Data Safe REST API (`auditEventTime`, `timeCollected`, `targetId`).

Each finding: what we saw, the evidence, what it costs an integrator, how we work around it, and what we would ask
for.

## Summary

<!-- markdownlint-disable MD013 MD060 -->
| ID | Finding | Impact | Ask |
| --- | --- | --- | --- |
| F1 | Cost of `ListAuditEvents` is per page, not per record | page size is the main throughput lever | document it; allow larger pages or a bulk export |
| F2 | Unbounded time window over a broad scope fails with HTTP 400 - after long SDK retries | silent standstill; the backlog grows by itself | fail fast; document the limit; return a continuation instead |
| F3 | `timeCollected` is a batch stamp, and records become visible late | uneven windows; needs settle time plus look-back to avoid silent loss | document visibility latency - when is a window final? |
| F4 | Analytics filtered by event time is very slow | event time is what security analysis needs | index the event time |
| F5 | `ListAuditEventAnalytics` without `group_by` does not return a record count | wrong numbers in capacity and completeness checks | fix or document; relax `group_by` rules |
| F6 | Inconsistent page limits across Data Safe list operations | latent HTTP 400 when one constant is shared | align limits or document per operation |
| F7 | Long SCIM filters hit HTTP 431, earlier under resource principal | target-scoped queries need splitting | a target-id list parameter or a POST search |
| F8 | Audit trail state is split over two fields; trails can stay `NOT_STARTED` unnoticed | "collecting" misread, missing collection invisible | one effective state; event or console warning for never-started trails |
| F9 | Event rules only match their own compartment subtree - no warning | rule `ACTIVE`, zero matches forever | warn on rules that cannot match; document for Data Safe events |
| F10 | No native push of audit records | every customer builds and operates a poller | native export to OCI Streaming or Logging |
<!-- markdownlint-restore -->

## Cost is per page, not per record (F1)

- **Observed:** the same set of records, read with four different page sizes (500 to 5000), cost a constant time
  per page, independent of page depth and of page size.
- **Evidence (one variable changed, everything else held fixed):** a flat model of a few seconds per page fits all
  four page sizes within a few percent. Throughput with `limit=5000` was about twice that with `limit=2000`. In
  production the forwarder spent the overwhelming part of its time waiting on `ListAuditEvents`.
- **Impact:** page size, not window width or record count, decides throughput. Nothing in the documentation says
  so; an earlier depth-based model we derived from production runs was wrong.
- **Workaround:** page size configurable up to the API maximum (`DSIEM_PAGE_LIMIT`, up to 5000); one query per
  pass over the whole compartment subtree instead of per-target queries where the partition allows it; the window
  width is steered by a page budget (`DSIEM_WINDOW_PAGE_BUDGET`), and pages per pass are a metric (`query_pages`).
- **Ask:** document the cost model and the maximum `limit`; consider larger pages or a bulk/export endpoint for
  high-volume readers.

## Unbounded windows fail with HTTP 400 after long retries (F2)

- **Observed:** a query from the read position with no upper `timeCollected` bound, over a production-size scope,
  is rejected with `400 InvalidParameter` "taking longer time to process. Retry with smaller time window" - but
  only after the SDK retry strategy has spent **more than two hours**.
- **Impact:** the read position does not move, so the next pass asks for an even wider window and fails again. In
  our case this stalled delivery for almost a week before it was diagnosed.
- **Workaround:** every query carries both `timeCollected` bounds; hard upper bound of the window width
  (`DSIEM_WINDOW_MAX_SEC`, default 300 s); SDK retries bounded per call (`DSIEM_API_TIMEOUT_SEC`); an HTTP 400 that
  asks for a smaller window halves the width instead of being retried; the position advances to the window end
  only after delivery.
- **Ask:** fail fast instead of after retries; document the limit (time span, scope size, or cost); ideally return
  a continuation token rather than an error.

## timeCollected is a batch stamp, and records become visible late (F3)

- **Observed:** records arrive in collection batches. Of several consecutive one-minute windows, most were empty
  and a few held very large batches. Records can also become visible in a `timeCollected` window after a reader has
  passed it.
- **Evidence (own lab, [verification-2026-12.md](verification-2026-12.md)):** three bursts of 500, 2000 and 5000
  statements against one target. A reader that moved on after a window had been read missed 591 of 7500 records;
  they had been collected in the same second as records it did deliver and became visible later. The forwarder of
  this repository delivered all 7500.
- **Impact:** narrowing windows does not smooth the load; and a reader that never looks back can lose records
  silently.
- **Workaround:** settle delay before reading (`DSIEM_SETTLE_DELAY_SEC`, default 180 s; windows end at the horizon
  `now - settle delay`), plus a periodic recount of closed windows that reports late records as metric
  `late_events_found` and in the log; an operator rewinds the position with `state-set`. In the production
  installation the recounts over several days found no late record.
- **Ask:** document when a `timeCollected` window is final (visibility latency), or expose a monotonic ingestion
  sequence.

## Analytics by event time is very slow (F4)

- **Observed:** `ListAuditEventAnalytics` grouped by `targetName` for one hour returns in tens of seconds when
  filtered by `timeCollected`; with `time_started`/`time_ended` (event time) the same hour ran into the client
  timeout after several minutes, and a one-day query by event time did not return in any reasonable time.
- **Impact:** the time that matters for security analysis - when the event happened in the database - is the one
  that cannot be counted in practice. Reconciliation with a SIEM, which indexes by event time, has to fall back to
  the SIEM's own counts.
- **Workaround:** no completeness check relies on event-time analytics; the `recount` tool works on collection-time
  ranges.
- **Ask:** index event time for analytics; or allow `groupBy` on an event-time bucket (hour/day).

## The ungrouped analytics total is not a record count (F5)

- **Observed (one 5-minute window by `timeCollected`):** `ListAuditEventAnalytics` without `group_by` returned
  about 1.5 times the number of records `ListAuditEvents` returned for the same window; grouped by `targetName` the
  sum matched the record count closely.
- **Further constraints:** `group_by` and `summary_field` must be the same field (else HTTP 400 "Summary field and
  group by should be same"); two `group_by` fields (`targetName` + `auditEventTime`) are rejected with "Invalid
  query"; `dimensions.target_name` is returned as a one-element list.
- **Impact:** capacity and completeness numbers taken from the obvious call are wrong by about 50 %.
- **Workaround:** no count is taken from the ungrouped analytics call; counts come from listing records.
- **Ask:** fix or document the ungrouped total; allow time-bucketed grouping.

## Inconsistent page limits (F6)

- **Observed:** `ListAuditEvents` accepts `limit=5000`; `ListTargetDatabases` rejects 2000 with HTTP 400 (maximum
  1000).
- **Impact:** we shared one page-size constant; raising it broke target enumeration. The exception was caught and
  logged, and a maintenance task failed silently for more than a week.
- **Workaround:** separate, individually bounded page sizes: `DSIEM_PAGE_LIMIT` for audit events,
  `DSIEM_LIST_LIMIT` (up to 1000) for target and audit trail listings; a failing listing is an error, never a
  silently shorter list.
- **Ask:** align the limits or state them per operation in the API reference.

## Long SCIM filters hit HTTP 431 (F7)

- **Observed:** an `OR` chain of `targetId eq "..."` works up to a few thousand characters and fails with HTTP 431
  when it grows several times longer. Inside a container with resource principal auth, filters fail that work from
  a workstation - the signed request carries a token header of several kilobytes, and the limit applies to request
  line plus headers.
- **Impact:** target-scoped reading has to be split into many queries, multiplying page cost (F1).
- **Workaround:** target filters are split by **character length**, not by target count, with a conservative
  configurable maximum (`DSIEM_FILTER_MAX_CHARS`, default 3000); every target lands in exactly one query group.
- **Ask:** a target-id list parameter or a POST search endpoint; document the size limit.

## Audit trail state and trails that never start (F8)

- **Observed:** a trail has `lifecycleState` (`ACTIVE`, `NEEDS_ATTENTION`, ...) and a separate `status`
  (`NOT_STARTED`, `COLLECTING`, `IDLE`, `STOPPED`, ...). `COLLECTING` appears only in `status`. In one inventory
  nearly all `NOT_STARTED` trails had been created during onboarding months earlier and never started - all target
  databases `ACTIVE`.
- **Impact:** tooling that reads only `lifecycleState` reports trails as healthy that collect nothing; missing
  collection is invisible.
- **Workaround:** the forwarder's trail health check evaluates `status` and `lifecycleDetails` and sends a notice
  (sourcetype `oci:datasafe:notice`) per finding: `trail_not_started`, `trail_stopped`, and
  `trail_free_limit_stop` for a trail stopped at the free monthly limit. An empty trail list counts as a
  permission failure, not as zero findings. The `trail-report` tool lists the same for an operator.
- **Ask:** one effective state in the API and console; an event or warning for trails that remain `NOT_STARTED`.

## Event rules and compartment scope (F9)

- **Observed:** an OCI Events rule only matches events of its own compartment and its children. With Data Safe
  targets in a sibling compartment, the rule is `ACTIVE`, `is-enabled`, and matches nothing - no error, no warning.
  The only proof is the `RuleMatches` metric.
- **Also:** `generateauditalert` is the only event type that represents a security finding; trail stop/start/resume
  are operational but needed in the SIEM to close a "trail stopped" incident.
- **Workaround:** out of scope for the forwarder. The alert path (Events, Streaming, Service Connector, Function,
  HEC) places its rule in the Data Safe root compartment or an ancestor and exposes the rule-match metric.
- **Ask:** document the scope rule for Data Safe events; warn when a rule's compartment cannot see the service it
  filters on.

## No native push export (F10)

- **Today:** every customer who wants Data Safe audit data in a SIEM builds and operates a poller - position
  handling, settle time, look-back, retries, alarms, its own monitoring.
- **Ask:** a native, at-least-once export of audit records to OCI Streaming or OCI Logging (with a Service
  Connector to the SIEM), carrying event time and a stable record id. That would make the custom forwarder
  unnecessary. Until then the forwarder keeps the Data Safe record `id` in every event, so a future native export
  can be reconciled against it.

## Sources and implementation

The measurements behind F1-F10 come from a production installation and are not published; this paper keeps only
the observed behaviour of the public API. In this repository:

- [src/dsiem_forwarder/](../src/dsiem_forwarder/) implements the workarounds for F1-F3 and F6-F8: page budget and
  adaptive window width (`reading.py`), bounded windows and the position commit (`forwarder.py`), filter splitting
  by length (`partition.py`), late-record recount and trail classification (`checks.py`). The design is explained
  in [architecture.md](architecture.md); the frozen clean-room specification is [spec/worker.md](spec/worker.md).
- [spec/requirements-from-findings.md](spec/requirements-from-findings.md) maps each finding to a requirement
  (`FR-1` to `FR-10`) of that specification.
- The `recount` tool ([operations.md](operations.md), "Completeness check") performs the independent recount of a
  collection-time range against the state object or a sink file.
- [verification-2026-12.md](verification-2026-12.md) documents the lab equivalence run that confirmed F3 and the
  forwarder's handling of it.
