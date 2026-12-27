UV ?= uv

.DEFAULT_GOAL := help
.PHONY: help setup tools tools-coredns tools-tla tools-tck lint test test-dissector tla tla-full \
	planted-bugs lab-gen image lab-up lab-down capture local-up local-down scenarios report \
	brain-eval tck interop-dns draft clean check-all

help: ## show this list
	@grep -hE '^[a-zA-Z0-9%-]+:.*## ' $(MAKEFILE_LIST) | sed -E 's/:.*## /\t/' | expand -t 18

setup: ## install the pinned Python environment
	$(UV) sync --locked

tools: ## CoreDNS, TLA+ tools and the A2A kit into vendor/, checksums checked
	scripts/fetch-tools.sh all

tools-coredns tools-tla tools-tck: tools-%:
	scripts/fetch-tools.sh $*

lint: ## ruff check, ruff format check, mypy
	$(UV) run ruff check
	$(UV) run ruff format --check
	$(UV) run mypy

test: ## unit and property tests (no Docker, no lab, no key)
	$(UV) run pytest -q

test-dissector: ## golden captures read by TShark with wireshark/abrp.lua (needs tshark)
	$(UV) run pytest -q -m dissector

tla: ## the 8 quick TLA+ models, about half a minute (needs java and make tools-tla)
	@$(UV) run python -m abr.checks.p4

tla-full: check-p4 ## all 10 TLA+ models

lab-gen: ## certificates, keys, grants, zones and configs for both labs into run/, all new
	@$(UV) run abr lab gen

image: tools-coredns ## the image of all 12 lab nodes, needs Docker
	docker build --tag abr-node:0.1 --file lab/Dockerfile .

lab-up: ## the lab as 12 containers with a router between them, needs Docker and make image
	@$(UV) run abr lab up --backend clab

lab-down: ## destroy it
	@$(UV) run abr lab down --backend clab

DURATION ?= 10
capture: ## record gw-noc for DURATION seconds into run/capture.pcapng, needs make lab-up
	@$(UV) run abr lab capture --seconds $(DURATION)

local-up: ## the lab as plain processes on loopback addresses, no Docker and no sudo
	@$(UV) run abr lab up --backend local

local-down: ## stop it
	@$(UV) run abr lab down --backend local

BACKEND ?= local
GROUP ?= ci
N ?= 1
scenarios: ## break the lab under load and measure, for example BACKEND=local GROUP=ci N=1
	@$(UV) run abr lab scenario --backend $(BACKEND) --group $(GROUP) --repeat $(N)

report: ## REPORT.md, its chart and the results in the README, all from runs/
	@$(UV) run abr lab report

BRAIN ?= scripted
brain-eval: ## 20 tickets for the ticket brain, BRAIN=claude asks Claude three times and needs a key
	@$(UV) run python -m abr.checks.p11 $(BRAIN)

tck: ## the A2A conformance kit against its own agent, alone and behind three gateways
	@$(UV) run python -m abr.checks.p12 tck

interop-dns: ## the DNS-AID library looks for our gateway (its first run downloads it)
	@$(UV) run python -m abr.checks.p12 dnsaid

DRAFT := draft-shih-agent-border-routing-00
draft: ## the Internet-Draft as text and HTML in build/draft/ (needs kramdown-rfc)
	mkdir -p build/draft
	cd draft && KRAMDOWN_OFFLINE=1 kramdown-rfc $(DRAFT).md > ../build/draft/$(DRAFT).xml
	$(UV) run --group draft xml2rfc --no-network --text --html build/draft/$(DRAFT).xml

planted-bugs: ## 8 bugs, each in its own copy of the core: do the tests find them?
	@$(UV) run python scripts/planted-bugs.py

clean: ## remove build/, run/local/ and TLC's files, never .secrets/ or runs/
	@if [ -d run/local ]; then $(UV) run abr lab down --backend local; fi
	rm -rf build run/local tla/states tla/*_TTrace_*

check-p%: ## acceptance check of one phase, for example make check-p0
	@$(UV) run python -m abr.checks p$*

check-all: ## the check of Phase 13, whose last line is all other phases
	@$(UV) run python -m abr.checks all
