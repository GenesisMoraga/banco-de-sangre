.DEFAULT_GOAL := help

COMPOSE := docker compose
# Tooling runs as the host user so files written to the bind-mounted source stay editable.
DEV := $(COMPOSE) run --rm --build --user "$$(id -u):$$(id -g)" dev

.PHONY: help up down test lint fmt defense-demo reset-demo

help: ## List the available targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "} {printf "  %-12s %s\n", $$1, $$2}'

# The guard keeps an existing .env even under make -B (--always-make).
.env:
	test -e $@ || cp .env.example $@

up: .env ## Build and start PostgreSQL, load the demo (bootstrap --demo), the API and maintenance
	$(COMPOSE) up --build --detach --wait db api maintenance

down: ## Stop the local stack (the database volume is kept)
	$(COMPOSE) down

test: .env ## Run pytest on PostgreSQL; ARGS="..." passes extra pytest arguments
	$(DEV) pytest $(ARGS)

lint: .env ## Ruff lint and format check, uv lock check, Django checks and pending migrations
	$(DEV) sh -c 'ruff check . && ruff format --check . && uv lock --check && python src/manage.py check && python src/manage.py makemigrations blood_bank --check --dry-run'

fmt: .env ## Apply Ruff safe fixes and formatting
	$(DEV) sh -c 'ruff check --fix . && ruff format .'

defense-demo: .env ## Defense case on the test database: 30 O- requested, 12 available (prints HTTP)
	$(DEV) pytest -q -s -p no:cacheprovider src/blood_bank/tests/acceptance/test_defense.py

# Destructive: it erases this Compose project's inventory, so it asks for CONFIRM=yes.
reset-demo: .env ## Erase the demo database and load the demo again; requires CONFIRM=yes
	@test "$(CONFIRM)" = yes || { echo "reset-demo erases every inventory row of this Compose project's database, API operations included. Run: make reset-demo CONFIRM=yes"; exit 1; }
	$(COMPOSE) stop api maintenance
	$(COMPOSE) run --rm --build bootstrap python src/manage.py reset_demo --yes
	$(COMPOSE) up --build --detach --wait db api maintenance
