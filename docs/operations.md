# Operations

## Deploy

```bash
bin/image-build --registry zrh.ocir.io/<namespace> --sink
bin/tf-deploy --stack terraform/examples/forwarder --var-file terraform/examples/forwarder/terraform.tfvars --dry-run
bin/tf-deploy --stack terraform/examples/forwarder --var-file terraform/examples/forwarder/terraform.tfvars
```

Read the plan for `must be replaced` lines before applying; a new image digest replaces the container instance,
which is expected (the state lives in the bucket).

`tf-deploy` asks for the word `apply` on a terminal. Without a terminal it needs `--dry-run` or `--yes` and stops
with exit code 2 otherwise; a declined confirmation ends with exit code 1 (not applied). The plan file is removed
on every exit.

`tf-deploy --destroy` plans a destroy and asks for the word `destroy`. With `--yes` it additionally needs
`--confirm-destroy <stack directory name>` (for `--stack terraform/examples/forwarder`: `forwarder`) and is refused
with exit code 2 without it.

`image-build` takes the tag from `VERSION` (missing or empty is an error, exit code 3) and reads the digest from the
build's own metadata file. `--dry-run` checks the Containerfiles and the context and prints the exact commands; it
names the checks it skips (docker, buildx, registry login).

## State

- **Secrets outside Terraform are the default.** Create the HEC URL and token secrets in the Vault by hand or with
  a separate, restricted process and pass their OCIDs (`hec_url_secret_ocid`, `hec_token_secret_ocid`). The
  Terraform state then holds secret OCIDs only, never a secret value.
- **`create_secrets = true` puts the HEC URL and token into the state** (base64 in the secret resources) and into
  every saved plan file. `sensitive` only hides them in the console output. Use it for a lab, or only together with
  a remote backend that is encrypted and readable by the deploying group alone.
- **Local state by default.** The example roots have no backend, so the state is a `terraform.tfstate` next to the
  root module. Beyond a lab use a remote backend in a private, versioned Object Storage bucket created outside this
  stack; `terraform/examples/forwarder/main.tf` carries a commented `backend "oci"` block (Terraform >= 1.12, older
  versions use the S3-compatible API).
- **Outputs.** `forwarder_environment` is a sensitive output (`extra_env` is free-form); read it with
  `terraform output -json forwarder_environment`.

## Check that it runs

```bash
state-show --bucket bkt-zrh-lab-dsiem-state-01 --prefix dsiem/fwd/
hec-smoke --url-secret <secret-ocid> --token-secret <secret-ocid>
```

`hec-smoke` and `rejected-list --resend` never take the HEC token as a command-line argument (it would show in
`ps` and the shell history). Give it as `--token-secret <secret-ocid>` (Vault), on stdin with `--token-stdin`, or
in the environment variable `DSIEM_HEC_TOKEN`; both tools also accept `--ca-file` for a private CA:

```bash
op read "op://<vault>/<item>/token" | hec-smoke --url https://splunk.example.com:8088 --token-stdin --ca-file ca.pem
rejected-list --bucket <bucket> --prefix dsiem/fwd/ --from 2026-12-01 --to 2026-12-02 \
  --resend --environment <env> --url <hec-url> --token-secret <secret-ocid>
```

In Splunk: `sourcetype=oci:datasafe:forwarder` shows a heartbeat every five minutes with `lag_sec`, totals and
task errors.

## Alarms and what to do

| Alarm | Meaning | Action |
| --- | --- | --- |
| `alive` | No heartbeat metric for 15 minutes | Container instance state and log; exit code 2, 3 or 4 needs a fix, not a restart. Exit code 3 with "rejects a series of records": check HEC index, endpoint and HEC state, then restart; the position was kept |
| `lag` | Position falls behind the horizon | See "Tuning" in [configuration.md](configuration.md) |
| `errors` | Task errors (dimension `task`) | Forwarder log; `pass` errors repeat the window automatically |
| `late` | Recount found late records | Raise the settle delay; rewind the affected range with `state-set` |
| `rejected` | HEC rejected records | `rejected-list`; fix the cause, then `rejected-list --resend` |
| `trails` | Audit trails stopped or never started | `trail-report --compartment <compartment-ocid>` |

## Rewind or skip

Stop the container instance first; `state-set` refuses while the state was written less than 15 minutes ago.

```bash
state-set --bucket <bucket> --prefix dsiem/fwd/ --position=-6h --dry-run
state-set --bucket <bucket> --prefix dsiem/fwd/ --position=-6h
```

`state-set` refuses a position newer than now minus the settle delay (`--settle-sec`, default 180 s, the forwarder's
`DSIEM_SETTLE_DELAY_SEC`): records of that range are not final yet and would never be read.

If the forwarder still runs, its next write fails with 412 and it stops with exit code 4 - it never overwrites the
new position.

## Completeness check

```bash
recount --compartment <compartment-ocid> --from=-24h --to=-1h --bucket <bucket> --prefix dsiem/fwd/
recount --compartment <compartment-ocid> --from 2026-12-01T00:00:00Z --to 2026-12-02T00:00:00Z --jsonl events.jsonl
```

Exit code 1 means records are missing; the JSONL mode prints their ids.

## Lab equivalence run

Two forwarders read the same targets and send to one HEC sink each (`dsiem-hec-sink` image, `HECSINK_TOKEN`,
output `/data/events.jsonl`). After the run:

```bash
sink-compare old.jsonl new.jsonl --out-md report.md --out-json report.json
```

Exit code 0: identical sets of record ids. The report lists ids only on one side, duplicates per side, per-target
counts and field differences.

## Exit codes of the tools

| Code | Meaning |
| --- | --- |
| 0 | Success |
| 1 | Check failed (finding) |
| 2 | Usage or configuration error |
| 3 | Runtime error |
