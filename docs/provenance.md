# Provenance

This repository was built by a clean-room method so that its code is demonstrably independent of earlier,
non-public code with the same purpose.

## Method

1. **Two roles in separate sessions.** A specifying session read the earlier code and wrote a functional
   specification ([spec/](spec/)): behaviour, interfaces, configuration, acceptance criteria. It wrote no code. An
   implementing session built this repository from the specification and public documentation only.
2. **The specification is the only bridge.** It describes behaviour and public interfaces (Data Safe API, Splunk
   HEC, OCI services), names its sources ([spec/sources.md](spec/sources.md)) and carries no module, function or
   variable names of the earlier code.
3. **Gate before the build.** `tools/spec-gate.py` collected every name from the earlier code and checked the
   specification for them, plus a list of forbidden terms kept outside the repository. Result:
   [spec/gate-report.md](spec/gate-report.md) - 0 name hits, 0 forbidden-term hits, no code blocks. The gate
   script and its allow list served only this one check and were removed after the specification was frozen;
   they remain in the history (`git show 573359a:tools/spec-gate.py`, `git show 573359a:tools/spec-gate-allow.txt`).
4. **The implementer never had the earlier code.** This repository was created fresh, without the earlier history.
   Its project settings (`.claude/settings.json`) deny reading, editing and shell commands that name the location
   of the earlier code. The run log of the implementing session is checked for that location after the build.
   After publication the earlier code base was renamed (suffix `-legacy`), and the rules now name that location;
   the version in force during the build is in the history of the private build repository.
5. **Gaps were filled by assumption, not by lookup.** Where the specification was silent, the implementing session
   decided and recorded the decision as a "Build assumption" in [spec/decisions.md](spec/decisions.md).
6. **Tests against the specification.** Every acceptance criterion has a test named after its number
   (`test_ac07_...`), run against in-memory fakes of the OCI services and the HEC sink, which was itself built from
   the public HEC documentation.

## Record

| Phase | Result |
| --- | --- |
| Specification | `docs/spec/`, gate `RESULT: PASS` |
| Build | [run-report.md](run-report.md), section "Phase 2" |
| Equivalence in a lab tenancy | [verification-2026-12.md](verification-2026-12.md): PASS, the new forwarder delivered every record of the earlier one plus 591 it missed |
| Merge of own parts | see below |

## Parts that were not rebuilt

An inventory of the earlier code base classified every file as the author's own work, ported from non-public
work, or unclear. Only the forwarder side was ported or unclear, and only that side was rebuilt
by the method above. After the build and the lab comparison, a separate session merged the parts the inventory
classified as the author's own and brought them to the conventions of this repository (prefix `DSIEM_`,
sourcetypes `oci:datasafe:*`, naming convention, tests):

- the alert function (`functions/alert-forwarder/`), rewritten against the new conventions, with new tests;
- the Splunk configuration (`splunk/`), rewritten for the new sourcetypes and field names;
- the notification rules, as the new module `terraform/modules/notifications/`; the alert path module
  `terraform/modules/alerts/` was written new, because the earlier Terraform was entangled with ported parts;
- the findings paper (`data-safe-api-findings.md`), with measurements from production given qualitatively.

The merging session received these parts as a copy that excluded every ported or unclear path; the project
settings that deny access to the earlier code base stayed in force. Ported scripts, the earlier network stack and
the earlier scheduled audit poller were not carried over.
