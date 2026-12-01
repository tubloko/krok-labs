# Final test: Quiet carry away from the cliff edge

> Simulated backtest on historical data; not real money; not a performance claim.

**PASSED — every pre-registered criterion met on the final-test range.**

This exam is spent: under docs/final-test-protocol.md this strategy, and any parameter variation of it, never faces this final-test window again. Journal the result with these numbers whatever the verdict; promotion is a human decision.

- Symbols (one shared account, entries funded in this order): BTCUSDT, ETHUSDT, SOLUSDT, BNBUSDT, XRPUSDT, ADAUSDT, DOGEUSDT, LINKUSDT; timeframe 4h
- Final-test range: 2026-05-01T00:00:00+00:00 .. newest bar opening 2026-11-09T04:00:00+00:00
- Pass criteria (pre-registered, thresholds v4): profit factor ≥ 1.05, ≥ 10 closed trades, max drawdown ≤ 35.0%; after costs (fee 0.10% per side, slippage 0.05% per fill, next-bar-open execution), equity fraction 0.1
- Warm-up: research bars before the cutoff, stitched in front of the final-test bars
- Random seed (bootstrap): 3185147603521066266
- Research data fingerprint (warm-up): 6675f0321b3e5f56
- Final-test data fingerprint: e3ee37f1c085f15a
- Started (UTC): 2026-11-09T08:37:11.719989+00:00
- Finished (UTC): 2026-11-09T08:37:11.842186+00:00

## Evidence

- ok: profit factor 1.32 (required ≥ 1.05)
- ok: 126 closed trades (required ≥ 10)
- ok: max drawdown 9.0% (required ≤ 35.0%)
- total return 7.7%
- entries skipped for lack of free cash: 0

One shared account over 8 symbols; per symbol, its closed trades in that ledger:
- BTCUSDT: 27 trades, profit factor 1.02, net PnL 7.11, 0 entries skipped
- ETHUSDT: 25 trades, profit factor 0.93, net PnL -34.94, 0 entries skipped
- SOLUSDT: 13 trades, profit factor 1.35, net PnL 104.94, 0 entries skipped
- BNBUSDT: 31 trades, profit factor 0.89, net PnL -54.56, 0 entries skipped
- XRPUSDT: 15 trades, profit factor 1.15, net PnL 62.88, 0 entries skipped
- ADAUSDT: 3 trades, profit factor inf, net PnL 392.24, 0 entries skipped
- DOGEUSDT: 4 trades, profit factor 2.00, net PnL 127.03, 0 entries skipped
- LINKUSDT: 8 trades, profit factor 2.62, net PnL 165.88, 0 entries skipped
- reported, not gated: bootstrap 95% profit factor interval 0.77 .. 2.01, mean-trade t-statistic 0.99

## Per symbol

| Symbol | Closed trades | Profit factor | Net PnL | Accepted entries | Skipped entries |
|---|---:|---:|---:|---:|---:|
| BTCUSDT | 27 | 1.02 | 7.11 | 27 | 0 |
| ETHUSDT | 25 | 0.93 | -34.94 | 25 | 0 |
| SOLUSDT | 13 | 1.35 | 104.94 | 13 | 0 |
| BNBUSDT | 31 | 0.89 | -54.56 | 31 | 0 |
| XRPUSDT | 15 | 1.15 | 62.88 | 15 | 0 |
| ADAUSDT | 3 | inf | 392.24 | 3 | 0 |
| DOGEUSDT | 4 | 2.00 | 127.03 | 4 | 0 |
| LINKUSDT | 8 | 2.62 | 165.88 | 8 | 0 |

## Strategy spec

```json
{
  "spec_schema_version": "2",
  "name": "Quiet carry away from the cliff edge",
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
        "block": "average_range_fraction",
        "window_candles": 42,
        "operator": "<=",
        "threshold_fraction": 0.015
      },
      {
        "block": "rolling_extreme",
        "window_candles": 180,
        "kind": "low",
        "operator": ">=",
        "distance_fraction": 0.06
      }
    ]
  },
  "stop_loss_fraction": 0.04,
  "take_profit_fraction": null,
  "max_hold_candles": 30,
  "equity_fraction": 0.1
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
