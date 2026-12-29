# Contributing

Thanks for your interest. Issues and pull requests are welcome.

## Ground rules

- Behaviour is defined by [docs/spec/](docs/spec/). A change in behaviour changes the specification in the same
  pull request; a new acceptance criterion gets a test named after its number.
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

Update `CHANGELOG.md` under `[Unreleased]`.
