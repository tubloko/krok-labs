# Design decisions (public summary)

This is an English summary of the project's recorded decisions. The original day-by-day
decision journal was a private working log and is not published; code comments that cite
"the decisions journal" with a date refer to it. Where a summary below gives a date, it is
the date the decision was recorded.

## What is being built

A personal tool for researching and executing crypto spot strategies. The core is not "AI
predicts the price" but a pipeline:

**Hypothesis → Backtest → Validation → Adversarial review → Live signal → Human confirmation
→ Real trade → Measurement → Learning**

The product is a machine that quickly and honestly separates working ideas from illusions.
It is built for one user; the architecture should not block a multi-user product later, but
none is designed now.

## Stack and structure

- Full stack, code style, domain rules and process: [CONTRIBUTING.md](../CONTRIBUTING.md).
- The web app never talks to Postgres directly; the engine owns the schema (Alembic).
- Next.js for the UI and thin API routes; Python for data, research, backtests, the live
  scanner, the risk engine and orders; PostgreSQL for system state; Docker locally.
- A separate backend service layer (e.g. NestJS) was cut: fewer services is not technical
  debt. Insurance for the future is discipline instead: business logic in its own layer, a
  considered schema, an audit log from day one. No Redis until it is needed.

## Exchange and market

- Binance spot, USDT pairs. No leverage, futures, options or automated withdrawals. A second
  adapter (e.g. Kraken) can plug into the `ExchangeAdapter` interface later.
- Starting universe (configuration): BTC, ETH, SOL, BNB, XRP, ADA, DOGE, LINK. Large, liquid,
  long history, small spreads. Expanded on 2026-11-07 to 24 symbols by deterministic
  criteria (spot USDT, trading, first 1m candle ≤ 2021-01-01, top-100 by quote volume,
  stablecoins/fiat/gold-pegged/wrapped excluded). On 2026-11-09 search was re-aimed at the 8
  majors as the primary target, since every clean pass to date was majors-native.
- Strategy timeframes: 1h and 4h (1d allowed).
- Intended scale: a very small account; the first year validates the process, not income.

## Data (phase 0)

- Source: data.binance.vision for the full history plus the REST API for the daily tail.
- 1m klines are stored and aggregated to 1h/4h (1m is needed to resolve stops inside a bar).
- Storage: immutable parquet files `data/candles/{SYMBOL}/{TF}/{YYYY-MM}.parquet`; Postgres
  holds metadata (coverage, gaps, listing dates) and a small hot window for the scanner/API.
- An untouched final-test set (the most recent ~6 months) lives in a physically separate
  folder that the research pipeline cannot read. Isolation by code, not by promises.
- Integrity checks from day one: gaps are recorded, not silently filled; everything is UTC.
- Later data planes: USDT-M funding (vocabulary v4), open interest (v6), top-trader
  long/short ratios (v7), all from Binance Vision with the same isolation rules.

## Backtesting (phase 1)

- vectorbt (open-source edition) instead of a home-made engine, which would make silent
  look-ahead too easy. Later, every validation check moved to an execution-contract executor
  ([execution-contract.md](execution-contract.md)) that is shared with paper trading and
  proven identical by a parity replay test.
- The first strategy was a hand-written learning baseline (simple mean reversion) to
  calibrate the scales, not to earn: PF 0.66 after costs, as expected.
- Standard report: trades, win rate, average win/loss, result before/after costs, max
  drawdown, profit factor, equity curve. Sharpe is informational only.

## AI pipeline (phase 2)

- A strategy is a filled structure (JSON), never code: universe, timeframe, entry
  conditions, exits (stop / take profit / max hold), position size.
- Conditions come from a bounded **block vocabulary** combined with AND plus one optional OR
  level. Complexity lives in the vocabulary (grows slowly, hand-written, tested once) and
  never in the strategy (always simple). More conditions mean stricter validation.
- One block implementation, two executors: the same block functions drive backtests and the
  live scanner; a parity test is mandatory before anything goes live.
- Data splits: train 2017-08..2024-10, validation 2024-11..2026-04, final test 2026-05+.
  Validation touches are counted; the final test burns on first use.
- Pre-registration: success criteria are fixed before the backtest. Everything is recorded,
  including rejected hypotheses with reasons (for honest multiple-testing accounting) and
  the API cost of every call.
- Generator and adversarial reviewer are different models; the reviewer sees numbers, not a
  pretty description; human approval is always the final gate; a monthly API budget cap
  stops the pipeline when reached.
- No ML price prediction, RL or LLM fine-tuning: signal-to-noise, non-stationarity, and
  black boxes break the review pipeline.

## Validation thresholds (history)

- **v1** (2026-11-05): train PF ≥ 1.3, ≥ 60 trades, max DD ≤ 35%, ≥ 60% profitable
  walk-forward windows, survives ±20% parameter perturbation; cross-asset, regime split and
  the validation period follow.
- **v2-audit** (2026-11-07, after an independent audit found the lone survivor
  indistinguishable from random timing): every gate judges a pooled portfolio over all spec
  symbols; a **null baseline** gate (beat the 95th percentile of seeded random-entry
  strategies) and a **profit concentration** gate were added.
- **v3-exec** (2026-11-08, after a second independent review): validation fills come from
  the execution-contract executor with one shared account, cash-skipped entries and
  entry-candle stops, identical to paper trading.
- **v4** (2026-11-09, after calibration): the funnel was measured with 200 null strategies
  and 150 planted-edge strategies. v1 had near-zero power (a planted 0.4%/trade edge passed
  4% of the time) while admitting no noise. v4: train PF ≥ 1.05, ≥ 40 trades, DD ≤ 50%,
  validation PF ≥ 1.05, all other machinery unchanged; 0 of 200 nulls passed.

## Scanner, signals and paper trading (phase 3)

- The scanner runs strictly after a candle closes and never looks at a forming candle.
- A signal lives until the next candle of its timeframe closes, then expires.
- BUY creates a paper position; SKIP is recorded too (otherwise live statistics are biased).
- Per-strategy paper accounts; a "shadow" mode collects paper-only evidence (no button, no
  money) for hypotheses that failed only the thin validation period, so the exam is extended
  with unseen future data instead of loosening thresholds.

## Real execution (phase 4)

- A deterministic, AI-free risk engine checks every order: balance, strategy enabled,
  signal freshness, position size and total exposure limits, daily loss limit, duplicate
  protection, symbol validity, price sanity. Only a human changes its config.
- Market entry; a stop on the exchange side immediately after the fill; time/condition
  exits by the bot. Exchange constraints (min notional, steps) are simulated in backtests.
- Global kill switch; reconciliation of the database against the exchange on every live
  pass; API keys without withdrawal rights and restricted by IP.
- Every live order is announced by an intent row committed before the exchange call
  (crash safety), with deterministic client order ids.

## Learning loop (phase 5)

- "Expectation vs reality" per strategy: actual slippage and win rate vs the backtest.
- Do not touch a strategy after individual losses: a formal "minimum sample not reached"
  status (~30–50+ trades) instead of willpower.

## Phases and done criteria

| Phase | What | Done when |
|---|---|---|
| 0 | Data foundation | one command downloads/updates every symbol; reads take milliseconds; integrity checked |
| 1 | Manual backtest | an honest report with costs for one simple strategy |
| 2 | AI pipeline | out of ~20 hypotheses the pipeline rejects ~19 by itself and says why |
| 3 | Scanner + paper signals | real signals arrive, the user confirms, virtual positions are tracked |
| 4 | Real orders | a first small real trade goes through the whole chain |
| 5 | Learning loop | live-vs-backtest comparison accumulates automatically |

## Pitfall checklist

- Look-ahead bias: entries always at the next bar's open.
- One-candle shifts when aggregating/merging (Binance open time vs close time): caught by tests.
- Zero-volume candles, maintenance gaps, the listing day: never filled silently.
- Stop and take profit in the same candle: 1m data decides which came first.
- Multiple testing: count attempts, check neighboring parameters, keep a family ledger.
- Survivorship bias: choose the universe as it could have been chosen at the time.
- Duplicate orders on restart/retry: idempotency everywhere.
- Partial fills, rejected orders, "balance almost enough but the fee": normal, handled.
- Small-position economics: a round trip costs ~0.3–1.0%, so an edge must be much larger.

## Research outcome (as of the pause)

See [research-families.md](research-families.md). In short: about 680 hypotheses in 40
families (snapshot 2026-11-09). Most families died at the train gates; several positioning
and trend families reached 6–7 of 8 gates and then died on the held-out validation window
(the "v6–v7 wall": effects that paid in 2021–2024 stopped after 2024-10). Two
representatives passed the one-shot final test on 2026-05-01..2026-11-09; the calm-carry one
was then rejected by the adversarial review, and the base-breakout one was approved for
forward paper trading as its next exam. A registered execution-fidelity experiment
([experiment-001-execution-fidelity.md](experiment-001-execution-fidelity.md)) explicitly
excludes profitability as a success criterion. Research and paper trading are paused.
