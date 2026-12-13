.DEFAULT_GOAL := help
SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c

UV ?= uv

.PHONY: help setup check lint format typecheck test test-integration cluster-up cluster-down cluster-smoke grafana demo demo-down shop agent-access eval

help: ## Show available targets
	@grep -E '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  %-14s %s\n", $$1, $$2}'

setup: ## Install dependencies with uv and the pre-commit hooks
	$(UV) sync --locked
	$(UV) run pre-commit install

check: lint typecheck test ## Run ruff, mypy --strict and pytest (run before every PR)

lint: ## Lint and check formatting with ruff
	$(UV) run ruff check .
	$(UV) run ruff format --check .

format: ## Auto-fix lint issues and format the code
	$(UV) run ruff check --fix .
	$(UV) run ruff format .

typecheck: ## Type-check with mypy --strict
	$(UV) run mypy

test: ## Run the test suite
	$(UV) run pytest

test-integration: agent-access ## Run the integration tests against kind-veil (needs cluster-up and demo)
	$(UV) run pytest -m integration tests/integration

cluster-up: ## Create the kind cluster (kind-veil) and install the observability stack
	scripts/cluster.sh up

cluster-down: ## Delete the kind cluster and check nothing is left behind
	scripts/cluster.sh down

cluster-smoke: ## Send test traces, logs and metrics and check they reach Grafana
	scripts/cluster.sh smoke

grafana: ## Port-forward Grafana to http://127.0.0.1:3000
	scripts/cluster.sh grafana

demo: ## Install the OpenTelemetry Demo (namespace shop) and check its telemetry
	scripts/cluster.sh demo

demo-down: ## Uninstall the OpenTelemetry Demo
	scripts/cluster.sh demo-down

shop: ## Port-forward the demo shop to http://127.0.0.1:8080
	scripts/cluster.sh shop

agent-access: ## Apply the agent's read-only RBAC and write its kubeconfig to .veil/
	scripts/cluster.sh agent-access

eval: ## Run the evaluation harness and write results to results/ (F1-08)
	@echo "eval is not implemented yet: see issue F1-08 (evaluation harness and baseline)." >&2
	@exit 1
