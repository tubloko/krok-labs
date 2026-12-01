# Execution contract

One definition of how a strategy trades, binding for every contour: the research
backtest, every validation gate (including the null-baseline simulations), the
scanner, and paper/live execution. Where an implementation disagrees with this
document, the implementation is the bug — regardless of which contour it lives in
and regardless of green tests. Motivated by the independent review of 2026-11-08,
which found the backtest and paper implementing different trading policies
(re-entry, capital allocation, entry-candle stops): results produced under those
mismatched semantics are classified exploratory.

Versioning: validation runs produced under this contract carry
`thresholds_version: v3-exec`. Everything earlier (v1, v1+hypothesis, v2-audit)
predates the contract and must not be compared against v3-exec numbers without
saying so.

## 1. Definitions

- **Bar `t`** — a closed candle of the strategy's timeframe. Research and the
  scanner only ever see closed bars (domain rule 3).
- **Signal bar** — the bar on whose close the entry condition evaluates true,
  using data up to and including that bar (no look-ahead, domain rule 5).
- **Fill bar** — the bar immediately after the signal bar. All fills caused by a
  signal happen at the fill bar's open.
- **Position lifecycle** — `flat → pending fill → open → flat`. One position per
  symbol at a time; long only; spot.

## 2. Entry

1. A signal on bar `t` is **eligible** iff the symbol is flat at bar `t`'s close
   and no pending fill exists for it. Being flat includes "an exit filled earlier
   on bar `t` or on an earlier bar" — the exit bar itself may be a new signal bar.
2. An eligible signal fills at bar `t+1`'s open, adjusted by slippage (section 5).
3. A signal is valid for exactly one fill opportunity: the open of bar `t+1`. If
   execution misses it (paper: human did not confirm before the next bar opened;
   scanner was down), the signal **expires** and is recorded as expired. It is
   never filled late at a worse-informed price.
4. The research backtest models the systematic policy: every eligible signal is
   confirmed instantly ("auto-confirm"). Human confirmation latency in paper/live
   is an execution deviation to be *measured* (forward metrics / expired-signal
   counts), not a parameter of the research simulation.

## 3. Exits

Stops and targets are anchored to the **actual fill price** of the entry.

1. **Stop loss** at `fill_price × (1 − stop_loss_fraction)`. On every bar of the
   position's life **including the fill bar itself** (after the entry at the
   open): if the bar's open is at or below the stop level, the exit fills at that
   open; otherwise if the bar's low touches the level, the exit fills at the
   level. Slippage then applies.
2. **Take profit** at `fill_price × (1 + take_profit_fraction)`, mirror rules
   (open at/above target → fill at open; high touches → fill at target).
3. **Same-bar ambiguity**: when one bar touches both levels, the stop loss wins —
   the pessimistic reading, since bar OHLC cannot order intra-bar prices. On the
   fill bar this pessimism applies after the entry at the open: an open already
   beyond a level exits at that open.
4. **Time exit**: `max_hold_candles` counts bars of position life starting at the
   fill bar. A position entered at the open of bar `e` that survives its stops
   exits at the open of bar `e + max_hold_candles`, with slippage. (Equivalent to
   the historical convention: exit signal on bar `s + max_hold_candles` for a
   signal bar `s`, executed on the next open.)
5. After an exit fills on bar `x`, the symbol is flat from that moment: bar `x`'s
   close may produce a new eligible signal (re-entry). **No slot reservation**: a
   position closed early by a stop does not block entries until the time-exit bar.
   (This replaces the pre-contract backtest behavior, which kept the symbol
   blocked for the whole scheduled hold window after a stop — the review measured
   this policy difference at ±0.2 PF on the survivor's validation.)
6. **Fill bar of a human fill** (paper/live): a mid-candle human fill is judged on
   post-fill minutes — on its fill bar only the 1-minute candles from the fill's minute to
   the bar's close count (their lowest low and highest high), falling back to the whole
   bar when they cannot be observed; the research executor always fills at the open, so
   its fill bar is the whole bar (fix wave 1b, 2026-11-10).

## 4. Capital — one account, shared

The portfolio is **one account** with one cash balance (research:
`INITIAL_EQUITY` float64; paper/live: the real Decimal balance). Paper scopes the
account per strategy (`paper_accounts`, starting at the configured paper equity);
capital shared across strategies belongs to the phase-4 risk engine.

1. Position size at fill time: `equity_fraction × total account equity` (cash +
   marked value of open positions, marked at the fill bar's open), **capped by
   free cash**. If free cash is less than the computed size, the entry is
   **skipped** and recorded (`skipped_insufficient_cash`); there is no partial
   scaling down and no borrowing. Spot cannot deploy more than 100% — eleven
   simultaneous `equity_fraction: 1.0` positions is not a strategy, it is a
   capital error, and the simulation must refuse it the same way a real account
   would.
2. Same-bar ordering: when several symbols fill on the same bar, allocation
   follows the spec's symbol order. Deterministic by construction (domain
   rule 10).
3. Per-symbol sub-metrics remain reportable, but headline validation metrics
   (PF, drawdown, trade count, null baseline, concentration) are computed on the
   shared-account ledger. (This replaces the pre-contract pooling that gave every
   symbol its own full account — a convention the review showed cannot be
   executed on unleveraged spot.)

## 5. Costs

- Fee: 0.10% of notional per side.
- Slippage: 0.05% adverse per fill — buys fill higher, sells fill lower.
- Identical constants in research and paper; live replaces the slippage model
  with real fills and the difference is measured, never assumed away.

## 6. Restarts and gaps (paper/live)

Catch-up processes closed bars strictly in order. Exits (stops/targets/time) are
evaluated retroactively bar by bar with the same rules as section 3 — a restart
may close a position late in wall-clock time but at the price the rules imply for
the bar that triggered it. Entries are never back-filled: a signal whose fill bar
has already closed expires (section 2.3).

## 7. Conformance

1. **Parity replay test** (required for the contract to count as implemented):
   one historical candle set is driven through (a) the research executor and
   (b) the scanner evaluation + paper state machine in simulated time with
   auto-confirm. Both must produce the identical trade sequence — entry/exit
   bars, fill prices (to the float/Decimal boundary), exit reasons, skips and
   expiries included.
2. The null-baseline simulations must run through the same executor and capital
   rules as the strategy they benchmark — random entries with the spec's exits,
   symbols, sizing and costs on the shared account.
3. Property tests: no fill ever uses information after its bar's open; cash never
   goes negative; a stopped position frees its symbol the same bar; re-running
   any simulation yields byte-identical ledgers.
