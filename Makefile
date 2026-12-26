UV ?= uv

.DEFAULT_GOAL := help
.PHONY: help setup lint test check-all

help: ## show this list
	@grep -hE '^[a-zA-Z0-9%-]+:.*## ' $(MAKEFILE_LIST) | sed -E 's/:.*## /\t/' | expand -t 18

setup: ## install the pinned Python environment
	$(UV) sync --locked

lint: ## ruff check, ruff format check, mypy
	$(UV) run ruff check
	$(UV) run ruff format --check
	$(UV) run mypy

test: ## unit and property tests (no Docker, no lab, no key)
	$(UV) run pytest -q

check-p%: ## acceptance check of one phase, for example make check-p0
	@$(UV) run python -m abr.checks p$*

check-all: ## every phase check built so far
	@$(UV) run python -m abr.checks all
