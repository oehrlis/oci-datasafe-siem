# Security policy

## Reporting a vulnerability

Please do not open a public issue. Use GitHub's private vulnerability reporting ("Report a vulnerability" in the
Security tab of the repository). You get an answer within a week.

## Scope and design notes

- The forwarder needs read permissions on Data Safe and write permissions only on its own state bucket; see the
  policy in `terraform/modules/forwarder/iam.tf`.
- The HEC token and URL live in OCI Vault. Plain environment values exist for local tests only and are logged as a
  warning. The token is redacted from every log line.
- Certificate verification of the HEC is on by default; switching it off is logged on every start.
- Images run as a non-root user; the base image is pinned by digest and every Python dependency is pinned.
