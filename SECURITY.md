# Security policy

## Supported versions

Only the latest minor release line receives security fixes, as a new patch release of that line (for example
`0.3.x` while `0.3` is the newest minor release). Older lines get no fixes; upgrade to the latest release.

## Reporting a vulnerability

Please do not open a public issue with details. Use GitHub's private vulnerability reporting ("Report a
vulnerability" in the Security tab of the repository). You get an answer within a week.

If private vulnerability reporting is not available to you, open a public issue that only asks for a private
contact - no description of the problem, no affected component, no proof of concept. The details follow once a
private channel is agreed.

## Scope and design notes

- The forwarder needs read permissions on Data Safe and write permissions only on its own state bucket; see the
  policy in `terraform/modules/forwarder/iam.tf`.
- The HEC token and URL live in OCI Vault. Plain environment values exist for local tests only; a plain token is
  logged as a warning on every start. The token is redacted from every log line.
- Certificate verification of the HEC is on by default; switching it off is logged on every start.
- Images run as a non-root user; the base image is pinned by digest and every Python dependency is pinned.
