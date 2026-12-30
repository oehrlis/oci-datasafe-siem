# Contributing

Thanks for your interest. Issues and pull requests are welcome.

## Ground rules

- Behaviour is defined by the tests and by [docs/](docs/) ([configuration.md](docs/configuration.md),
  [architecture.md](docs/architecture.md), [operations.md](docs/operations.md)). A change in behaviour changes the
  tests and these pages in the same pull request. [docs/spec/](docs/spec/README.md) is the frozen clean-room record;
  do not edit it.
- No customer, tenancy or host names in code, tests, documentation or commit messages. Use `example.com`,
  `<compartment-ocid>` and similar placeholders.
- Python: PEP 8, type hints, `ruff` clean. Bash: OraDBA header, `set -euo pipefail`, `shellcheck` and `shfmt` clean.
- Terraform: display names follow `{resource}-{region}-{env}-{stack}-{component}-{instance}`.
- Commits follow [Conventional Commits](https://www.conventionalcommits.org/) (`feat(worker): ...`).

## Secret scan before every commit

The repository is public: a credential in a pushed commit stays readable in every clone and fork. Install the
gitleaks hook once per clone (needs [pre-commit](https://pre-commit.com/)); it scans the staged changes with
`.gitleaks.toml` before each commit:

```bash
pre-commit install
```

## Before you open a pull request

```bash
make venv
make lint test build
make secrets
```

`make scan` runs the static security scans (bandit on the Python code, trivy config on the Terraform modules in a
pinned container image). Update `CHANGELOG.md` under `[Unreleased]`.

## Tool versions and locks

- `tools.versions` is the one list of tool versions for `make` and CI; change a version there, not in the workflow.
  The sha256 of the CI binaries sits next to it, taken from the release's published checksums.
- The runtime images install from `requirements.lock` (and `functions/alert-forwarder/requirements.lock`) with
  `--require-hashes`. After changing `requirements.txt` or `constraints.txt` run `make lock` (needs `uv`) and commit
  the result. Development and CI installs are version-pinned, not hash-pinned.
- GitHub Actions are pinned to commit SHAs with the tag as a comment; Dependabot proposes the updates weekly.
