# Decisions taken while writing the specification

> Frozen clean-room record (state of `573359a`), not maintained. Current behaviour: [README.md](README.md).

Session decisions (reversible) by the specifying session on 2026-12-18. The owner reviews them later; none of them
has an effect outside this repository.

1. **Session decision (reversible): commit per window, no per-target delivery marks.** The position advances only
   after a whole window is delivered; a crash re-delivers at most the window in flight. Simpler than tracking a mark
   per target, and the window size is bounded by the page budget, so duplicates stay bounded. The record `id` stays
   in every event for de-duplication in the SIEM.
2. **Session decision (reversible): query groups split by filter length, not by target count** (FR-7), default
   3000 characters - conservative against the lower limit seen with resource-principal tokens.
3. **Session decision (reversible): event fields use the REST API's camelCase names**, the same style the alert
   pipeline already delivers, so both pipelines look alike in Splunk.
4. **Session decision (reversible): new sourcetypes** `oci:datasafe:audit`, `oci:datasafe:forwarder`,
   `oci:datasafe:notice` and source `oci:datasafe:<label>`. The Splunk app under `splunk/` must gain stanzas for
   them when it is carried over.
5. **Session decision (reversible): every configuration variable carries the prefix `DSIEM_`**, booleans and
   integers are validated strictly, unknown values are errors.
6. **Session decision (reversible): environment labels** default to `prod,test,dev,lab` and are configurable.
7. **Session decision (reversible): no network stack.** The infrastructure module takes an existing subnet; a lab
   network may come later as an example, outside the module.
8. **Session decision (reversible): the trail health check also reports never-started and stopped trails** (FR-8),
   not only free-limit stops.
9. **Session decision (reversible): measurement and spreadsheet scripts are dropped**; the helper set is limited
   to what a user operates (scripts.md).
10. **Session decision (reversible): the test sink is built on the Python standard library only.**
11. **Session decision (reversible): spec gate method.** Names are collected from the reference code (Python AST,
    Terraform and shell by pattern, identifier-shaped string literals). Compound names and non-dictionary single
    words are matched against the specification; plain dictionary words are counted but cannot be matched against
    prose. Generic technical vocabulary and public API names are allowed only with a source in
    `tools/spec-gate-allow.txt`.

## Assumptions (to confirm later)

- The lab tenancy has at least one Data Safe target with audit load for the equivalence run (step 4 of the plan);
  if not, that step stops with a report.
- `accessLevel=ACCESSIBLE` is accepted by the audit event list call as documented.
- A container instance stops its container with SIGTERM and a grace period before SIGKILL.

## Build assumptions

Taken by the implementing session on 2026-12-18 where the specification left a gap. All are reversible.

1. **Build assumption: an empty partition does not move the position.** No query is sent and the window is not
   committed; when a target joins later, reading resumes where the partition was empty. The lag alarm then shows a
   forwarder that owns nothing, which is a configuration problem worth an alarm.
2. **Build assumption: "start of history" is the horizon minus 366 days** (`DSIEM_START_FROM_HISTORY=true`), the
   longest online retention Data Safe offers. A controlled backfill should use `DSIEM_START_AT`.
3. **Build assumption: authentication switches.** `DSIEM_INSTANCE_PRINCIPAL` (boolean, default `false`) enables
   instance principal; `DSIEM_OCI_CONFIG_FILE` and `DSIEM_OCI_PROFILE` (default `DEFAULT`) select the local config.
   Resource principal is chosen when `OCI_RESOURCE_PRINCIPAL_VERSION` is set by the runtime.
4. **Build assumption: a "smaller time window" 400 is recognised by its message** (words such as "smaller",
   "narrow", "reduce", "too large"). Any other 400 is a normal pass error.
5. **Build assumption: SDK retries for Data Safe calls** are limited to 3 attempts and `DSIEM_API_TIMEOUT_SEC` x 3
   seconds in total; the read timeout per call is `DSIEM_API_TIMEOUT_SEC`.
6. **Build assumption: the `task_errors` metric counts errors since the previous heartbeat** (so the alarm clears),
   while the heartbeat field `task_errors` carries totals since start. Errors raised by the heartbeat or metric
   publication itself count into the next interval.
7. **Build assumption: extra heartbeat field `time_missing_total`** counts records whose event time was missing or
   unparseable (the "count it" of the envelope rule).
8. **Build assumption: partition fingerprint input** is the mode followed by the sorted target OCIDs, joined by
   newlines; a whole-compartment group contributes no OCID.
9. **Build assumption: no HEC request is started after a stop signal**, also within a page already read. This is
   what bounds the shutdown time (acceptance criterion 19); the request in flight still completes.
10. **Build assumption: the forwarder writes its initial state object at start-up** (`If-None-Match: *`), so a
    second instance with the same prefix fails at its first write.
11. **Build assumption: `late_events_found` is 0 for every recount result other than `late`**; it is published only
    after the first recount ran.
12. **Build assumption: the recount page cap counts pages over all query groups** of the window.
13. **Build assumption: heartbeat events use the worker name as HEC `host`; trail notices use the target name**
    when known.
14. **Build assumption: `state-set` uses the state object's `written_at` as the forwarder's sign of life** (the
    forwarder writes after every committed window and the heartbeat is not stored in the bucket). Relative positions
    (`-6h`) are relative to the current position and must be written as `--position=-6h`. A running forwarder that
    loses the race gets 412 at its next write and stops (exit 4) instead of overwriting the new position.
15. **Build assumption: tool output.** Tables are pipe-separated without alignment padding; notes about skipped
    input go to stderr so `--json` output stays parseable. `recount` with a state object compares only windows that
    lie completely inside the range and says how many it skipped.
16. **Build assumption: the HEC sink writes its request log to stderr** (stdout of a process embedding it stays
    clean).
17. **Build assumption: infrastructure details.** One network security group, dynamic group, policy and log group
    per stack; one custom log per configured entry, kept when the entry is disabled. The policy additionally allows
    `read objectstorage-namespaces in tenancy` (namespace lookup) and `read target-databases` in the trail check
    compartment (target names in notices). The state bucket deletes previous object versions after 30 days. The
    `alive` alarm uses `heartbeat[15m]{...}.absent()` with a pending duration of 5 minutes.
18. **Build assumption: container image layout.** Dependencies are installed as binary wheels into a virtual
    environment; the application is copied as source onto `PYTHONPATH`, so no unpinned build backend is involved;
    `pip` is removed from the final image.
19. **Build assumption: OCIR repository naming.** The optional repository is `dsiem-forwarder` (OCIR path rules),
    the sink image `dsiem-hec-sink`; both are outside the display-name convention as the specification allows.
