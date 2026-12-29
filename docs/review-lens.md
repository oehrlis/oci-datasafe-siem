# Review lens - oci-datasafe-siem

> Used by the periodic repository audit. Keep it short. Invariant IDs are never reassigned.

## Crown jewels

- The Splunk HEC token and URL, OCI API keys and any pre-authenticated request (PAR) URL.
- The structure of the tenancy the forwarder runs in: OCIDs, namespace, compartment and target names.
- Completeness of the audit stream: a record that Data Safe holds and Splunk never receives is a silent gap.

## Invariants

- INV-1: no credential (HEC token, API key, PAR, password, private key) in the tree, except placeholders such as
  `00000000-0000-0000-0000-000000000000`, `<...>` or `example`.
- INV-2: no real OCID, Object Storage namespace, tenancy, compartment, target or host name in the tree; placeholders
  such as `ocid1.compartment.oc1..example` and `<namespace>` are fine.
- INV-3: `git ls-files .claude` lists at most `CLAUDE.md`, `aitk.toml` and a `settings.json` without a `hooks` key.
- INV-4: IAM is least privilege: every policy statement is scoped to a compartment (tenancy scope only for
  `objectstorage-namespaces`), no `manage all-resources`, `any-user` only with a `where` clause on principal type
  and compartment (the documented Service Connector pattern), and secret access is limited by secret ID.
- INV-5: no real identifier (OCID, namespace, fingerprint) in the git history or in release assets.
- INV-6: the HEC token comes from OCI Vault at run time; it is never a Terraform variable default, an output or a
  log value, and HEC certificate verification is on unless switched off explicitly.
- INV-7: no public bucket, no public IP on container instances or functions.
- INV-8: the forwarder advances its stored position only after the HEC accepted the batch (at-least-once delivery).
- History mapping: a credential in the history gets rule `history`, an identifier in the history `INV-5`; the same
  value in the tree gets `INV-1` or `INV-2`.

## Sensitive names

- Tenancy name, namespace and lab compartment names are kept off this public file; the list for the manual history
  grep lives in the owner's private audit notes. Generic patterns: `ocid1\.` followed by 60 characters,
  `objectstorage\..*\/p\/`, any `*.ocir.io/<namespace>` with a real namespace.

## Threat model

A leaked HEC token lets anyone write forged events into the SIEM; a leaked OCID set or namespace maps the tenancy
for a targeted attack. An over-broad dynamic-group statement turns a compromised forwarder container into a foothold
in the tenancy. A forwarder that loses records quietly undermines the audit evidence the whole setup exists for.

## Non-goals

- Not a generic SIEM framework: Data Safe to Splunk HEC only.
- No network creation: VCN and subnets are inputs, not resources of this repository.
- No multi-tenancy and no high availability beyond restart and at-least-once replay.

## Known legacy

- None yet; accepted findings are listed in the review register with their decision.

## Verification

- `make lint test secrets`
- `gitleaks git --config <oci-rules.toml> --redact --log-opts=--all .`
- `aitk repo hygiene .`
