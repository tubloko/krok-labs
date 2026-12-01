# Krok Labs

A research and execution workbench for crypto **spot** strategies (Binance, USDT pairs, no
leverage), built around one idea: a machine that tells working ideas from illusions quickly
and honestly.

```
hypothesis → backtest → validation → adversarial review → signal → human-confirmed trade → measure → learn
```

Strategies are **data, not code**: an AI generator (or a human) fills a strict pydantic spec
from a small vocabulary of indicator blocks, and the same block functions drive the
backtests, the validation suite, the live scanner and the paper/live order lifecycle. No
strategy code is ever generated or `eval`'d.

> **Status: research paused, published as-is for reference.** The pipeline works end to end
> (data → funnel → review → paper/live signals → confirmed orders → monitoring). The honest
> research outcome is that **most hypothesis families failed validation** — see
> [docs/research-families.md](docs/research-families.md). Nothing in this repository is a
> claim that any strategy is profitable.

## Live demo

**[https://krok-labs-demo.vercel.app](https://krok-labs-demo.vercel.app)** (placeholder URL until
the site is deployed). The public site is the web app built in **public analytics mode**: a
read-only research showcase with no login, no engine connection and no trading interface.

- **Overview**: the pipeline from hypothesis to one-shot final test, with how many of the
  40 families got past each step and where the rest died.
- **Families**: a sortable, filterable explorer of all 40 mechanism families, each with a
  detail page (mechanism, members, deepest gate, status, lesson).
- **Methodology**: the data split, every gate, the execution contract and costs, and how the
  funnel itself was calibrated.
- **Examples**: three backtest report views on **synthetic, clearly labelled illustrative
  data** (not results of any real strategy).
- A contact form (posted directly to Formspree) on the overview page.

![Research overview](docs/screenshots/overview.png)

| Families explorer | Illustrative report |
|---|---|
| ![Families explorer](docs/screenshots/families.png) | ![Illustrative backtest report](docs/screenshots/example-report.png) |

The family data is generated from the public ledger
[docs/research-families.md](docs/research-families.md) by
[apps/web/scripts/families-from-ledger.mjs](apps/web/scripts/families-from-ledger.mjs) into
[apps/web/public-data/families.json](apps/web/public-data/families.json); the illustrative
examples come from [apps/web/scripts/illustrative-examples.mjs](apps/web/scripts/illustrative-examples.mjs).
Both files are committed and validated with zod at build time.

In this build the trading cockpit (signals, BUY/SKIP, positions, strategy controls, login and
every `/api` route) is unreachable: the middleware serves an allow-list of analytics pages and
answers 404 for everything else, and the trading layout, login page and API routes refuse on
their own as well. No secret or engine is needed.

Run it locally:

```bash
cd apps/web && pnpm install
DEMO_MODE=1 pnpm build && pnpm exec next start --port 3100   # http://localhost:3100
```

Deploy it to Vercel: import the repository, set the project's **Root Directory** to
`apps/web`, and deploy. [apps/web/vercel.json](apps/web/vercel.json) already builds with
`DEMO_MODE=1`. Set `PUBLIC_SITE_URL` to the final address so the sitemap, canonical URLs and
Open Graph tags point at it. `DEMO_MODE` is a build-time switch: without it, the app is the
private, password-protected operator dashboard, which talks to the engine API and refuses to
start with a missing, short (under 16 characters) or `change-me` placeholder password or
session secret.

## The validation funnel

Every hypothesis is pre-registered (success criteria fixed before the first backtest) and
judged on data it was not built from. The data is split once and physically separated:
train (2017-08 .. 2024-10), validation (2024-11 .. 2026-04) and a final-test set
(2026-05 onward) that only one manual command can read.

| Gate | What it asks |
|---|---|
| Train backtest | Profit factor, trade count and max drawdown after fees (0.10%/side), slippage (0.05%/fill) and next-bar-open execution, on one shared account across all symbols |
| **Null baseline** | Does the strategy beat the 95th percentile of 1,000 seeded random-entry strategies with the same exits and exposure? |
| Profit concentration | Does the edge survive without its top trades, and is it spread across years? |
| **Walk-forward** | Is it profitable in enough rolling out-of-sample windows? |
| **Parameter neighborhood** | Do ±20% perturbations of every parameter keep it from collapsing? |
| Cross-asset | No catastrophe on any of 24 symbols, profitable on most |
| Regime split | Works with BTC both above and below its 200-day average |
| Validation period | Pass on the held-out validation window (touches are counted) |
| Adversarial review | A second model attacks the numbers (not the prose) against a checklist |
| **One-shot final test** | A single, irreversible exam on the untouched final-test period ([protocol](docs/final-test-protocol.md)) |
| Human approval | Always the last gate; live orders need a further explicit confirmation per signal |

The funnel itself was calibrated with synthetic null and planted-edge ("oracle") strategies
(`engine research calibrate`): 0 of 200 random-entry strategies passed. Thresholds changed
only through recorded decisions (v1 → v2-audit → v3-exec → v4), see
[docs/decisions.md](docs/decisions.md).

## Honest outcome

About 680 hypotheses in 40 mechanism families were tested (ledger snapshot 2026-11-09:
660 hypothesis rows in the database; the family table's member counts sum to ~682). Two candidates passed the
whole funnel and the one-shot final test; one of them was later rejected by the adversarial
review. Several families looked strong on training data and then died on the held-out
window. The family ledger records each family's best depth and its one-line lesson:
[docs/research-families.md](docs/research-families.md). Example reports (simulated accounts,
not real money) are in [docs/examples/](docs/examples/).

Small samples, a single validation window and multiple testing mean a final-test pass is
weak evidence; forward paper trading was the next exam, and the project's own registered
experiment ([docs/experiment-001-execution-fidelity.md](docs/experiment-001-execution-fidelity.md))
explicitly does **not** treat profitability as a success criterion.

## Architecture

```
apps/engine   Python 3.12: market data, research, backtests, validation, AI agents,
              scanner, risk engine, exchange adapter, paper/live order lifecycle, HTTP API
apps/web      Next.js 15 (App Router) + React 19: dashboard, signals (BUY/SKIP), positions,
              strategies; talks to the engine API only, never to Postgres
deploy/       production compose stack, Dockerfiles, Caddy, provisioning/backup scripts
docs/         decisions, DB schema, execution contract, final-test protocol, research ledger
data/         parquet market data (not in git; see data/README.md)
```

- **Engine:** uv, ruff, mypy `--strict`, pytest; pandas/numpy/pyarrow; vectorbt (early
  backtests) and an execution-contract executor shared by validation and paper trading;
  pydantic v2 strategy spec; SQLAlchemy 2 + Alembic; FastAPI; ccxt behind a single
  `ExchangeAdapter`; APScheduler; structlog; Anthropic SDK for generation and review.
- **Web:** pnpm, TypeScript strict, Tailwind v4 + shadcn/ui, TanStack Query, zod at every
  boundary, iron-session single-password login, Vitest.
- **Domain rules** (enforced by tests): money is `Decimal` in the execution path; UTC only;
  closed candles only; no look-ahead; research cannot read the final-test data; the risk
  engine is a pure function with 100% branch coverage and mutation testing; every order is
  idempotent (deterministic client order ids, intents committed before the exchange call);
  every state change writes an audit event in the same transaction. Details:
  [CONTRIBUTING.md](CONTRIBUTING.md), [docs/execution-contract.md](docs/execution-contract.md),
  [docs/db-schema.md](docs/db-schema.md).

## Setup

Requirements: [uv](https://docs.astral.sh/uv/), Docker (for Postgres), Node 22.17+ + pnpm (web; the build failed on Node 22.12.0),
optionally [lefthook](https://github.com/evilmartians/lefthook).

```bash
make setup            # engine dependencies
cp .env.example .env  # every setting is documented there; no key is needed for research
make db-up            # Postgres 17 in Docker
make migrate          # database schema
make data-update      # download candle history from data.binance.vision (several GB)
make lint test        # engine + web checks

make web-install
cp apps/web/.env.local.example apps/web/.env.local   # set a password and session secret
uv run --project apps/engine engine api serve &      # engine HTTP API on 127.0.0.1:8777
make web-dev                                          # http://localhost:3000
```

Useful entry points: `engine research add | run | status | show`, `engine research-validate`,
`engine research calibrate`, `engine scanner run-once`, `engine strategy list`
(`uv run --project apps/engine engine --help`). AI generation and review need an Anthropic
API key and are capped by `KROK_AI_MONTHLY_BUDGET_USD`.

Live trading ships **off** three independent ways (risk config flag, no live-enabled
strategy, testnet by default). Read [docs/live-runbook.md](docs/live-runbook.md) before
touching it, and never give an exchange API key withdrawal rights.

Risk limits live in [apps/engine/config/risk.toml](apps/engine/config/risk.toml) and are
conservative by default: 50 USDT per order, a 20 USDT daily loss stop, 10 entries per day, and
an **account-drawdown kill switch** that blocks new entries once live equity falls below
65% of its deposit-adjusted peak (`account_drawdown_kill_fraction = 0.35`). Exits stay
allowed so open positions can always be reduced. Change or disable any limit only as a
deliberate, reviewed commit.

The local Postgres in [docker-compose.yml](docker-compose.yml) is for development only: its
`krok`/`krok` credentials are dev defaults and its port is bound to `127.0.0.1`.

## Disclaimer

This is research software published for educational purposes. **It is not financial
advice, and no performance claim is made or implied.** Backtests and paper results are
simulations with known limitations; past or simulated results do not predict future
returns. Trading crypto assets can lose all of the money involved. If you run any part of
this against a real exchange account, you do so entirely at your own risk.

## License

[MIT](LICENSE). Dependencies keep their own licenses (note: vectorbt is published under
Apache-2.0 with the Commons Clause; it is a dependency, not vendored here).

The generated strategy specs and per-batch rationales are not published. The family ledger
[docs/research-families.md](docs/research-families.md) is the public summary of every
hypothesis family, its best depth and its lesson.
