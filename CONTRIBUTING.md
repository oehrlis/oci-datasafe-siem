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

## Prerequisites

`make lint test build secrets scan` needs Python 3.12, Terraform, tflint (or docker/podman), shellcheck, shfmt,
markdownlint, hadolint, gitleaks, docker or podman, and uv for `make lock`. The table in
[README.md](README.md#prerequisites) says which target needs which tool; the versions are in
[tools.versions](tools.versions). `make test` runs `terraform test` against a mocked provider: no cloud account,
but Terraform must be installed.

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

## Release

Releases are cut by the maintainer from `main`:

1. Bump the version everywhere `make check-version` looks: `VERSION`, `version` in `pyproject.toml`,
   `__version__` in `src/dsiem_forwarder/__init__.py`, and the `# Version....:` header line of `Makefile`, every file
   in `bin/`, `Containerfile`, `tools/hec-sink/Containerfile`, `tools/hec-sink/hecsink.py`,
   `.github/workflows/ci.yml`, `tools.versions` and `splunk/default/props.conf`.
2. Turn `[Unreleased]` in `CHANGELOG.md` into `## [X.Y.Z] - YYYY-MM-DD` and open a new empty `[Unreleased]`.
3. Run `make check-version`, then `make lint test build secrets scan`.
4. Open a release pull request; merge it once CI is green.
5. Tag the merge commit and push the tag explicitly - a plain `git push` does not push tags:

   ```bash
   git tag -a vX.Y.Z -m "vX.Y.Z"
   git push origin vX.Y.Z
   ```

6. Build and push the images from the tagged commit: `bin/image-build --registry <region>.ocir.io/<namespace> --sink`
   (the tag comes from `VERSION`); note the digests for the Terraform variables.
7. Create the GitHub release for the tag with the `CHANGELOG.md` section as release notes.

## Tool versions and locks

- `tools.versions` is the one list of tool versions for `make` and CI; change a version there, not in the workflow.
  The sha256 of the CI binaries sits next to it, taken from the release's published checksums.
- The runtime images install from `requirements.lock` (and `functions/alert-forwarder/requirements.lock`) with
  `--require-hashes`. After changing `requirements.txt` or `constraints.txt` run `make lock` (needs `uv`) and commit
  the result. Development and CI installs are version-pinned, not hash-pinned.
- GitHub Actions are pinned to commit SHAs with the tag as a comment; Dependabot proposes the updates weekly.
