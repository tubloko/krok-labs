# Run all targets from the repo root.
ENGINE := apps/engine
UV_ENGINE := uv run --project $(ENGINE)
WEB := apps/web
PNPM_WEB := pnpm --dir $(WEB)

# Web targets skip with a message until `make web-install` has run, so engine-only
# workflows keep working on a machine without Node.
WEB_READY = $(wildcard $(WEB)/node_modules)
WEB_SKIP = echo "web: skipped, $(WEB)/node_modules is missing (run 'make web-install')"

.PHONY: setup lint fmt test migrate db-up db-down data-update data-integrity \
	engine-lint engine-test risk-coverage risk-mutmut web-install web-dev web-build web-lint web-test web-fmt

setup:
	uv sync --project $(ENGINE)

lint: engine-lint web-lint

engine-lint:
	uv run --project $(ENGINE) ruff format --check $(ENGINE)
	uv run --project $(ENGINE) ruff check $(ENGINE)
	uv run --project $(ENGINE) mypy --config-file $(ENGINE)/pyproject.toml $(ENGINE)/src $(ENGINE)/tests

fmt: web-fmt
	uv run --project $(ENGINE) ruff format $(ENGINE)
	uv run --project $(ENGINE) ruff check --fix $(ENGINE)

test: engine-test web-test

engine-test:
	uv run --project $(ENGINE) pytest $(ENGINE)/tests

# Domain rule 7: the risk engine needs 100% line and branch coverage from its own tests.
risk-coverage:
	uv run --project $(ENGINE) pytest $(ENGINE)/tests/test_risk_engine.py \
		--cov=engine.risk --cov-branch --cov-report=term-missing --cov-fail-under=100

# Mutation testing of engine.risk ([tool.mutmut] in apps/engine/pyproject.toml), from a
# clean workspace; fails when any mutant is not killed (mutmut results lists those).
risk-mutmut:
	cd $(ENGINE) && rm -rf mutants && uv run mutmut run
	@cd $(ENGINE) && not_killed="$$(uv run mutmut results)"; \
	if [ -n "$$not_killed" ]; then \
		echo "$$not_killed"; echo "risk-mutmut: mutants not killed"; exit 1; \
	fi; echo "risk-mutmut: every mutant killed"

web-install:
	$(PNPM_WEB) install --frozen-lockfile

web-dev:
	@if [ -n "$(WEB_READY)" ]; then $(PNPM_WEB) dev; else $(WEB_SKIP); exit 1; fi

web-build:
	@if [ -n "$(WEB_READY)" ]; then $(PNPM_WEB) build; else $(WEB_SKIP); exit 1; fi

web-lint:
	@if [ -n "$(WEB_READY)" ]; then \
		$(PNPM_WEB) lint && $(PNPM_WEB) typecheck && $(PNPM_WEB) format:check; \
	else $(WEB_SKIP); fi

web-test:
	@if [ -n "$(WEB_READY)" ]; then $(PNPM_WEB) test; else $(WEB_SKIP); fi

web-fmt:
	@if [ -n "$(WEB_READY)" ]; then $(PNPM_WEB) format; else $(WEB_SKIP); fi

db-up:
	docker compose up -d postgres

db-down:
	docker compose down

migrate:
	uv run --project $(ENGINE) alembic -c $(ENGINE)/alembic.ini upgrade head

data-update:
	$(UV_ENGINE) engine data-update

data-integrity:
	$(UV_ENGINE) engine data-integrity
