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

## Operator tools

`state-show`, `state-set`, `rejected-list`, `recount`, `hec-smoke`, `sink-compare` and `trail-report` run on an
operator workstation, not in the forwarder container (its image holds the forwarder only). `make venv` installs
them into `.venv/bin`; activate the venv (`. .venv/bin/activate`) or call them with that path.

**Authentication.** The tools do not read the forwarder's `DSIEM_OCI_*` variables; every tool takes the same
options:

| Option | Default | Use |
| --- | --- | --- |
| `--auth config` | yes | OCI config file `--config-file` (default `~/.oci/config`), profile `--profile` (default `DEFAULT`) |
| `--auth instance` | - | Instance principal, when the tools run on a compute instance |
| `--auth resource` | - | Resource principal, in an OCI runtime that provides one |
| `--region` | from the profile or signer | Overrides the region |

The identity needs read access to the state bucket for `state-show`, `rejected-list` and `recount`, object write
for `state-set`, object write and delete for `rejected-list --resend` (it moves resent records below
`<prefix>rejected/resent/`), read access to Data Safe audit events for `recount`, and to Data Safe audit trails for
`trail-report`.

**Placeholders** in the commands below:

| Placeholder | Value | Where to find it |
| --- | --- | --- |
| `<bucket>` | State bucket, `bkt-<region>-<env>-dsiem-state-01` | Output `forwarder.state_bucket.name` of the example root |
| `<key>` | Key of the forwarder in the module's `forwarders` map, also `DSIEM_WORKER_NAME` | Your `terraform.tfvars` |
| `dsiem/<key>/` | State prefix the module sets (`DSIEM_STATE_PREFIX`) | Output `forwarder_environment` |
| `<container-instance-ocid>` | Container instance of that forwarder | Output `forwarder.container_instance_ids` |
| `<secret-ocid>` | Vault secret with the HEC URL or token | `hec_url_secret_ocid`, `hec_token_secret_ocid` in your variables |
| `<compartment-ocid>` | Source compartment (`DSIEM_SOURCE_COMPARTMENT_OCID`) | Your `terraform.tfvars` |

The namespace is looked up when `--namespace` is omitted.

## Check that it runs

```bash
state-show --bucket <bucket> --prefix dsiem/<key>/
hec-smoke --url-secret <secret-ocid> --token-secret <secret-ocid>
```

`hec-smoke` and `rejected-list --resend` never take the HEC token as a command-line argument (it would show in
`ps` and the shell history). Give it as `--token-secret <secret-ocid>` (Vault), on stdin with `--token-stdin`, or
in the environment variable `DSIEM_HEC_TOKEN`; both tools also accept `--ca-file` for a private CA:

```bash
op read "op://<vault>/<item>/token" | hec-smoke --url https://splunk.example.com:8088 --token-stdin --ca-file ca.pem
rejected-list --bucket <bucket> --prefix dsiem/<key>/ --from 2026-12-01 --to 2026-12-02 \
  --resend --environment <env> --url <hec-url> --token-secret <secret-ocid>
```

In Splunk: `sourcetype=oci:datasafe:forwarder` shows a heartbeat every five minutes with `lag_sec`, totals and
task errors.

## Alarms and what to do

| Alarm | Meaning | Action |
| --- | --- | --- |
| `alive` | No heartbeat metric for 15 minutes | Container instance state and log; exit code 2, 3 or 4 needs a fix, not a restart ([forwarder exit codes](configuration.md#exit-codes-of-the-forwarder)). Exit code 3 with "rejects a series of records": check HEC index, endpoint and HEC state, then restart; the position was kept |
| `lag` | Position falls behind the horizon | See "Tuning" in [configuration.md](configuration.md) |
| `errors` | Task errors (dimension `task`) | Forwarder log; `pass` errors repeat the window automatically |
| `late` | Recount found late records | Raise the settle delay; rewind the affected range with `state-set` |
| `rejected` | HEC rejected records | `rejected-list`; fix the cause, then `rejected-list --resend` |
| `trails` | Audit trails stopped or never started | `trail-report --compartment <compartment-ocid>` |

## Rewind or skip

Stop the container instance first (the forwarder finishes the request in flight on SIGTERM and does not commit a
partial window), wait until the state is 15 minutes old - `state-set` refuses while it was written more recently -
then move the position and start the instance again:

```bash
oci container-instances container-instance stop --container-instance-id <container-instance-ocid>
state-set --bucket <bucket> --prefix dsiem/<key>/ --position=-6h --dry-run
state-set --bucket <bucket> --prefix dsiem/<key>/ --position=-6h
oci container-instances container-instance start --container-instance-id <container-instance-ocid>
```

`state-set` refuses a position newer than now minus the settle delay (`--settle-sec`, default 180 s, the forwarder's
`DSIEM_SETTLE_DELAY_SEC`): records of that range are not final yet and would never be read.

If the forwarder still runs, its next write fails with 412 and it stops with exit code 4 - it never overwrites the
new position.

## Completeness check

```bash
recount --compartment <compartment-ocid> --from=-24h --to=-1h --bucket <bucket> --prefix dsiem/<key>/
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

## Exit codes of the CLI tools

These codes apply to the operator tools above. The forwarder process has its own exit codes, listed with causes
and actions in [configuration.md](configuration.md#exit-codes-of-the-forwarder).

| Code | Meaning |
| --- | --- |
| 0 | Success |
| 1 | Check failed (finding) |
| 2 | Usage or configuration error |
| 3 | Runtime error |
