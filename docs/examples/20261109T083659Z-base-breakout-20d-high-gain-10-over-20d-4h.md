# Final test: Base breakout 20d high, gain<=10% over 20d (4h)

> Simulated backtest on historical data; not real money; not a performance claim.

**PASSED — every pre-registered criterion met on the final-test range.**

This exam is spent: under docs/final-test-protocol.md this strategy, and any parameter variation of it, never faces this final-test window again. Journal the result with these numbers whatever the verdict; promotion is a human decision.

- Symbols (one shared account, entries funded in this order): BTCUSDT, ETHUSDT, SOLUSDT, BNBUSDT, XRPUSDT, ADAUSDT, DOGEUSDT, LINKUSDT; timeframe 4h
- Final-test range: 2026-05-01T00:00:00+00:00 .. newest bar opening 2026-11-09T04:00:00+00:00
- Pass criteria (pre-registered, thresholds v4): profit factor ≥ 1.05, ≥ 10 closed trades, max drawdown ≤ 35.0%; after costs (fee 0.10% per side, slippage 0.05% per fill, next-bar-open execution), equity fraction 0.2
- Warm-up: research bars before the cutoff, stitched in front of the final-test bars
- Random seed (bootstrap): 2161430562095618369
- Research data fingerprint (warm-up): 6675f0321b3e5f56
- Final-test data fingerprint: e3ee37f1c085f15a
- Started (UTC): 2026-11-09T08:36:58.948405+00:00
- Finished (UTC): 2026-11-09T08:36:59.082338+00:00

## Evidence

- ok: profit factor 2.51 (required ≥ 1.05)
- ok: 35 closed trades (required ≥ 10)
- ok: max drawdown 5.5% (required ≤ 35.0%)
- total return 17.8%
- entries skipped for lack of free cash: 11

One shared account over 8 symbols; per symbol, its closed trades in that ledger:
- BTCUSDT: 8 trades, profit factor 4.27, net PnL 436.89, 0 entries skipped
- ETHUSDT: 5 trades, profit factor 6.33, net PnL 546.37, 0 entries skipped
- SOLUSDT: 4 trades, profit factor 16.45, net PnL 800.98, 0 entries skipped
- BNBUSDT: 10 trades, profit factor 1.15, net PnL 56.99, 4 entries skipped
- XRPUSDT: 2 trades, profit factor 0.00, net PnL -277.54, 4 entries skipped
- ADAUSDT: 1 trades, profit factor inf, net PnL 89.31, 0 entries skipped
- DOGEUSDT: 0 trades, profit factor n/a, net PnL 0.00, 3 entries skipped
- LINKUSDT: 5 trades, profit factor 1.54, net PnL 129.69, 0 entries skipped
- reported, not gated: bootstrap 95% profit factor interval 1.00 .. 6.78, mean-trade t-statistic 1.78

## Per symbol

| Symbol | Closed trades | Profit factor | Net PnL | Accepted entries | Skipped entries |
|---|---:|---:|---:|---:|---:|
| BTCUSDT | 8 | 4.27 | 436.89 | 8 | 0 |
| ETHUSDT | 5 | 6.33 | 546.37 | 5 | 0 |
| SOLUSDT | 4 | 16.45 | 800.98 | 4 | 0 |
| BNBUSDT | 10 | 1.15 | 56.99 | 10 | 4 |
| XRPUSDT | 2 | 0.00 | -277.54 | 2 | 4 |
| ADAUSDT | 1 | inf | 89.31 | 1 | 0 |
| DOGEUSDT | 0 | n/a | 0.00 | 0 | 3 |
| LINKUSDT | 5 | 1.54 | 129.69 | 5 | 0 |

## Strategy spec

```json
{
  "spec_schema_version": "1",
  "name": "Base breakout 20d high, gain<=10% over 20d (4h)",
  "symbols": [
    "BTCUSDT",
    "ETHUSDT",
    "SOLUSDT",
    "BNBUSDT",
    "XRPUSDT",
    "ADAUSDT",
    "DOGEUSDT",
    "LINKUSDT"
  ],
  "timeframe": "4h",
  "entry": {
    "all": [
      {
        "block": "rolling_extreme",
        "window_candles": 120,
        "kind": "high",
        "operator": "<=",
        "distance_fraction": 0.02
      },
      {
        "block": "price_change",
        "lookback_candles": 120,
        "operator": "<=",
        "threshold_fraction": 0.1
      },
      {
        "block": "price_change",
        "lookback_candles": 120,
        "operator": ">=",
        "threshold_fraction": -0.05
      }
    ]
  },
  "stop_loss_fraction": 0.06,
  "take_profit_fraction": null,
  "max_hold_candles": 30,
  "equity_fraction": 0.2
}
```

## Thresholds used

| Threshold | Value |
|---|---:|
| version | v4 |
| train_minimum_profit_factor | 1.05 |
| train_minimum_trade_count | 40 |
| train_maximum_drawdown_fraction | 0.5 |
| walk_forward_minimum_profitable_window_fraction | 0.6 |
| walk_forward_window_minimum_trade_count | 5 |
| walk_forward_minimum_evaluable_window_count | 6 |
| neighborhood_minimum_profit_factor | 1.0 |
| cross_asset_minimum_profit_factor | 1.0 |
| cross_asset_minimum_profitable_symbol_fraction | 0.4 |
| cross_asset_maximum_drawdown_fraction | 0.6 |
| regime_minimum_trade_count | 10 |
| regime_minimum_profit_factor | 0.8 |
| validation_minimum_profit_factor | 1.05 |
| validation_minimum_trade_count | 10 |
| validation_maximum_drawdown_fraction | 0.35 |
| null_baseline_minimum_quantile | 0.95 |
| null_baseline_simulation_count | 1000 |
| concentration_top_trade_count | 5 |
| concentration_minimum_profit_factor_without_top_trades | 1.0 |
| concentration_maximum_top_trades_share_of_gross_profit | 0.6 |
| concentration_minimum_trade_count | 25 |
