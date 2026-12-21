# Verification 2026-12: old worker vs. new forwarder (burst run)

Lab equivalence run of 2026-12-18 in an own lab tenancy (one Autonomous Database target in one lab
compartment). Both workers ran at the same time against the same Data Safe target, each with its own
local HEC sink and its own state. Splunk was not involved.

**Verdict: PASS.** The new forwarder delivered every record and every burst key the old worker delivered, with an
identical field mapping. It also delivered 591 records the old worker never delivered.

## Setup

- Load: user `DSIEM_LOAD`, table `BURST_T`, audit policy `DSIEM_BURST_POL` (SELECT on the table), all created for the
  run and dropped afterwards (`POLICY_LEFT=0`, `USER_LEFT=0` confirmed). Nothing else on the database was touched.
- Three bursts of 500, 2000 and 5000 statements, each statement with a unique key
  (`dsiem-<run>-b<k>-<nnnnnn>`) set as client identifier and written into the SQL text: 7500 expected records.
- Workers: old worker (image built from the legacy repo, v0.11.1) and new forwarder (v0.1.0), both as local
  containers, config-file authentication with a minimal lab profile, start position one hour before the run.
  The old worker reads HEC endpoint and token from Vault secrets only; the lab has no vault, so a small harness
  wrapper answers that single call from the environment. The old code on disk is unchanged.
- Sinks: two instances of `tools/hec-sink`, one per worker. Comparison script and raw data are kept
  privately and not published.
- Same settle delay (180 s) on both sides; run id `r12181432`.

## Result

| Measure | Old | New |
| --- | --- | --- |
| Audit records in the sink (whole window) | 6936 | 7527 |
| Unique event ids | 6936 | 7527 |
| Duplicate event ids | 0 | 0 |
| Burst keys found (of 7500) | 6909 | 7500 |
| Burst keys missing | 591 | 0 |
| Heartbeat or status events | 19 | 17 |

- Event ids: old minus new = 0, new minus old = 591. All 591 are burst keys of bursts 2 and 3.
- Keys missing in both sinks: 0. Data Safe delivered all 7500.
- The 591 records the old worker lacks were collected by Data Safe in the same second as records the old worker did
  deliver (burst 2: 101 records stamped 15:06:48-49 after 1899 were already read; burst 3: 490 records stamped
  15:34:10-14). They became visible after the old cursor had moved on. This is finding FR-3 (late visibility of a
  collection batch); the new forwarder closes it with the settle delay plus the periodic recount of closed windows.
  The settle delay of 180 s alone did not prevent it in the old worker under this load.

### Field mapping, old to new

Compared over the 6936 events both sinks hold (same id):

- Key names: new camelCase = old snake_case, for every field (`auditEventTime` = `audit_event_time`, `targetId` =
  `target_id`, `timeCollected` = `time_collected`, ...). Timestamps compared as instants (old
  `2026-12-18T14:29:21.178000+00:00`, new `2026-12-18T14:29:21.178Z`).
- Value mismatches: 0 fields in 6936 events.
- Only in old: `eventType` (constant `datasafe.auditrecord`), `db_env`. Only in new: `dsiem_env`, `dsiem_forwarder`.
  `db_env` corresponds to `dsiem_env` (environment label). `eventType` is a constant the old worker adds; the new
  forwarder does not emit it (not mentioned in `docs/spec/`), and `dsiem_forwarder` (worker name) is new. All four are
  additions on one side only and carry no Data Safe data; downstream searches that filter on `eventType` must change.
- Envelope: event `time` equal in all 6936 events. Old sets `source` = `datasafe:<env>` and `index`; new sets
  `source` = `oci:datasafe:<env>`, `host` = target name, and omits `index` when not configured. Sourcetypes
  `datasafe:audit` / `oci:datasafe:audit` as configured.

### Lag per burst

Time from the last statement of a burst to arrival of its records in the sink (received at the sink; each burst
arrived as one batch per worker).

| Burst | Statements | Old | New |
| --- | --- | --- | --- |
| 1 | 500 | 220 s | 218 s |
| 2 | 2000 | 327 s (1899 of 2000) | 224 s |
| 3 | 5000 | 475-477 s (4510 of 5000) | 211-212 s |

The new forwarder is bounded by the settle delay plus the poll gap (about 3.5 min). The old worker took longer for
larger bursts.

## Limits of this run

- One target, one run of about 85 minutes, no restart, no HEC outage, no lag. The 24-hour multi-target run is a
  separate task.
- Workers ran locally on one Mac, not as container instances; burst start times drifted by up to 10 minutes
  behind the schedule (cause not investigated), without effect on the result.
- The old worker was run with a harness wrapper for the secret read (above); its delivery logic is unchanged.
