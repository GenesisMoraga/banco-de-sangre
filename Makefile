.DEFAULT_GOAL := help

COMPOSE := docker compose
# Tooling runs as the host user so files written to the bind-mounted source stay editable.
DEV := $(COMPOSE) run --rm --build --user "$$(id -u):$$(id -g)" dev

.PHONY: help up down test lint fmt

help: ## List the available targets
	@grep -E '^[a-z]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "} {printf "  %-6s %s\n", $$1, $$2}'

# The guard keeps an existing .env even under make -B (--always-make).
.env:
	test -e $@ || cp .env.example $@

up: .env ## Build and start PostgreSQL and the API; waits until the API answers HTTP
	$(COMPOSE) up --build --detach --wait db api

down: ## Stop the local stack (the database volume is kept)
	$(COMPOSE) down

test: .env ## Run pytest on PostgreSQL; ARGS="..." passes extra pytest arguments
	$(DEV) pytest $(ARGS)

lint: .env ## Ruff lint and format check, uv lock check, Django checks and pending migrations
	$(DEV) sh -c 'ruff check . && ruff format --check . && uv lock --check && python src/manage.py check && python src/manage.py makemigrations blood_bank --check --dry-run'

fmt: .env ## Apply Ruff safe fixes and formatting
	$(DEV) sh -c 'ruff check --fix . && ruff format .'
