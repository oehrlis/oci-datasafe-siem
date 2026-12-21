# Requirements derived from the Data Safe API findings

Status: draft 1, 2026-12-18. Source: the project's own discussion paper "Oracle Data Safe API - findings from
continuous SIEM delivery" (findings F1-F10). Only the behaviour of the public API is carried over; measured
volumes, durations, counts and any description of the installation where they were observed are deliberately
**not** part of this specification. Where a requirement needs a number, it is a configurable default chosen for
this design, not a measurement.

| Id | Finding (short) | Requirement for this implementation | Where |
| --- | --- | --- | --- |
| FR-1 | Cost of the audit event list call is dominated by the number of pages, not by records or window width | Page size is configurable up to the API maximum (5000) with a default well above the SDK default; the window is steered by a **page budget**, not by a fixed duration; pages per pass are a metric | worker.md "Adaptive window width", `query_pages` |
| FR-2 | A query without an upper time bound over a broad scope fails with HTTP 400 after long SDK-side retries | Every audit query has an upper `timeCollected` bound; the width has a hard maximum; SDK retries are bounded; a 400 asking for a smaller window halves the width instead of retrying; the position does not move on failure, so no ever-widening window can arise | worker.md "The pass", "Data Safe API usage rules" |
| FR-3 | `timeCollected` is a batch stamp and records can become visible late in a window already read | A settle delay before reading; windows end at the horizon; a periodic recount of closed windows detects late records and reports them as metric and log; an operator can rewind the position | worker.md "Late-record recount", scripts.md `recount`, `state-set` |
| FR-4 | Analytics by event time is too slow to use | No completeness check relies on event-time analytics; checks use collection-time ranges | scripts.md `recount` |
| FR-5 | The ungrouped analytics total is not a record count | No count is taken from the ungrouped analytics call; counts come from listing records (or analytics grouped by target) | scripts.md `recount` |
| FR-6 | Page limits differ between Data Safe list operations | Separate, individually bounded page sizes for audit events and for target/trail listings; a failing listing is an error, never a silently shorter list | worker.md `DSIEM_LIST_LIMIT`, "Partitioning" |
| FR-7 | Long filter expressions are rejected (request line plus headers, so the limit is lower with resource-principal tokens) | Target filters are split by **character length**, not by target count, with a conservative configurable maximum | worker.md "Partitioning" |
| FR-8 | Trail state is split over `lifecycleState` and `status`; trails can stay `NOT_STARTED` unnoticed | The trail health check evaluates `status` and `lifecycleDetails`, reports never-started and stopped trails, and treats an empty trail list as a permission failure | worker.md "Audit trail health check", scripts.md `trail-report` |
| FR-9 | Event rules only match their own compartment subtree, without warning | Out of scope for the forwarder; the alert pipeline documentation must state the rule placement, and the deployment must expose the rule-match metric | (alert pipeline) |
| FR-10 | No native push export of audit records | The forwarder exists because of this; it keeps a stable record id (`id`) in every event so a future native export can be reconciled against it | worker.md "Delivery to Splunk HEC" |

## Additional design requirements from operating experience

These are generic lessons, stated as requirements without the incidents behind them:

- **Single writer per state object**, enforced by conditional writes, not by deployment convention alone.
- **Fail closed on scope resolution**: never widen the read scope because a lookup failed.
- **A check that cannot fail is not a check**: an empty listing where a non-empty one is expected is an error.
- **Alarm on the right metric**: alarm on lag behind the horizon, not on time since the last record.
- **Silent skips are bugs**: every skipped target, dropped log line or parked record is counted and named.
- **The first window after a start is narrow**: a wide first guess can land in a burst and block for a long time;
  a narrow one costs only a few extra requests.
