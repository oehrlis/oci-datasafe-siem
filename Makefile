# ------------------------------------------------------------------------------
# OraDBA - Oracle Database Infrastructure and Security, 5630 Muri, Switzerland
# ------------------------------------------------------------------------------
# Name.......: Makefile
# Author.....: Stefan Oehrli (oes) stefan.oehrli@oradba.ch
# Editor.....: Stefan Oehrli
# Date.......: 2026.12.30
# Version....: v0.3.0
# Purpose....: Lint, test and build of the Data Safe audit forwarder, the HEC
#              test sink, the Terraform module and the helper tools
# Notes......: Config via .env (overrides). Tool versions: tools.versions.
#              Use 'make help' for targets.
# Reference..: https://github.com/oehrlis/oci-datasafe-siem
# License....: Apache License Version 2.0, January 2004 as shown
#              at http://www.apache.org/licenses/
# ------------------------------------------------------------------------------
SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help
MAKEFLAGS += --no-builtin-rules
.SUFFIXES:

# Ensure Homebrew-installed tools are found regardless of caller's PATH
PATH := /opt/homebrew/bin:/usr/local/bin:$(PATH)
export PATH

# -- Colors --------------------------------------------------------------------
COLOR_RESET  := \033[0m
COLOR_BOLD   := \033[1m
COLOR_GREEN  := \033[32m
COLOR_YELLOW := \033[33m
COLOR_BLUE   := \033[34m
COLOR_RED    := \033[31m

# -- Project -------------------------------------------------------------------
PROJECT_NAME := oci-datasafe-siem
VERSION      := $(shell cat VERSION 2>/dev/null || echo "0.0.0")

# -- Directories ---------------------------------------------------------------
BIN_DIR    := bin
DIST_DIR   := dist
TF_MODULES  := terraform/modules/forwarder terraform/modules/alerts terraform/modules/notifications
TF_EXAMPLES := terraform/examples/forwarder terraform/examples/alerts
SINK_DIR    := tools/hec-sink
ALERT_FN    := functions/alert-forwarder

# Tool versions: one list for local runs and CI
include tools.versions
-include .env

# -- Images --------------------------------------------------------------------
IMAGE      ?= dsiem-forwarder
SINK_IMAGE ?= dsiem-hec-sink
ALERT_IMAGE ?= dsiem-alert-forwarder
TFLINT_IMAGE := ghcr.io/terraform-linters/tflint:v$(TFLINT_VERSION)

# -- Tool detection ------------------------------------------------------------
VENV         := .venv
PYTHON       ?= $(VENV)/bin/python
UV           := $(shell PATH="$(PATH)" command -v uv 2>/dev/null)
RUFF         := $(shell PATH="$(PATH)" command -v ruff 2>/dev/null || echo $(VENV)/bin/ruff)
SHELLCHECK   := $(shell PATH="$(PATH)" command -v shellcheck 2>/dev/null)
SHFMT        := $(shell PATH="$(PATH)" command -v shfmt 2>/dev/null)
MARKDOWNLINT := $(shell PATH="$(PATH)" command -v markdownlint 2>/dev/null || \
                         PATH="$(PATH)" command -v markdownlint-cli 2>/dev/null)
TERRAFORM    := $(shell PATH="$(PATH)" command -v terraform 2>/dev/null)
TFLINT       := $(shell PATH="$(PATH)" command -v tflint 2>/dev/null)
HADOLINT     := $(shell PATH="$(PATH)" command -v hadolint 2>/dev/null)
GITLEAKS     := $(shell PATH="$(PATH)" command -v gitleaks 2>/dev/null)
BANDIT       := $(shell PATH="$(PATH)" command -v bandit 2>/dev/null)
DOCKER       := $(shell PATH="$(PATH)" command -v docker 2>/dev/null || \
                         PATH="$(PATH)" command -v podman 2>/dev/null)

V ?=
Q := $(if $(V),,@)

MD_FILES := $(shell git ls-files '*.md' 2>/dev/null; git ls-files --others --exclude-standard '*.md' 2>/dev/null)

# ==============================================================================
# Help
# ==============================================================================

.PHONY: help
help: ## Show available targets
	@echo -e "$(COLOR_BOLD)$(PROJECT_NAME) $(VERSION)$(COLOR_RESET)"
	@echo ""
	@echo "Workflow: make venv, then make lint test build"
	@echo ""
	@echo "Targets:"
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  %s - %s\n", $$1, $$2}'

# ==============================================================================
# Environment
# ==============================================================================

.PHONY: venv lock
# The editable install (--no-deps: the pins above stay authoritative) puts the operator tools
# (state-show, state-set, rejected-list, recount, hec-smoke, sink-compare, trail-report) into $(VENV)/bin.
venv: ## Create .venv with runtime and development dependencies and the operator tools
ifdef UV
	$(Q)$(UV) venv --python $(PYTHON_VERSION) $(VENV)
	$(Q)$(UV) pip install --python $(VENV)/bin/python -r requirements.txt -c constraints.txt pytest==$(PYTEST_VERSION) ruff==$(RUFF_VERSION)
	$(Q)$(UV) pip install --python $(VENV)/bin/python --no-deps -e .
else
	$(Q)python3 -m venv $(VENV)
	$(Q)$(VENV)/bin/pip install -r requirements.txt -c constraints.txt pytest==$(PYTEST_VERSION) ruff==$(RUFF_VERSION)
	$(Q)$(VENV)/bin/pip install --no-deps -e .
endif
	@echo "OK: $(VENV) ready, operator tools in $(VENV)/bin (development and CI installs are version-pinned, not hash-pinned)"

lock: ## Regenerate the hashed requirements locks of the forwarder and function images (needs uv)
	@[ -n "$(UV)" ] || { echo "ERROR: uv not found" >&2; exit 1; }
	$(Q)$(UV) pip compile requirements.txt -c constraints.txt --universal --python-version 3.12 \
		--generate-hashes --no-build --no-annotate -o requirements.lock
	$(Q)cd $(ALERT_FN) && $(UV) pip compile constraints.txt --no-deps --universal --python-version 3.11 \
		--generate-hashes --no-build --no-annotate -o requirements.lock
	@echo "OK: requirements.lock files refreshed"

# ==============================================================================
# Lint
# ==============================================================================

.PHONY: lint lint-python lint-shell lint-markdown lint-terraform lint-container check-version
lint: check-version lint-python lint-shell lint-markdown lint-terraform lint-container ## Run all linters

lint-python: ## ruff check and format check
	$(Q)$(RUFF) check src tests tools functions
	$(Q)$(RUFF) format --check src tests tools functions

lint-shell: ## shellcheck and shfmt on bin/
	@[ -n "$(SHELLCHECK)" ] || { echo "ERROR: shellcheck not found" >&2; exit 1; }
	@[ -n "$(SHFMT)" ] || { echo "ERROR: shfmt not found" >&2; exit 1; }
	$(Q)$(SHELLCHECK) $(BIN_DIR)/*
	$(Q)$(SHFMT) -i 4 -ci -d $(BIN_DIR)/*

lint-markdown: ## markdownlint on all Markdown files
	@[ -n "$(MARKDOWNLINT)" ] || { echo "ERROR: markdownlint not found" >&2; exit 1; }
	$(Q)$(MARKDOWNLINT) $(MD_FILES)

lint-terraform: ## terraform fmt, validate and tflint
	@[ -n "$(TERRAFORM)" ] || { echo "ERROR: terraform not found" >&2; exit 1; }
	$(Q)$(TERRAFORM) fmt -check -recursive terraform
	$(Q)for d in $(TF_MODULES) $(TF_EXAMPLES); do \
		$(TERRAFORM) -chdir=$$d init -input=false -backend=false >/dev/null; \
		$(TERRAFORM) -chdir=$$d validate -no-color >/dev/null || { echo "ERROR: terraform validate $$d" >&2; exit 1; }; \
		echo "OK: validate $$d"; \
	done
ifdef TFLINT
	$(Q)for d in $(TF_MODULES); do (cd $$d && $(TFLINT) --format compact) || exit 1; done
else
	@[ -n "$(DOCKER)" ] || { echo "ERROR: neither tflint nor docker found" >&2; exit 1; }
	$(Q)for d in $(TF_MODULES); do \
		$(DOCKER) run --rm -v "$(CURDIR)/terraform:/data" -w /data/$${d#terraform/} $(TFLINT_IMAGE) --format compact || exit 1; \
	done
endif

lint-container: ## hadolint on all image definitions
	@[ -n "$(HADOLINT)" ] || { echo "ERROR: hadolint not found" >&2; exit 1; }
	$(Q)$(HADOLINT) Containerfile $(SINK_DIR)/Containerfile $(ALERT_FN)/Dockerfile

check-version: ## VERSION, package version, CHANGELOG and file headers agree
	$(Q)grep -q '^__version__ = "$(VERSION)"$$' src/dsiem_forwarder/__init__.py || \
		{ echo "ERROR: src/dsiem_forwarder/__init__.py does not carry $(VERSION)" >&2; exit 1; }
	$(Q)grep -q '^version = "$(VERSION)"$$' pyproject.toml || \
		{ echo "ERROR: pyproject.toml does not carry $(VERSION)" >&2; exit 1; }
	$(Q)grep -q '^## \[$(VERSION)\]' CHANGELOG.md || \
		{ echo "ERROR: CHANGELOG.md has no section for $(VERSION)" >&2; exit 1; }
	$(Q)for f in Makefile $(BIN_DIR)/* Containerfile $(SINK_DIR)/Containerfile $(SINK_DIR)/hecsink.py \
		.github/workflows/ci.yml tools.versions splunk/default/props.conf; do \
		grep -Eq '^# Version\.+: v?$(VERSION)$$' $$f || { echo "ERROR: header of $$f does not carry $(VERSION)" >&2; exit 1; }; \
	done
	@echo "OK: version $(VERSION)"

# ==============================================================================
# Test
# ==============================================================================

.PHONY: test test-python test-terraform
test: test-python test-terraform ## Run all tests

test-python: ## pytest: forwarder, sink, tools, static infrastructure checks
	@command -v "$(PYTHON)" >/dev/null 2>&1 || { echo "ERROR: $(PYTHON) missing, run make venv" >&2; exit 1; }
	$(Q)$(PYTHON) -m pytest -p no:cacheprovider

test-terraform: ## terraform test with a mocked provider
	@[ -n "$(TERRAFORM)" ] || { echo "ERROR: terraform not found" >&2; exit 1; }
	$(Q)for d in $(TF_MODULES); do \
		$(TERRAFORM) -chdir=$$d init -input=false -backend=false >/dev/null; \
		$(TERRAFORM) -chdir=$$d test -no-color || exit 1; \
	done

# ==============================================================================
# Build
# ==============================================================================

.PHONY: build build-forwarder build-sink build-alert
build: build-forwarder build-sink build-alert ## Build all three images

build-alert: ## Build the alert forwarder function image (linux/amd64, the GENERIC_X86 shape)
	@[ -n "$(DOCKER)" ] || { echo "ERROR: docker or podman not found" >&2; exit 1; }
	$(Q)$(DOCKER) build --platform linux/amd64 -f $(ALERT_FN)/Dockerfile -t $(ALERT_IMAGE):$(VERSION) $(ALERT_FN)
	@echo "OK: $(ALERT_IMAGE):$(VERSION)"

build-forwarder: ## Build the forwarder image
	@[ -n "$(DOCKER)" ] || { echo "ERROR: docker or podman not found" >&2; exit 1; }
	$(Q)$(DOCKER) build -f Containerfile --build-arg VERSION=$(VERSION) -t $(IMAGE):$(VERSION) .
	@echo "OK: $(IMAGE):$(VERSION)"

build-sink: ## Build the HEC sink image
	@[ -n "$(DOCKER)" ] || { echo "ERROR: docker or podman not found" >&2; exit 1; }
	$(Q)$(DOCKER) build -f $(SINK_DIR)/Containerfile --build-arg VERSION=$(VERSION) -t $(SINK_IMAGE):$(VERSION) $(SINK_DIR)
	@echo "OK: $(SINK_IMAGE):$(VERSION)"

# ==============================================================================
# Security
# ==============================================================================

.PHONY: secrets scan scan-python scan-terraform
secrets: ## gitleaks on the working tree and on the git history of all refs
	@[ -n "$(GITLEAKS)" ] || { echo "ERROR: gitleaks not found" >&2; exit 1; }
	$(Q)$(GITLEAKS) dir --no-banner --redact . --config .gitleaks.toml
	$(Q)$(GITLEAKS) git --no-banner --redact --config .gitleaks.toml --log-opts=--all .

scan: scan-python scan-terraform ## Static security scans: bandit and trivy config

# Excluded: the sink's tests open urls on the loopback sink they start themselves (bandit B310).
# Low severity findings stay below the gate (-ll): asserts in the forwarder, the random jitter in hec.py,
# and the name of the token environment variable (B105 false positive).
scan-python: ## bandit (medium and higher) on src, functions, tools
ifdef BANDIT
	@$(BANDIT) --version | grep -q 'bandit $(BANDIT_VERSION)$$' || { echo "ERROR: bandit $(BANDIT_VERSION) needed (tools.versions)" >&2; exit 1; }
	$(Q)$(BANDIT) -q -r src functions tools -ll -x $(SINK_DIR)/tests
else ifdef UV
	$(Q)$(UV) tool run bandit@$(BANDIT_VERSION) -q -r src functions tools -ll -x $(SINK_DIR)/tests
else
	@echo "ERROR: neither bandit nor uv found" >&2; exit 1
endif

scan-terraform: ## trivy config on the Terraform modules (pinned image; modules are scanned through the examples)
	@[ -n "$(DOCKER)" ] || { echo "ERROR: docker or podman not found" >&2; exit 1; }
	$(Q)$(DOCKER) run --rm -v "$(CURDIR)/terraform:/work:ro" $(TRIVY_IMAGE) config --quiet --severity HIGH,CRITICAL --exit-code 1 /work

# ==============================================================================
# Cleanup and info
# ==============================================================================

.PHONY: clean status
clean: ## Remove caches and build output
	$(Q)rm -rf $(DIST_DIR) .pytest_cache .ruff_cache $(SINK_DIR)/out
	$(Q)find . -name __pycache__ -type d -prune -not -path './$(VENV)/*' -exec rm -rf {} +
	@echo "OK: cleaned"

status: ## Show version, branch and working tree state
	@echo "version: $(VERSION)"
	@echo "branch: $$(git rev-parse --abbrev-ref HEAD)"
	@git status --short
