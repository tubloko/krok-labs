# Database schema

Source of truth for Postgres schema design. Alembic migrations in `apps/engine` implement this; when they diverge, update this document in the same commit.

## Conventions

- Money, prices, quantities: `numeric`, never `float`/`double`. Serialized as strings in JSON.
- Time: `timestamptz`, always UTC. Candle identity is its **open time**.
- Status/enum fields: `text` + `CHECK` constraint (simpler migrations than native enums).
- Flexible payloads (specs, metrics, findings): `jsonb`, validated by pydantic before write.
- Large artifacts (equity curves, trade lists, sweep results) live on disk as parquet; DB stores the path and summary numbers only.
- `audit_events` is append-only; no updates, no deletes.
- Idempotency via `UNIQUE` constraints on natural keys, not via application memory.
- Single user for now: no `users` table. If SaaS happens, a `workspace_id` column gets added across tables in one migration — known, accepted future cost.
- `mode` column (`paper` | `live` | `shadow`) on signals, orders, positions, snapshots: paper trading flows through the same pipeline and tables, never a parallel code path. `shadow` is the shadow paper track (migration 0004): simulated exactly like `paper`, but every signal is confirmed by the scanner at the ticker price instead of by a human, so shadow rows are evidence, never decisions.

## Entity overview

```
hypotheses 1──N strategies 1──N research_runs
                    │              └─ reviews
                    ├──0..1 paper_accounts
                    └──N signals 1──0..1 orders (entry) 1──N fills
                            └──0..1 positions ──N orders (exit/stop)
market_data_status, hot_candles          (market data)
scanner_runs, account_snapshots,
forward_metrics, live_halts,
live_order_intents, live_deposits        (operations)
audit_events                             (append-only log, references everything)
```

## Market data

### market_data_status
Tracks what historical data is downloaded and its health. One row per (symbol, source timeframe). Funding-rate history of the symbol's USDT-M perpetual (parquet `data/funding/{SYMBOL}.parquet`, final-test part under `data/final-test/funding/`) gets its own row with timeframe `funding`; its 5-minute open interest (parquet `data/open_interest/{SYMBOL}.parquet`, final-test part under `data/final-test/open_interest/`, from the Binance Vision daily futures metrics archives) gets one with timeframe `open_interest`; its 5-minute long/short ratios (parquet `data/long_short/{SYMBOL}.parquet`, final-test part under `data/final-test/long_short/`, columns `long_short_time`, `top_trader_position_ratio`, `account_ratio`, `taker_volume_ratio`, cut from the same archive file fetched once for both) get one with timeframe `long_short`.

| column | type | notes |
|---|---|---|
| symbol | text PK part | e.g. `BTCUSDT` |
| timeframe | text PK part | source data is `1m`; `funding` for funding settlements; `open_interest` for 5-minute open interest; `long_short` for 5-minute long/short ratios |
| listed_at | timestamptz | first available candle on exchange; for `funding`, the perpetual's first settlement; for `open_interest` and `long_short`, the first stored row |
| downloaded_through | timestamptz | open time of the newest stored candle (for `funding`, the newest settlement; for `open_interest` and `long_short`, the newest row); null before the first download |
| gaps | jsonb | list of `{start, end, missing_candles}` (ISO 8601 UTC, end exclusive) detected by integrity checks; `funding` rows list intervals longer than the standard 8h as `{start, end, missing_settlements}` (recorded, never filled); `open_interest` and `long_short` rows list holes in the 5-minute grid, including archive days Binance never published, as `{start, end, missing_rows}` (recorded, never filled; a `long_short` hole is also a row without a top-trader position ratio). Open-interest and long/short times are the REST statistics endpoints' stamps (archive `create_time` + 5 minutes) |
| updated_at | timestamptz | |

### hot_candles
Recent candles for the live scanner and UI: seeded with the last 120 days, pruned past 130 days by a daily job (120 days of 4h bars = 720 bars, enough for the scanner's warm-up of any spec needing up to that many bars). Built from 1m data with the same aggregation as the parquet history. Full history stays in parquet, never in Postgres.

| column | type | notes |
|---|---|---|
| symbol | text | PK part |
| timeframe | text | PK part (`1h`, `4h`) — aggregated, closed candles only |
| open_time | timestamptz | PK part |
| open, high, low, close | numeric | |
| volume | numeric | |

## Research

### hypotheses
Every idea the AI (or the user) proposes, including all rejected ones — rejected rows are the defense against re-testing the same idea and the honest record of multiple testing.

| column | type | notes |
|---|---|---|
| id | uuid PK | |
| created_at | timestamptz | |
| source | text | `ai` / `human` |
| title | text | |
| rationale | text | the behavioral/market explanation, required |
| success_criteria | jsonb | pre-registered BEFORE any backtest: min trades, min profit factor after fees, max drawdown cap. Stored as the v1 threshold set; AI hypotheses override the three train thresholds with their own, never looser |
| status | text | `proposed` → `specced` → `testing` → `validated` → `reviewed` → `approved` / `rejected` |
| rejection_reason | text | required when status = `rejected` (enforced by a CHECK constraint, not only in code) |
| ai_model | text | nullable |
| ai_cost_usd | numeric | cumulative generation spend on this hypothesis (review spend lives on `reviews`); the monthly AI budget sums both tables by `created_at` UTC month |

Allowed transitions (enforced in `engine.db.research`, every one audited): `proposed → specced`, `specced → testing`, `testing → validated | rejected`, `validated → reviewed | rejected`, `reviewed → approved | rejected`. Anything else raises; `approved` and `rejected` are final. A hypothesis interrupted mid-run stays `testing` and is resumed explicitly.

### strategies
A concrete, executable rule set derived from a hypothesis. **Spec is immutable once any research run references it** — a change means a new strategy row linked via `parent_id`.

| column | type | notes |
|---|---|---|
| id | uuid PK | |
| hypothesis_id | uuid FK | |
| parent_id | uuid FK nullable | previous version of this strategy |
| name | text | |
| spec | jsonb | the full strategy structure (pydantic-validated): universe, timeframe, entry, exits, stop, sizing, max holding |
| spec_schema_version | text | version of the spec format itself |
| status | text | `candidate` / `approved` / `live` / `paused` / `retired` / `shadow` |
| created_at | timestamptz | |
| live_enabled | boolean | default false (migration 0007): the strategy's signals are `live`, traded on the one real exchange account. Set only by `engine live enable` (audited `strategy_live_enabled` / `strategy_live_disabled`), which requires status `live` and refuses while another strategy is live-enabled; the partial unique index `uq_strategies_single_live_enabled` (`WHERE live_enabled`) enforces at most one in the database too |

Allowed transitions (enforced in `engine.db.strategies`, every one audited as `strategy_status_changed`): `candidate → approved`, `approved → live | retired`, `live → paused`, `paused → live | retired`. `retired` is final. Shadow (migration 0004): `candidate → shadow` happens only through `engine shadow enroll` (`engine.db.shadow.enroll_shadow`), which requires the hypothesis to be `rejected` with exactly `failed validation checks: validation_period` (all five train gates passed, only the validation period failed) and is audited as `shadow_enrolled` with the hypothesis id and reason. The second door, `engine shadow observe --strategy <id> --reason "..."` (`engine.db.shadow.observe_shadow`, decision of 2026-11-10), moves a `candidate` or `live` strategy into shadow whatever its hypothesis's gate history, audited as `strategy_status_changed` with `observation_enrollment: true` and the user's reason; it is refused for a live-enabled strategy, one with an open live position or pending live signal, and one whose paper book is not flat (open paper position or pending paper signal), and an existing paper account becomes its shadow account restarted at its current cash. A shadow strategy is either **enrolled** (the failed-only-validation redesign path: the shadow track extends that exam) or **observed** (a user decision with no evidential claim: its track record licenses none). `shadow → retired` is the only way out. Promotion is not a transition: a shadow track record (`engine shadow status`, ready for review at 30 closed trades) feeds a new human decision outside this lifecycle. The paper-test shortcut (`engine strategy set-status --to live --paper-test`) additionally allows `candidate → live` and nothing else; it is audited as `strategy_paper_test_enabled` with a payload noting that it bypassed the hypothesis lifecycle to verify the paper plumbing.

### research_runs
Every backtest/validation execution. Reproducibility fields are mandatory.

| column | type | notes |
|---|---|---|
| id | uuid PK | |
| strategy_id | uuid FK | |
| kind | text | `backtest` / `walk_forward` / `parameter_sweep` / `robustness` / `final_test` |
| data_split | text | `train` / `validation` / `final_test` |
| data_range | jsonb | `{from, to, symbols, timeframe}` |
| dataset_fingerprint | text | hash of input data files — same fingerprint ⇒ same data. v1: sha256 (first 16 hex) over (path, size, mtime_ns) of every research-area parquet month the suite reads (spec symbols + universe + BTC, spec timeframe); stat only, no content hash |
| random_seed | bigint nullable | null when the run involves no randomness. Thresholds v2-audit: the `train_backtest` (bootstrap interval) and `null_baseline` (random-entry simulations) rows carry the report's seed, derived as the first 63 bits of sha256(dataset_fingerprint + strategy id); every other row is null |
| engine_versions | jsonb | python/vectorbt/pandas/numpy/engine package versions + `engine_commit` (git short sha, `-dirty` with uncommitted changes, null outside a checkout) |
| metrics | jsonb | trades, win_rate, avg_win, avg_loss, total_return, max_drawdown, profit_factor, result after fees |
| artifacts_path | text nullable | parquet with trade list / equity curve; for validation-suite rows, the markdown validation report |
| passed | boolean | against the hypothesis's pre-registered criteria |
| created_at | timestamptz | |

Validation-suite mapping (one row per check that ran; a validation period that was not run gets no row): `train_backtest` → `backtest`/`train`; `null_baseline` and `profit_concentration` → `robustness`/`train`; `walk_forward` → `walk_forward`/`train`; `parameter_neighborhood` → `parameter_sweep`/`train`; `cross_asset` and `regime_split` → `robustness`/`train`; `validation_period` → `backtest`/`validation`. `metrics` carries `check` (the check name), `thresholds_version` and the check's numbers; non-finite floats (a profit factor with no losing trades) are stored as strings (`"inf"`), since jsonb has no Infinity.

Thresholds v2-audit (2026-11-07 audit): every check except `cross_asset` judges the pooled portfolio of all spec symbols — per-symbol backtests (each symbol its own account at the spec's equity_fraction, as the scanner trades), closed trades pooled into one ledger for the trade metrics, per-symbol equity curves summed on the union of bar times (forward-filled; starting cash before a symbol's first bar) for drawdown and return. `data_range.symbols` is the spec's symbols (plus BTC for `regime_split`, the universe for `cross_asset`). Per-symbol numbers are flat metric keys: `train_backtest` and `validation_period` carry `symbols`, `missing_symbols` (spec symbols left out for lack of data), `per_symbol_trade_count_<SYMBOL>`, `per_symbol_profit_factor_<SYMBOL>`, `per_symbol_max_drawdown_fraction_<SYMBOL>`; `walk_forward` carries `per_symbol_profitable_window_count_<SYMBOL>`; `parameter_neighborhood` `per_symbol_worst_profit_factor_<SYMBOL>`; `regime_split` `per_symbol_<regime>_profit_factor_<SYMBOL>`. `train_backtest` also reports (never gates on) `pf_ci_low` / `pf_ci_high` (bootstrap 95% interval of the pooled profit factor, 1000 resamples of trades) and `trade_t_stat` (mean trade PnL over its standard error). `null_baseline` metrics: `strategy_pf`, `null_median_pf`, `null_p95_pf`, `percentile_rank` (share of simulations the strategy beats), `simulation_count` (200; 100 above 8 spec symbols), `undefined_simulation_count`. `profit_concentration` metrics: `trade_count`, `profit_factor_without_top_trades`, `top_trades_share_of_gross_profit`, and per entry year `year_<YYYY>_trade_count` / `year_<YYYY>_pf`.

`cross_asset` metrics also carry `missing_symbols`: a comma-separated list of the universe symbols skipped for lack of research data (empty string when none). Skipped symbols count in neither the numerator nor the denominator (`symbol_count` is the number of symbols judged); the check fails outright when fewer than 4 symbols have data, with `profitable_symbol_fraction` null.

`kind = final_test` runs are allowed **once per strategy** (enforced in code, surfaced in review) — the untouched test set burns on first use.

### reviews
Adversarial AI review of a validated strategy.

| column | type | notes |
|---|---|---|
| id | uuid PK | |
| strategy_id | uuid FK | |
| verdict | text | `pass` / `fail` |
| findings | jsonb | `{summary, findings: [{issue, severity: low/medium/high, evidence}]}`, high severity first; issues come from the review checklist (overfitting, look-ahead, trade count, single-period and regime dependence, parameter fragility, fee sensitivity, cross-asset inconsistency, execution realism) |
| ai_model | text | |
| ai_cost_usd | numeric | |
| created_at | timestamptz | |

## Trading

### signals
One row per strategy trigger. The natural key makes duplicate scanning a no-op.

| column | type | notes |
|---|---|---|
| id | uuid PK | |
| strategy_id | uuid FK | |
| mode | text | `paper` / `live` / `shadow` |
| symbol | text | |
| timeframe | text | |
| signal_candle_open_time | timestamptz | the closed candle that triggered the rule |
| reference_price | numeric | close of the signal candle |
| proposed_quantity | numeric | estimate shown to the human: what equity_fraction of the strategy's paper account equity (open positions marked at their latest close) buys at reference_price + slippage, entry fee included; the fill re-sizes against the account at the fill |
| proposed_notional | numeric | in USDT; proposed_quantity × (reference_price + slippage) |
| stop_price | numeric | |
| take_profit_price | numeric nullable | |
| expires_at | timestamptz | close of the fill candle (the candle after the signal candle): a signal has exactly one fill opportunity (execution contract 2.3) |
| status | text | `pending` → `confirmed` / `skipped` / `expired` / `skipped_insufficient_cash` (migration 0006: BUY attempted, the paper account's free cash could not fund the commitment) / `rejected_by_risk` (migration 0007: a live BUY the risk engine denied; nothing was sent) |
| decided_at | timestamptz nullable | when the user pressed BUY or SKIP, when the fill was skipped for cash, or when the signal was marked expired; null exactly while `pending` (CHECK) |
| UNIQUE | | `(strategy_id, symbol, signal_candle_open_time)` — idempotency |

Confirm and skip are only accepted while `pending` and before `expires_at`; confirm also not before the fill candle opens.

Signals of candles no scanner pass evaluated (scanner down) are recorded by the next pass as created and immediately `expired` (audit payload `missed_by_scanner: true`): entries are never back-filled (execution contract 6).

Skipped and expired signals are kept forever: the learning loop compares outcomes of taken vs not-taken signals.

### orders
Every order we intend to send (or simulate in paper mode), including ones rejected by the risk engine — a rejected order is a recorded decision, not a discarded request.

| column | type | notes |
|---|---|---|
| id | uuid PK | |
| signal_id | uuid FK nullable | entry orders; exit/stop orders link via position_id (entry orders carry position_id too once the position exists) |
| position_id | uuid FK nullable | |
| mode | text | `paper` / `live` / `shadow` |
| exchange | text | `binance` |
| client_order_id | text UNIQUE | our idempotency key, sent to the exchange. Paper: `paper-{signal_id}` / `paper-exit-{position_id}-{reason}`. Live (Binance allows 36 characters of `[A-Za-z0-9._:/-]`, so ids enter as their 22-character base64url form `b64(uuid)`): `le-{b64(signal_id)}` entry, `ls-{b64(position_id)}` protective stop, `lx{code}-{b64(position_id)}` exit sell with code `t` time / `p` take profit / `s` stop (market fallback) / `r` strategy rule / `m` manual |
| exchange_order_id | text nullable | assigned by exchange |
| purpose | text | `entry` / `stop_loss` / `take_profit` / `exit_time` / `exit_rule` / `manual_exit` |
| type | text | `market` / `stop_loss` (the protective stop-market) / `stop_loss_limit` (its fallback, and stops before migration 0009) / `oco` / `limit` |
| side | text | `buy` / `sell` |
| requested_quantity | numeric | |
| requested_price | numeric nullable | |
| status | text | `pending_risk` → `rejected_by_risk` / `submitted` → `partially_filled` → `filled` / `canceled` / `failed` |
| risk_check_result | jsonb nullable | live entry orders (allowed and `rejected_by_risk`): `{verdict, rule, reason, limits, request, state}` — the verdict, the risk.toml values in effect, and every input the rules read, money as strings. Null on paper orders, on live stop/exit orders (sells do not pass the risk engine) and on a live entry reconciled from the exchange after a crash |
| created_at, updated_at | timestamptz | |

### fills
Execution reports from the exchange (or simulated fills in paper mode).

| column | type | notes |
|---|---|---|
| id | uuid PK | |
| order_id | uuid FK | |
| exchange_trade_id | text | UNIQUE with order_id — fill ingestion is idempotent; that unique index also serves lookups by order_id, so there is no separate index |
| price | numeric | |
| quantity | numeric | |
| fee | numeric | |
| fee_asset | text | fees can be charged in BNB, not only USDT |
| executed_at | timestamptz | |

### positions
The living object between entry and exit.

| column | type | notes |
|---|---|---|
| id | uuid PK | |
| strategy_id | uuid FK | |
| signal_id | uuid FK UNIQUE | at most one position per signal |
| mode | text | `paper` / `live` / `shadow` |
| symbol | text | |
| status | text | `opening` / `open` / `closing` / `closed`; `closed` requires closed_at, exit_reason and realized_pnl (CHECK) |
| quantity | numeric | |
| average_entry_price | numeric | from fills |
| stop_price | numeric | |
| take_profit_price | numeric nullable | |
| max_holding_until | timestamptz | open of the candle where the time exit fills: fill candle + max_hold_candles = signal candle open + (max_hold_candles + 1) × timeframe (execution contract 3.4) |
| entry_candle_open_time | timestamptz | the fill candle (signal candle + one timeframe), whatever moment the fill happened; exits are evaluated from this candle on, its own range included (migration 0006, backfilled from the signal) |
| opened_at | timestamptz | wall-clock moment of the fill |
| closed_at | timestamptz nullable | wall-clock moment the exit was booked (later than the exit candle after a scanner catch-up) |
| exit_candle_open_time | timestamptz nullable | the candle whose open or range triggered the exit (for a manual exit, the candle it happened in); the symbol is flat from that candle's close. Null only on rows closed before migration 0006 |
| exit_reason | text nullable | `stop` / `take_profit` / `time` / `strategy_rule` / `manual` |
| realized_pnl | numeric nullable | after fees, in USDT |
| fees_total | numeric | entry fee while open; entry + exit fees once closed |

Paper mode (`engine.trading.paper`, implementing `docs/execution-contract.md` on the paper side): BUY sizes the entry against the strategy's paper account at the fill — commitment = spec equity_fraction × account equity (free cash + open positions marked at the fill moment; positions filled on the same candle count at their cost, so one candle's entries share one equity snapshot) — and when free cash is below the commitment it records the signal `skipped_insufficient_cash` instead. Otherwise it creates a filled market entry order (`client_order_id = paper-{signal_id}`), one fill at the market price + 0.05% slippage with fee = notional × 0.001 in USDT, quantity = commitment / 1.001 / fill rounded down to 1e-8, and an `open` position; the account is debited notional + fee. The exit is a filled market sell (`paper-exit-{position_id}-{exit_reason}`) at the exit price − 0.05% with the same fee model, realized_pnl = (exit − entry) × quantity − both fees, and the account is credited exit notional − exit fee. Exits (stop, take profit, time) follow the executor's rules from the fill candle on; the scanner books exits that fill at an open (time exit, gap through a level) in the pass right after that candle opens, reading the open from the candle's first 1m kline, and otherwise from the closed candle on a later pass. Shadow mode uses the same functions and fee model; its rows carry `mode = shadow`, and its entry is confirmed by actor `scanner` right after the signal is recorded at the ticker price (a failed ticker fetch leaves the signal pending until it expires).

Live mode (`engine.trading.live`, phase 4b): the human BUY of a `live` signal (the API routes it there; the scanner never confirms one) is judged by the risk engine against the real account first, at a quantity of equity_fraction × equity capped at the limits' `max_order_notional_usdt` (fix wave 1b: a small account trades at the cap instead of being denied; the risk engine's notional rule stays the backstop). A denial records the entry order `rejected_by_risk` with its verdict and the signal `rejected_by_risk`, and nothing is sent. An allowed entry is a market buy; the order, one `fills` row per exchange trade (real price, real fee in its own asset) and the position come from the exchange's answer: `average_entry_price` is the real average fill, `quantity` is what was received and can be sold (filled minus a fee paid in the base asset, rounded down to the exchange's quantity step), `fees_total` is the fee valued in USDT. The protective stop follows from the actual fill (stop = fill × (1 − stop_loss_fraction), on the price step) and is a Binance STOP_LOSS stop-market sell (order row: purpose `stop_loss`, type `stop_loss`), so a gap through the stop sells at the market (fix wave 1b); a symbol that refuses the stop-market gets a stop-limit with its limit 2% below the stop (type `stop_loss_limit`, log `stop_market_unsupported`), and a market already through the stop price, where no stop can be placed, is sold at once as a `stop` exit. The stop row is `submitted` while it rests, `filled` when the exchange stopped the position out, `canceled` once an exit took it down (or once it ended with only part of the position sold: that part is a partial exit — fills recorded, the position shrinks, realized_pnl accrues it, audit `live_stop_partially_filled` — and a stop of the next generation protects the rest, without a halt), `failed` when placing it failed — the position is then recorded unprotected (audit `live_position_unprotected`), the live halt is set, and the next live pass (halted or not) places a new stop. Stop client ids carry a generation (`ls-{position}`, then `ls1-`, `ls2-`, …): a stop canceled outside the engine, or resting with the wrong quantity, is replaced under the next generation, never under a reused id. A partially filled entry has its remainder canceled; the filled part is the position. Exits: the stop's own fill, or a market sell for time / take-profit (contract bar rules, a mid-candle fill's fill bar judged on its post-entry minutes; a stop the bar rules say was hit while the stop-limit still rests unfilled after a gap is market-sold too), always after the stop was canceled and the cancel verified. realized_pnl = (exit fill − entry fill) × quantity − both fees in USDT. Before any order is sent its client order id is fetched from the exchange, and a known order is reconciled instead of resent; every order is announced by a `live_order_intents` row committed before the send, and every live pass reconciles the unresolved ones; a pending live signal past expiry is expired only after the exchange confirmed it has no entry order of it. Each pass also reconciles the account per symbol: an open order the engine did not place is flagged (audit `live_unknown_order` on entity `exchange_order`, never canceled), and a base-asset balance below the open positions (after our own unrecorded fills) shrinks or closes them as sold outside the engine (audit `live_externally_reduced`; a closed one gets exit_reason `manual`); while such a position stays open, realized_pnl carries what the outside sale realized so far, net of fees_total.

### paper_accounts
The virtual cash account of one paper or shadow strategy (migration 0006). **Scoped per strategy**: each simulated strategy trades its own account; capital interaction across strategies is out of scope until the phase-4 risk engine.

| column | type | notes |
|---|---|---|
| id | uuid PK | |
| strategy_id | uuid FK UNIQUE | one account per strategy |
| mode | text | `paper` / `shadow` (CHECK) |
| starting_cash | numeric | `KROK_PAPER_EQUITY_USDT` when the account was opened; > 0 (CHECK) |
| cash | numeric | free cash = starting_cash + realized PnL of the strategy's closed simulated positions − (notional + entry fee) of its open ones. An account opened for a strategy with pre-contract positions takes them over by that formula and can start negative (those were sized against a fixed balance without a cash limit); it then funds no entry until it recovers |
| opened_at, updated_at | timestamptz | |
| last_scanned_candle_open_time | timestamptz nullable | newest candle a scanner pass evaluated for the strategy; candles between it and the next pass's newest closed candle were missed (their signals are recorded expired) |

The scanner opens the account (idempotently) before it scans the strategy. Every change is audited on entity `paper_account`: `paper_account_opened` (starting cash, cash, positions taken over) and `paper_account_cash_changed` (reason `entry`/`exit`, position id, amount, cash before/after), in the transaction of the fill. An observation enrollment from `live` writes `paper_account_moved_to_shadow` (previous mode, starting cash and opened_at; new starting cash = cash, opened_at = the enrollment) in the transaction of the status change.

## Operations

### scanner_runs
Heartbeat and observability for the live scanner; "scanner silently dead" must be detectable from data.

| column | type | notes |
|---|---|---|
| id | uuid PK | |
| started_at, finished_at | timestamptz | both required: one row per finished run |
| candle_open_time | timestamptz | which candle close triggered this run: the newest closed 1h candle at the run's start |
| status | text | `ok` / `failed` |
| strategies_evaluated | int | |
| signals_created | int | |
| error | text nullable | |

### forward_metrics
**Best-effort** forward-only log (migration 0005) of data Binance does not keep: open interest has 30 days of history, order-book depth none. Every scanner pass, as its last stage, writes one row per universe symbol for the current UTC hour; the stage never fails the pass. **Holes are expected** (machine asleep, API down, futures API geo-restricted) and every analysis must tolerate them. 8 symbols hourly is about 70k rows a year; no pruning.

| column | type | notes |
|---|---|---|
| symbol | text | PK part |
| captured_at | timestamptz | PK part; the capture moment floored to the UTC hour (the scanner observes at about minute 1), so a rerun within the hour is a no-op (`ON CONFLICT DO NOTHING`, the first observation stands) |
| open_interest | numeric nullable | USDT-M perpetual contracts outstanding, base units (`fapi/v1/openInterest`); null when the futures API failed |
| mid_price | numeric | (best bid + best ask) / 2 of the spot book |
| spread_fraction | numeric | (best ask − best bid) / mid |
| bid_depth_05, ask_depth_05, bid_depth_1, ask_depth_1, bid_depth_2, ask_depth_2 | numeric nullable | USDT value (price × quantity) of resting spot orders within 0.5% / 1% / 2% of mid on that side, boundary inclusive, from a 5000-level book (`api/v3/depth`); null when the fetched side was cut at 5000 levels before reaching the band edge (BTCUSDT's 2% bands), never a partial sum |

`engine forward-metrics status` reports rows, first/last capture and last-7-days coverage per symbol.

### live_halts
A stop of NEW live entries (migration 0007, domain rule 11; narrowed by fix wave 1a, 2026-11-10). Any exchange error or unexpected exchange state in the live order lifecycle sets one, as does `engine live halt "reason"`; while any row has `cleared_at` null, no live entry runs (no confirm, no skip, and the scanner does not scan the live-enabled strategy), but the live pass keeps reconciling order intents, recording stop fills, placing missing stops and executing due exits. Only `engine live resume-after-halt` clears it.

| column | type | notes |
|---|---|---|
| id | uuid PK | |
| created_at | timestamptz | |
| reason | text | the failing stage and error, or the operator's reason |
| cleared_at | timestamptz nullable | null while the halt is in force |

Audited on entity `live_halt`: `live_halt_set` (payload: reason plus the full context — stage, signal/position ids, client order id, and for exchange errors the operation, its arguments, the error and its type; never credentials) and `live_halt_cleared` (reason, set_at, the operator's note).

### live_order_intents
One row per live order the engine is about to send (migration 0008, fix wave 1a), committed BEFORE the exchange call, so a crash between a send and its recording is found by the next live pass instead of at the signal's expiry.

| column | type | notes |
|---|---|---|
| id | uuid PK | |
| client_order_id | text UNIQUE | the order's deterministic client order id (`le-`, `ls{n}-`, `lx?-`) |
| kind | text | `entry` / `stop` / `exit` (CHECK) |
| signal_id | uuid FK nullable | required for an entry (CHECK) |
| position_id | uuid FK nullable | required for a stop or an exit (CHECK) |
| symbol | text | |
| requested_quantity | numeric | |
| created_at | timestamptz | the announcement (or its re-arming) |
| resolved_at | timestamptz nullable | null while nobody knows whether the send reached the exchange; partial index `ix_live_order_intents_unresolved` |
| outcome | text nullable | `recorded` (the send's answer was recorded), `reconciled` (recorded later from the exchange), `partially_filled` (an entry that filled in part, remainder canceled), `failed` (the exchange does not know the id: never placed); null exactly while unresolved (CHECK) |

Every live pass, every confirm and skip, and `engine live status` fetch each unresolved intent by its client order id and record what the exchange says. An entry or exit intent resolved `failed` is re-armed when the same order is attempted again; stop intents never are (each stop placement uses a new generation id). Audited on entity `live_order_intent`: `live_order_intent_created`, `live_order_intent_rearmed`, `live_order_intent_resolved` (outcome).

### live_deposits
Money moved onto (positive) or off (negative, a withdrawal) the live exchange account, recorded by hand right after each transfer with `engine live deposit --amount X [--note "..."]` (migration 0010, fix wave 2). The first row is the initial funding. The live dashboard shows their sum as `deposits_total` and `trading_pnl = equity - deposits_total`; the live account's peak equity (drawdown rule) restates every snapshot by the deposits recorded after it (`engine.trading.live.deposit_adjusted_peak_equity`).

| column | type | notes |
|---|---|---|
| id | uuid PK | |
| amount | numeric | USDT, never 0 (CHECK); negative = withdrawal |
| recorded_at | timestamptz | when it was recorded, which should be right after the transfer lands |
| note | text nullable | |

Audited on entity `live_deposit`: `live_deposit_recorded` (amount, note).

### account_snapshots
Portfolio state for the dashboard's equity curves: one row per scanner pass per mode. Paper and shadow are computed from their simulated accounts (`balances` USDT free = cash, locked = open cost); live (fix wave 2) is read from the exchange — free quote cash plus the open live positions at the tickers, `balances` USDT free = that cash — whenever live trading is configured and a live-enabled strategy or an open live position exists, halted or not. A failed exchange read skips the point.

| column | type | notes |
|---|---|---|
| id | uuid PK | |
| mode | text | `paper` / `live` / `shadow` |
| taken_at | timestamptz | |
| balances | jsonb | per-asset free/locked |
| total_value_usdt | numeric | |

### audit_events
Append-only. Written **in the same DB transaction** as the state change it describes.

| column | type | notes |
|---|---|---|
| id | bigserial PK | |
| occurred_at | timestamptz | |
| actor | text | `user` / `scanner` / `risk_engine` / `order_manager` / `research` / `system` |
| entity_type | text | `signal` / `order` / `position` / `strategy` / `hypothesis` / ... |
| entity_id | uuid | |
| event_type | text | e.g. `signal_confirmed`, `order_submitted`, `risk_rejected`, `strategy_paused` |
| payload | jsonb | before/after values where relevant |

## Deliberately not in the database

- **Full candle history** — parquet on disk; Postgres holds metadata and the hot window.
- **Risk limits and the coin universe** — versioned config files in the repo (reviewed via git), loaded by engine; the DB records which values were in effect inside `risk_check_result` and `audit_events`.
- **Users/auth** — single password via env until SaaS is a real decision.
- **Strategy spec history** — strategies are immutable rows; history is the `parent_id` chain, no separate versions table.
