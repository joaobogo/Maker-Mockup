SHELL := /bin/bash

.PHONY: help doctor pull brief dry test lint install-cron login
help:       ## show targets
	@grep -hE '^[a-z-]+:.*##' $(MAKEFILE_LIST) | sed 's/:.*##/\t/' | expand -t22
login:      ## one-time Microsoft sign-in
	@./scripts/graph.sh login
doctor:     ## check every credential and source
	@./scripts/doctor.sh
pull:       ## refresh /tmp/brief-input.json only
	@./scripts/brief-pull.sh
dry:        ## pull + run + print (no DM sent)
	@./scripts/brief-now.sh --dry-run
brief:      ## pull + run + send the DM
	@./scripts/brief-now.sh
test:       ## offline test suite (no credentials needed)
	@./tests/run-tests.sh
lint:       ## syntax-check every script
	@for f in scripts/*.sh scripts/lib/*.sh tests/*.sh; do bash -n "$$f" || exit 1; done
	@python3 -m compileall -q lib tests >/dev/null && echo "lint ok"
install-cron: ## schedule 07:30 BRT weekdays
	@./scripts/install-cron.sh
