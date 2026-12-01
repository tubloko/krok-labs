# Contributing and engineering rules

Krok Labs is financial code. Breaking any domain rule below is a bug even when the tests
are green. Design decisions and their rationale live in [docs/decisions.md](docs/decisions.md);
if this file and that one disagree, the decisions file wins and the conflict should be fixed.

## Monorepo layout

```
apps/web      Next.js: UI + thin API routes (auth proxy)
apps/engine   Python: data, research, backtests, scanner, risk engine, orders
docs/         decisions, schema, contracts, protocols, research ledger
data/         parquet market data (gitignored)
  candles/{SYMBOL}/{TF}/{YYYY-MM}.parquet
  funding/ open_interest/ long_short/   USDT-M perpetual series ({SYMBOL}.parquet)
  final-test/                           the untouched exam set; research code never reads it
```

- **The web app never talks to Postgres.** It calls the engine HTTP API only. The engine
  (Alembic) is the sole owner of the schema and migrations.
- No Turborepo/Nx: the root `Makefile` calls the native tools (`uv` in `apps/engine`,
  `pnpm` in `apps/web`). There is no root `package.json`. Web never imports engine code and
  vice versa; they share only the HTTP API and generated types.
- `main` is always working; deploys are `HEAD` of `main`; nothing is versioned.

## Stack

**Engine (Python 3.12):** uv (no pip/poetry/conda), ruff (lint + format), mypy `--strict`,
pytest + pytest-cov, pandas/numpy/pyarrow (no polars), vectorbt (no home-made backtest
engine), pydantic v2 (the strategy spec is the source of truth), pydantic-settings (all
config from env, explicit defaults), SQLAlchemy 2.0 typed + Alembic, FastAPI + uvicorn,
httpx, ccxt (only inside `engine/exchange/adapter.py`), APScheduler, anthropic SDK,
structlog (no `print()`).

**Web (Node 22.17+):** pnpm, Next.js 15 App Router + React 19 (Server Components by
default), TypeScript strict (no `any`), Tailwind CSS v4 + shadcn/ui, TanStack Query, zod at
every boundary, iron-session (single user, password from env), ESLint 9 flat config,
Prettier, Vitest + Testing Library.

**Shared:** Postgres 17 in Docker, lefthook pre-commit (lint, format, typecheck on touched
files), the `Makefile` as the single entry point. New dependencies need a recorded decision.

## Commands

Run everything from the repo root.

| Target | What |
|---|---|
| `make setup` | `uv sync` for the engine |
| `make lint` / `make test` | engine (ruff, mypy, pytest) and web (ESLint, `tsc --noEmit`, Prettier, Vitest); web checks skip with a message until `make web-install` has run |
| `make risk-coverage` | 100% line + branch coverage of `engine.risk` from its own tests |
| `make risk-mutmut` | mutation testing of `engine.risk`; fails if any mutant survives |
| `make db-up` / `make migrate` | local Postgres and migrations |
| `make data-update` / `make data-integrity` | download/extend market data; gap check |
| `make web-install / web-dev / web-build / web-lint / web-test / web-fmt` | web app |

`make lint test` must be green before every commit. Run `make risk-coverage` and
`make risk-mutmut` after any change in `engine/risk/`; a provably equivalent mutant is
excluded with `# pragma: no mutate` and justified in the test module docstring.

Database tests run against the local compose Postgres in a scratch database `krok_test`
that is dropped, recreated and migrated (upgrade → downgrade → upgrade) per run; they skip
when Postgres at `localhost:5432` is unreachable. Never point tests at the `krok` database.

## Domain rules (the most important section)

1. **Money is never a float.** In the execution path (orders, positions, balances, risk
   engine) amounts are `Decimal` in Python and strings/`numeric` in JSON, the API and
   Postgres. Floats are allowed only inside research/backtests; conversion is explicit at
   the boundary.
2. **UTC only.** Timezone-aware datetimes everywhere, `timestamptz` in Postgres, epoch ms in
   parquet. A naive datetime is a bug. Local time exists only when the UI renders.
3. **Live sees closed candles only.** The scanner runs after a candle closes; the forming
   candle never takes part in a condition.
4. **Research never touches `data/final-test/`.** Only the manual one-shot final-test
   command reads it (`engine research final-test`), and tests fail if validation, AI, the
   orchestrator or the scanner can reach that module.
5. **No look-ahead.** Entries fill at the next bar's open after the signal bar; an
   indicator on bar t uses data ≤ t only.
6. **A strategy is a structure, not code.** AI fills a pydantic spec from a bounded block
   vocabulary. Generating or evaluating executable strategy code is forbidden.
7. **The risk engine is a pure deterministic function** `(state, order request) → allow |
   deny(reason)`: no I/O, no AI, 100% coverage, one test per rule.
8. **Idempotency of every write and order.** Every signal/order has a unique key;
   reprocessing with the same key is a no-op; a restart at any moment creates no duplicates.
9. **Audit log.** Every order/position/strategy state change writes an `audit_event` in the
   same transaction as the change.
10. **Deterministic research.** Same input, same result: seeds are fixed and logged, and the
    dataset version is recorded with every backtest.
11. **The execution path fails safe.** On an exchange or network error: record state, stop,
    alert. Never retry blindly; retries are idempotent and explicit.
12. **Secrets only in env.** `.env` is gitignored, `.env.example` is committed and current.
    Exchange API keys never have withdrawal rights.

Live trading specifics: one live-enabled strategy at a time (CLI only); every live order is
announced by a `live_order_intents` row committed before the exchange call and reconciled by
every live pass; a halt stops new entries only, while reconciliation, stop protection and
exits continue. Tests use an in-memory fake exchange, never the network.

## Code style

**Python:** type annotations everywhere, `mypy --strict` clean; pydantic models for all data
crossing a boundary (API, DB, files, AI); pure functions for business logic with I/O at the
edges; no `except Exception: pass` (catch specific errors, log with context, fail loudly,
except where rule 11 applies); structured logs (`log.info("order_placed", symbol=..., qty=...)`);
docstrings only where behavior is not obvious from the signature.

**TypeScript:** `strict: true`; `any`, `as any` and `@ts-ignore` are forbidden unless
justified in a comment; `"use client"` only where there is interactivity; no business logic
in the web app; everything from outside is parsed with zod; amounts and prices from the API
stay strings and are formatted, never parsed into `Number` for arithmetic.

**General:**
- Everything in the repository is in English.
- Self-documenting names; no abbreviations beyond common conventions (`id`, `db`, `url`,
  `api`; `timeframe`, not `tf`; loop indices are fine).
- Comments only where they carry substance: a non-obvious "why", a constraint the code
  cannot show, a reference to a decision. No narrating comments or dead code.

## Testing

- No tests for the sake of tests. A test must catch a real class of errors in behavior that
  matters. Coverage is not a goal in itself (except the risk engine).
- Required: 1m → 1h/4h aggregation (including the off-by-one-candle shift), data integrity
  checks, the semantics of every strategy block, every risk rule, idempotency of signal and
  order writes, and the execution parity replay (validation executor vs scanner + paper).
- Tests are deterministic: no network, no real clock, no order dependence. Candle fixtures
  are small, synthetic and hand-computed.

## Git

Conventional commits (`feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `chore:`), feature
branches `feat/...`, merge after green `make lint test`; never bypass hooks with
`--no-verify`. Only code, configs, migrations and docs are committed: never `data/`, `.env`
files or backtest artifacts.

## Workflow

1. Read the relevant part of `docs/decisions.md` before changing behavior it covers.
2. A change to a recorded decision is discussed first, then recorded, then implemented.
3. After the work: `make lint test` green; document new commands or conventions here.
