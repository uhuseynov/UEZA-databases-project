# =============================================================================
# UEZA Databases Project — Development Makefile
# =============================================================================

SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
MAKEFLAGS += --no-print-directory
.DEFAULT_GOAL := help


# -----------------------------------------------------------------------------
# Environment
# -----------------------------------------------------------------------------

ifneq (,$(wildcard .env))
	include .env
	export
endif


# -----------------------------------------------------------------------------
# Variables
# -----------------------------------------------------------------------------

APP_NAME := ueza-databases-project

UV      := uv
DC      := docker compose
PYTEST  := $(UV) run pytest
RUFF    := $(UV) run ruff

VERSION := $(shell git describe --tags --always --dirty 2>/dev/null || echo "dev")
COMMIT  := $(shell git rev-parse --short HEAD 2>/dev/null || echo "unknown")

APP_HOST         ?= 127.0.0.1
APP_PORT         ?= 8000
MARIADB_USER     ?= ueza
MARIADB_PASSWORD ?= ueza_password
MARIADB_DATABASE ?= ueza_db


# -----------------------------------------------------------------------------
# Colors
# -----------------------------------------------------------------------------

BOLD   := \033[1m
RESET  := \033[0m
GREEN  := \033[32m
BLUE   := \033[34m
YELLOW := \033[33m
RED    := \033[31m
CYAN   := \033[36m


# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------

define confirm
	@printf "$(RED)⚠️  This is a destructive operation. Continue? [y/N] $(RESET)"; \
	read -r ans; \
	if [ "$$ans" != "y" ] && [ "$$ans" != "Y" ]; then \
		printf "$(YELLOW)Aborted.$(RESET)\n"; \
		exit 1; \
	fi
endef


define wait_for_healthy
	@cid=$$($(DC) ps -q $(1)); \
	if [ -z "$$cid" ]; then \
		printf "$(RED)❌ $(1) container not found.$(RESET)\n"; \
		exit 1; \
	fi; \
	attempt=0; \
	while [ $$attempt -lt 60 ]; do \
		status=$$(docker inspect \
			-f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' \
			$$cid 2>/dev/null || true); \
		if [ "$$status" = "healthy" ]; then \
			printf "$(GREEN)✅ $(1) is healthy.$(RESET)\n"; \
			exit 0; \
		fi; \
		if [ "$$status" = "unhealthy" ]; then \
			printf "$(RED)❌ $(1) is unhealthy.$(RESET)\n"; \
			$(DC) logs --tail=50 $(1); \
			exit 1; \
		fi; \
		sleep 1; \
		attempt=$$((attempt + 1)); \
	done; \
	printf "$(RED)❌ Timed out waiting for $(1).$(RESET)\n"; \
	$(DC) logs --tail=50 $(1); \
	exit 1
endef


# -----------------------------------------------------------------------------
# Help
# -----------------------------------------------------------------------------

.PHONY: help
help: ## Shows this help message
	@printf "\n$(BOLD)UEZA Databases Project$(RESET)\n"
	@printf "Usage: make $(CYAN)<command>$(RESET)\n"
	@awk 'BEGIN {FS = ":.*?## "} \
		/^##@/ { \
			printf "\n$(CYAN)%s$(RESET)\n", substr($$0, 5) \
		} \
		/^[a-zA-Z0-9_-]+:.*?## / { \
			printf "  $(GREEN)%-22s$(RESET) %s\n", $$1, $$2 \
		}' $(MAKEFILE_LIST)
	@printf "\n"


# =============================================================================
##@ Development
# =============================================================================

.PHONY: quickstart
quickstart: ## One command: .env, dependencies, MariaDB, 3 articles, then the web app on localhost:8000
	@test -f .env || cp .env.example .env
	@$(MAKE) --no-print-directory setup
	@$(MAKE) --no-print-directory ingest-test
	@printf "$(GREEN)✅ Open http://localhost:$(or $(APP_PORT),8000) and press Search only. Ctrl+C stops the app.$(RESET)\n"
	@$(MAKE) --no-print-directory run


.PHONY: setup
setup: sync hooks ## Sets up locked dependencies and repository Git hooks
	@printf "$(GREEN)✅ Development environment ready.$(RESET)\n"


.PHONY: hooks
hooks: ## Configures repository Git hooks
	@printf "$(BLUE)🪝 Configuring Git hooks...$(RESET)\n"
	@./scripts/setup-hooks.sh


.PHONY: install
install: ## Installs all project dependencies
	@printf "$(BLUE)📦 Installing dependencies...$(RESET)\n"
	@$(UV) sync
	@printf "$(GREEN)✅ Dependencies installed.$(RESET)\n"


.PHONY: sync
sync: ## Synchronizes environment with uv.lock
	@printf "$(BLUE)📦 Synchronizing environment...$(RESET)\n"
	@$(UV) sync --locked
	@printf "$(GREEN)✅ Environment synchronized.$(RESET)\n"


.PHONY: lock
lock: ## Updates uv.lock
	@printf "$(BLUE)🔒 Updating dependency lockfile...$(RESET)\n"
	@$(UV) lock
	@printf "$(GREEN)✅ Lockfile updated.$(RESET)\n"


.PHONY: run
run: ## Runs FastAPI locally with hot reload
	@printf "$(BLUE)🚀 Starting FastAPI...$(RESET)\n"
	@$(UV) run uvicorn src.main:app \
		--host $(APP_HOST) \
		--port $(APP_PORT) \
		--reload


# =============================================================================
##@ Testing
# =============================================================================

.PHONY: test
test: test-unit ## Runs the default test suite


.PHONY: test-unit
test-unit: ## Runs unit tests
	@printf "$(BLUE)🧪 Running unit tests...$(RESET)\n"
	@$(PYTEST) tests/unit
	@printf "$(GREEN)✅ Unit tests passed.$(RESET)\n"


.PHONY: test-integration
test-integration: ## Runs integration tests
	@printf "$(BLUE)🧪 Running integration tests...$(RESET)\n"
	@$(PYTEST) tests/integration
	@printf "$(GREEN)✅ Integration tests passed.$(RESET)\n"


.PHONY: test-all
test-all: ## Runs all tests
	@printf "$(BLUE)🧪 Running all tests...$(RESET)\n"
	@$(PYTEST)
	@printf "$(GREEN)✅ All tests passed.$(RESET)\n"


.PHONY: test-verbose
test-verbose: ## Runs all tests with verbose output
	@$(PYTEST) -vv


# =============================================================================
##@ Evaluation
# =============================================================================

EVAL_RUNS ?= 5

.PHONY: eval
eval: ## Runs the ground-truth evaluation: Recall@K, MRR, latency (EVAL_RUNS=5)
	@$(UV) run python -m src.evaluation run --runs $(EVAL_RUNS)


.PHONY: eval-exact
eval-exact: ## Runs the evaluation with exact search (full scan, no vector index)
	@$(UV) run python -m src.evaluation run --exact --runs $(EVAL_RUNS)


.PHONY: eval-sweep
eval-sweep: ## Measures index recall and latency for several mhnsw_ef_search values
	@$(UV) run python -m src.evaluation ef-sweep


.PHONY: eval-explain
eval-explain: ## Prints the query plans: is the vector index used, with and without filters?
	@$(UV) run python -m src.evaluation explain


# =============================================================================
##@ Ingestion
# =============================================================================

INGEST_CONFIG ?= $(or $(CHUNK_CONFIG),A)
INGEST_CSV ?= $(or $(ARTICLES_CSV_PATH),data/articles.csv)
INGEST_LIMIT ?=
# Extra flags for `make ingest-sync` and `make reindex`, e.g. make ingest-sync ARGS="--limit 5"
ARGS ?=

.PHONY: ingest
ingest: db-up ## Load Wikipedia articles into MariaDB
	@$(UV) run python -m src.ingestion ingest \
		--csv $(INGEST_CSV) \
		--config $(INGEST_CONFIG) \
		$(if $(INGEST_LIMIT),--limit $(INGEST_LIMIT),)

.PHONY: ingest-latest
ingest-latest: db-up ## Ingest latest Wikipedia revisions
	@$(UV) run python -m src.ingestion ingest \
		--csv $(INGEST_CSV) \
		--config $(INGEST_CONFIG) \
		--latest \
		$(if $(INGEST_LIMIT),--limit $(INGEST_LIMIT),)

.PHONY: ingest-check
ingest-check: db-up ## Validate ingested database records
	@$(UV) run python -m src.ingestion check \
		--csv $(INGEST_CSV)

.PHONY: ingest-test
ingest-test: db-up ## Ingest only three articles
	@$(UV) run python -m src.ingestion ingest \
		--csv $(INGEST_CSV) \
		--config $(INGEST_CONFIG) \
		--limit 3

.PHONY: reindex
reindex: db-up ## Rebuilds the vector index (same M; M=32 sets another; ARGS="..." forwards flags)
	@$(UV) run python -m src.ingestion reindex \
		$(if $(M),--m $(M),) \
		$(ARGS)

.PHONY: ingest-sync
ingest-sync: db-up ## Re-ingests the articles that changed on Wikipedia (ARGS="--limit 5 --rebuild-share 0.5")
	@$(UV) run python -m src.ingestion sync \
		--csv $(INGEST_CSV) \
		--config $(INGEST_CONFIG) \
		$(ARGS)

.PHONY: ingest-sync-dry-run
ingest-sync-dry-run: db-up ## Lists the articles that changed on Wikipedia without loading them
	@$(UV) run python -m src.ingestion sync \
		--csv $(INGEST_CSV) \
		--config $(INGEST_CONFIG) \
		--dry-run \
		$(ARGS)


# =============================================================================
##@ Database
# =============================================================================

.PHONY: db-up
db-up: ## Starts only MariaDB and waits until healthy
	@printf "$(BLUE)🐬 Starting MariaDB...$(RESET)\n"
	@$(DC) up -d db
	@$(MAKE) wait-db


.PHONY: wait-db
wait-db: ## Waits until MariaDB is healthy
	@printf "$(YELLOW)⏳ Waiting for MariaDB...$(RESET)\n"
	$(call wait_for_healthy,db)


.PHONY: restore
restore: db-up ## Loads the measured database from the release snapshot, in about a minute (replaces the data)
	@$(UV) run python -m src.ingestion restore --yes $(ARGS)


.PHONY: snapshot-export
snapshot-export: db-up ## Writes the database to snapshot/ueza-snapshot.jsonl.gz and .sha256, for a release
	@$(UV) run python -m src.ingestion export $(ARGS)


.PHONY: db-shell
db-shell: ## Opens a MariaDB shell
	@$(DC) exec db mariadb \
		-u$(MARIADB_USER) \
		-p$(MARIADB_PASSWORD) \
		$(MARIADB_DATABASE)


.PHONY: example
example: db-up ## Runs examples/vector_search.sql: vector search, SQL filters and a transaction on 10 chunks
	@$(DC) exec -T db mariadb --table -vvv \
		-u$(MARIADB_USER) \
		-p$(MARIADB_PASSWORD) \
		$(MARIADB_DATABASE) < examples/vector_search.sql


.PHONY: db-logs
db-logs: ## Tails MariaDB logs
	@$(DC) logs -f db


.PHONY: db-stop
db-stop: ## Stops MariaDB
	@$(DC) stop db


.PHONY: db-reset
db-reset: ## Recreates the MariaDB volume
	$(call confirm)
	@printf "$(RED)🗑️  Resetting MariaDB...$(RESET)\n"
	@$(DC) down
	@docker volume rm -f $${COMPOSE_PROJECT_NAME:-$$(basename "$$PWD")}_mariadb_data >/dev/null 2>&1 || true
	@$(DC) up -d db
	@$(MAKE) wait-db
	@printf "$(GREEN)✅ MariaDB reset complete.$(RESET)\n"


# =============================================================================
##@ Docker
# =============================================================================

.PHONY: up
up: ## Builds and starts the complete application stack
	@printf "$(BLUE)🐳 Starting application stack...$(RESET)\n"
	@$(DC) up -d --build
	@$(MAKE) wait-db
	@$(MAKE) wait-app
	@printf "$(GREEN)✅ Application is running at http://localhost:$(APP_PORT)$(RESET)\n"


.PHONY: wait-app
wait-app: ## Waits until FastAPI is healthy
	@printf "$(YELLOW)⏳ Waiting for FastAPI...$(RESET)\n"
	$(call wait_for_healthy,app)


.PHONY: down
down: ## Stops the application stack while preserving data
	@printf "$(YELLOW)🛑 Stopping application stack...$(RESET)\n"
	@$(DC) down
	@printf "$(GREEN)✅ Application stopped.$(RESET)\n"


.PHONY: down-volumes
down-volumes: ## Stops stack and deletes all project volumes
	$(call confirm)
	@printf "$(RED)🗑️  Removing containers and volumes...$(RESET)\n"
	@$(DC) down -v --remove-orphans
	@printf "$(GREEN)✅ Containers and volumes removed.$(RESET)\n"


.PHONY: restart
restart: ## Restarts the application stack
	@printf "$(YELLOW)🔄 Restarting application stack...$(RESET)\n"
	@$(DC) restart
	@$(MAKE) wait-db
	@$(MAKE) wait-app


.PHONY: build
build: ## Builds application Docker image
	@printf "$(BLUE)🔨 Building Docker image...$(RESET)\n"
	@$(DC) build app
	@printf "$(GREEN)✅ Docker image built.$(RESET)\n"


.PHONY: rebuild
rebuild: ## Rebuilds application image without cache
	@printf "$(BLUE)🔨 Rebuilding Docker image without cache...$(RESET)\n"
	@$(DC) build --no-cache app
	@printf "$(GREEN)✅ Docker image rebuilt.$(RESET)\n"


.PHONY: logs
logs: ## Tails logs from all services
	@$(DC) logs -f


.PHONY: app-logs
app-logs: ## Tails FastAPI logs
	@$(DC) logs -f app


.PHONY: ps
ps: ## Shows container status
	@$(DC) ps


.PHONY: shell
shell: ## Opens a shell inside the application container
	@$(DC) exec app /bin/bash


# =============================================================================
##@ Code quality
# =============================================================================

.PHONY: lint
lint: ## Ruff lint and format check (what the CI Lint job runs, without the docs check)
	@printf "$(BLUE)🔍 Running Ruff lint and format check...$(RESET)\n"
	@$(RUFF) check .
	@$(RUFF) format --check .
	@printf "$(GREEN)✅ Lint and formatting passed.$(RESET)\n"


.PHONY: lint-fix
lint-fix: ## Ruff lint, applying the safe automatic fixes
	@$(RUFF) check --fix .


.PHONY: format-check
format-check: ## Reports files that `ruff format` would change (does not modify anything)
	@$(RUFF) format --check .


.PHONY: format
format: ## Formats all Python files with Ruff (rewrites files)
	@$(RUFF) format .


.PHONY: charts
charts: ## Redraws the README charts (docs/images/*.svg) from the reports in eval/results
	@uv run python scripts/plot_results.py


.PHONY: docs-check
docs-check: ## Checks documentation links, anchors, paths, make targets and setting names
	@python3 scripts/check_docs.py


# =============================================================================
##@ CI
# =============================================================================

.PHONY: check
check: ## Runs local checks before committing: lint, formatting, docs, unit tests
	@$(MAKE) lint
	@$(MAKE) docs-check
	@$(MAKE) test-unit


.PHONY: ci
ci: ## Runs CI checks using locked dependencies
	@printf "$(BLUE)🔍 Running CI checks...$(RESET)\n"
	@$(UV) sync --locked
	@$(RUFF) check .
	@$(RUFF) format --check .
	@python3 scripts/check_docs.py
	@$(PYTEST) tests/unit
	@printf "$(GREEN)✅ CI checks passed.$(RESET)\n"


# =============================================================================
##@ Utilities
# =============================================================================

.PHONY: version
version: ## Prints project version information
	@printf "Project: $(APP_NAME)\n"
	@printf "Version: $(VERSION)\n"
	@printf "Commit:  $(COMMIT)\n"


.PHONY: clean
clean: ## Removes generated Python/cache files
	@printf "$(YELLOW)🧹 Cleaning project...$(RESET)\n"
	@rm -rf \
		.pytest_cache \
		.ruff_cache \
		.mypy_cache \
		.coverage \
		htmlcov
	@find . \
		-type d \
		-name "__pycache__" \
		-prune \
		-exec rm -rf {} +
	@find . \
		-type f \
		-name "*.py[co]" \
		-delete
	@printf "$(GREEN)✅ Clean.$(RESET)\n"