# Validation: Base breakout 20d high, gain<=10% over 20d (4h)

> Simulated backtest on historical data; not real money; not a performance claim.

**PASSED** — every check met its pre-registered threshold.

- Symbols (one shared account, entries funded in this order): BTCUSDT, ETHUSDT, SOLUSDT, BNBUSDT, XRPUSDT, ADAUSDT, DOGEUSDT, LINKUSDT; timeframe 4h
- Train: 2017-08-17 .. 2024-11-01 (end exclusive)
- Validation: 2024-11-01 .. 2026-05-01 (end exclusive)
- Thresholds: v4
- Random seed (bootstrap, null baseline): 6862182673365094090
- Started (UTC): 2026-11-09T08:29:10.708573+00:00
- Finished (UTC): 2026-11-09T08:29:27.752943+00:00

## Checks

| # | Check | Result | Key numbers |
|---:|---|---|---|
| 1 | train_backtest | pass | trade_count 314, profit_factor 1.62, max_drawdown_fraction 17.2%, total_return_fraction 183.9%, win_rate 46.2%, symbols BTCUSDT, ETHUSDT, SOLUSDT, BNBUSDT, XRPUSDT, ADAUSDT, DOGEUSDT, LINKUSDT, missing_symbols , skipped_entry_count 165, skipped_entries_by_symbol BTCUSDT 11, ETHUSDT 14, SOLUSDT 18, BNBUSDT 26, XRPUSDT 3, ADAUSDT 29, DOGEUSDT 33, LINKUSDT 31, per_symbol_trade_count_BTCUSDT 89, per_symbol_profit_factor_BTCUSDT 1.77, per_symbol_net_pnl_BTCUSDT 5280.12, per_symbol_trade_count_ETHUSDT 55, per_symbol_profit_factor_ETHUSDT 1.92, per_symbol_net_pnl_ETHUSDT 4201.76, per_symbol_trade_count_SOLUSDT 20, per_symbol_profit_factor_SOLUSDT 0.82, per_symbol_net_pnl_SOLUSDT -615.86, per_symbol_trade_count_BNBUSDT 45, per_symbol_profit_factor_BNBUSDT 1.57, per_symbol_net_pnl_BNBUSDT 1803.47, per_symbol_trade_count_XRPUSDT 35, per_symbol_profit_factor_XRPUSDT 1.35, per_symbol_net_pnl_XRPUSDT 1099.51, per_symbol_trade_count_ADAUSDT 28, per_symbol_profit_factor_ADAUSDT 1.46, per_symbol_net_pnl_ADAUSDT 1365.60, per_symbol_trade_count_DOGEUSDT 16, per_symbol_profit_factor_DOGEUSDT 3.45, per_symbol_net_pnl_DOGEUSDT 4385.17, per_symbol_trade_count_LINKUSDT 26, per_symbol_profit_factor_LINKUSDT 1.28, per_symbol_net_pnl_LINKUSDT 1110.62, pf_ci_low 1.20, pf_ci_high 2.18, trade_t_stat 2.90 |
| 2 | null_baseline | pass | strategy_pf 1.62, simulation_count 1000, undefined_simulation_count 0, null_median_pf 1.11, null_p95_pf 1.39, percentile_rank 1.00 |
| 3 | profit_concentration | pass | trade_count 314, profit_factor_without_top_trades 1.34, top_trades_share_of_gross_profit 0.18, year_2017_trade_count 4, year_2017_pf 0.69, year_2018_trade_count 19, year_2018_pf 0.81, year_2019_trade_count 34, year_2019_pf 2.75, year_2020_trade_count 48, year_2020_pf 3.54, year_2021_trade_count 33, year_2021_pf 0.84, year_2022_trade_count 44, year_2022_pf 1.62, year_2023_trade_count 80, year_2023_pf 1.51, year_2024_trade_count 52, year_2024_pf 1.53 |
| 4 | walk_forward | pass | window_count 14, evaluable_window_count 14, excluded_window_count 0, excluded_window_reasons , profitable_window_count 10, profitable_window_fraction 71.4%, per_symbol_profitable_window_count_BTCUSDT 10, per_symbol_profitable_window_count_ETHUSDT 10, per_symbol_profitable_window_count_BNBUSDT 7, per_symbol_profitable_window_count_XRPUSDT 5, per_symbol_profitable_window_count_ADAUSDT 3, per_symbol_profitable_window_count_LINKUSDT 4, per_symbol_profitable_window_count_DOGEUSDT 1, per_symbol_profitable_window_count_SOLUSDT 1 |
| 5 | parameter_neighborhood | pass | variant_count 16, collapsed_variant_count 0, worst_profit_factor 1.44, per_symbol_worst_profit_factor_BTCUSDT 1.61, per_symbol_worst_profit_factor_ETHUSDT 1.28, per_symbol_worst_profit_factor_SOLUSDT 0.57, per_symbol_worst_profit_factor_BNBUSDT 1.20, per_symbol_worst_profit_factor_XRPUSDT 1.15, per_symbol_worst_profit_factor_ADAUSDT 1.03, per_symbol_worst_profit_factor_DOGEUSDT 1.05, per_symbol_worst_profit_factor_LINKUSDT 0.65 |
| 6 | cross_asset | pass | symbol_count 24, missing_symbols , profitable_symbol_count 17, catastrophic_symbol_count 0, profitable_symbol_fraction 70.8% |
| 7 | regime_split | pass | above_sma_trade_count 184, above_sma_profit_factor 1.43, below_sma_trade_count 125, below_sma_profit_factor 2.08, undefined_trade_count 5, undefined_profit_factor 0.48, per_symbol_above_sma_profit_factor_BTCUSDT 2.08, per_symbol_below_sma_profit_factor_BTCUSDT 1.39, per_symbol_undefined_profit_factor_BTCUSDT 0.00, per_symbol_above_sma_profit_factor_ETHUSDT 1.76, per_symbol_below_sma_profit_factor_ETHUSDT 2.52, per_symbol_undefined_profit_factor_ETHUSDT 0.83, per_symbol_above_sma_profit_factor_SOLUSDT 0.81, per_symbol_below_sma_profit_factor_SOLUSDT 0.85, per_symbol_undefined_profit_factor_SOLUSDT n/a, per_symbol_above_sma_profit_factor_BNBUSDT 1.25, per_symbol_below_sma_profit_factor_BNBUSDT 2.71, per_symbol_undefined_profit_factor_BNBUSDT n/a, per_symbol_above_sma_profit_factor_XRPUSDT 0.65, per_symbol_below_sma_profit_factor_XRPUSDT 2.59, per_symbol_undefined_profit_factor_XRPUSDT n/a, per_symbol_above_sma_profit_factor_ADAUSDT 1.41, per_symbol_below_sma_profit_factor_ADAUSDT 1.53, per_symbol_undefined_profit_factor_ADAUSDT n/a, per_symbol_above_sma_profit_factor_DOGEUSDT 2.03, per_symbol_below_sma_profit_factor_DOGEUSDT 6.40, per_symbol_undefined_profit_factor_DOGEUSDT n/a, per_symbol_above_sma_profit_factor_LINKUSDT 1.12, per_symbol_below_sma_profit_factor_LINKUSDT 1.83, per_symbol_undefined_profit_factor_LINKUSDT n/a |
| 8 | validation_period | pass | trade_count 85, profit_factor 1.51, max_drawdown_fraction 14.3%, total_return_fraction 25.2%, win_rate 49.4%, symbols BTCUSDT, ETHUSDT, SOLUSDT, BNBUSDT, XRPUSDT, ADAUSDT, DOGEUSDT, LINKUSDT, missing_symbols , skipped_entry_count 125, skipped_entries_by_symbol BTCUSDT 0, ETHUSDT 2, SOLUSDT 27, BNBUSDT 34, XRPUSDT 3, ADAUSDT 21, DOGEUSDT 15, LINKUSDT 23, per_symbol_trade_count_BTCUSDT 22, per_symbol_profit_factor_BTCUSDT 0.97, per_symbol_net_pnl_BTCUSDT -40.40, per_symbol_trade_count_ETHUSDT 12, per_symbol_profit_factor_ETHUSDT 1.85, per_symbol_net_pnl_ETHUSDT 640.61, per_symbol_trade_count_SOLUSDT 3, per_symbol_profit_factor_SOLUSDT 0.49, per_symbol_net_pnl_SOLUSDT -98.23, per_symbol_trade_count_BNBUSDT 24, per_symbol_profit_factor_BNBUSDT 1.08, per_symbol_net_pnl_BNBUSDT 91.03, per_symbol_trade_count_XRPUSDT 10, per_symbol_profit_factor_XRPUSDT 1.28, per_symbol_net_pnl_XRPUSDT 189.06, per_symbol_trade_count_ADAUSDT 5, per_symbol_profit_factor_ADAUSDT 4.96, per_symbol_net_pnl_ADAUSDT 1253.75, per_symbol_trade_count_DOGEUSDT 4, per_symbol_profit_factor_DOGEUSDT 4.29, per_symbol_net_pnl_DOGEUSDT 493.64, per_symbol_trade_count_LINKUSDT 5, per_symbol_profit_factor_LINKUSDT 0.98, per_symbol_net_pnl_LINKUSDT -12.55 |

## 1. train_backtest — pass

- ok: profit factor 1.62 (required ≥ 1.05)
- ok: 314 closed trades (required ≥ 40)
- ok: max drawdown 17.2% (required ≤ 50.0%)
- total return 183.9%
- entries skipped for lack of free cash: 165

One shared account over 8 symbols; per symbol, its closed trades in that ledger:
- BTCUSDT: 89 trades, profit factor 1.77, net PnL 5,280.12, 11 entries skipped
- ETHUSDT: 55 trades, profit factor 1.92, net PnL 4,201.76, 14 entries skipped
- SOLUSDT: 20 trades, profit factor 0.82, net PnL -615.86, 18 entries skipped
- BNBUSDT: 45 trades, profit factor 1.57, net PnL 1,803.47, 26 entries skipped
- XRPUSDT: 35 trades, profit factor 1.35, net PnL 1,099.51, 3 entries skipped
- ADAUSDT: 28 trades, profit factor 1.46, net PnL 1,365.60, 29 entries skipped
- DOGEUSDT: 16 trades, profit factor 3.45, net PnL 4,385.17, 33 entries skipped
- LINKUSDT: 26 trades, profit factor 1.28, net PnL 1,110.62, 31 entries skipped
- reported, not gated: bootstrap 95% profit factor interval 1.20 .. 2.18, mean-trade t-statistic 2.90

## 2. null_baseline — pass

Strategy profit factor 1.62 ≥ the 95% quantile of random-entry timing (1.39); it beats 99.9% of the simulations.

- 1000 simulations on the same shared account: same symbols, entry counts per symbol, costs, stop, take profit, holding time and sizing; entry bars drawn at random
- null median profit factor 1.11

## 3. profit_concentration — pass

- ok: profit factor without the top 5 trades 1.34 (required ≥ 1.00)
- ok: top 5 trades carry 17.6% of gross profit (required ≤ 60.0%)

Per year of entry:
- 2017: 4 trades, profit factor 0.69
- 2018: 19 trades, profit factor 0.81
- 2019: 34 trades, profit factor 2.75
- 2020: 48 trades, profit factor 3.54
- 2021: 33 trades, profit factor 0.84
- 2022: 44 trades, profit factor 1.62
- 2023: 80 trades, profit factor 1.51
- 2024: 52 trades, profit factor 1.53

## 4. walk_forward — pass

10 of 14 evaluable windows profitable (71.4%; required ≥ 60.0%).
No window excluded.

- 2017-08-01 .. 2018-08-01: not profitable; 14 trades, profit factor 0.62, return -4.4%
- 2018-02-01 .. 2019-02-01: not profitable; 19 trades, profit factor 0.81, return -2.5%
- 2018-08-01 .. 2019-08-01: profitable; 31 trades, profit factor 3.27, return 28.9%
- 2019-02-01 .. 2020-02-01: profitable; 40 trades, profit factor 3.43, return 40.0%
- 2019-08-01 .. 2020-08-01: profitable; 42 trades, profit factor 4.68, return 54.5%
- 2020-02-01 .. 2021-02-01: profitable; 41 trades, profit factor 3.12, return 41.3%
- 2020-08-01 .. 2021-08-01: profitable; 31 trades, profit factor 1.05, return 5.3%
- 2021-02-01 .. 2022-02-01: not profitable; 34 trades, profit factor 0.80, return -5.5%
- 2021-08-01 .. 2022-08-01: not profitable; 35 trades, profit factor 0.81, return -4.6%
- 2022-02-01 .. 2023-02-01: profitable; 53 trades, profit factor 2.48, return 36.7%
- 2022-08-01 .. 2023-08-01: profitable; 75 trades, profit factor 1.42, return 20.0%
- 2023-02-01 .. 2024-02-01: profitable; 75 trades, profit factor 1.01, return 0.3%
- 2023-08-01 .. 2024-08-01: profitable; 65 trades, profit factor 1.80, return 25.6%
- 2024-02-01 .. 2024-11-01: profitable; 47 trades, profit factor 1.92, return 14.9%

## 5. parameter_neighborhood — pass

All 16 variants keep profit factor ≥ 1.00.

- entry.all[0].window_candles x0.8 (120 → 96): holds; 397 trades, profit factor 1.44
- entry.all[0].window_candles x1.2 (120 → 144): holds; 231 trades, profit factor 1.93
- entry.all[0].distance_fraction x0.8 (0.02 → 0.016): holds; 282 trades, profit factor 1.45
- entry.all[0].distance_fraction x1.2 (0.02 → 0.024): holds; 350 trades, profit factor 1.68
- entry.all[1].lookback_candles x0.8 (120 → 96): holds; 305 trades, profit factor 1.78
- entry.all[1].lookback_candles x1.2 (120 → 144): holds; 323 trades, profit factor 1.76
- entry.all[1].threshold_fraction x0.8 (0.1 → 0.08): holds; 274 trades, profit factor 1.62
- entry.all[1].threshold_fraction x1.2 (0.1 → 0.12): holds; 352 trades, profit factor 1.56
- entry.all[2].lookback_candles x0.8 (120 → 96): holds; 314 trades, profit factor 1.62
- entry.all[2].lookback_candles x1.2 (120 → 144): holds; 299 trades, profit factor 1.72
- entry.all[2].threshold_fraction x0.8 (-0.05 → -0.04): holds; 314 trades, profit factor 1.62
- entry.all[2].threshold_fraction x1.2 (-0.05 → -0.06): holds; 314 trades, profit factor 1.62
- stop_loss_fraction x0.8 (0.06 → 0.048): holds; 327 trades, profit factor 1.49
- stop_loss_fraction x1.2 (0.06 → 0.072): holds; 310 trades, profit factor 1.66
- max_hold_candles x0.8 (30 → 24): holds; 339 trades, profit factor 1.68
- max_hold_candles x1.2 (30 → 36): holds; 302 trades, profit factor 1.62

## 6. cross_asset — pass

17 of 24 symbols with profit factor ≥ 1.00 (70.8%; required ≥ 40.0%).
No symbol exceeds 60.0% max drawdown.
Every universe symbol has research data.

- BTCUSDT: 92 trades, profit factor 1.66, max drawdown 30.4%, return 304.9%
- ETHUSDT: 57 trades, profit factor 1.58, max drawdown 26.5%, return 180.6%
- SOLUSDT: 23 trades, profit factor 1.00, max drawdown 39.9%, return 0.2%
- BNBUSDT: 49 trades, profit factor 1.42, max drawdown 37.7%, return 47.0%
- XRPUSDT: 36 trades, profit factor 1.40, max drawdown 26.9%, return 43.1%
- ADAUSDT: 34 trades, profit factor 1.46, max drawdown 35.6%, return 42.0%
- DOGEUSDT: 23 trades, profit factor 2.64, max drawdown 27.0%, return 237.0%
- LINKUSDT: 34 trades, profit factor 1.21, max drawdown 37.0%, return 38.9%
- ZECUSDT: 35 trades, profit factor 1.57, max drawdown 40.7%, return 98.2%
- NEARUSDT: 13 trades, profit factor 1.64, max drawdown 19.1%, return 34.3%
- ONEUSDT: 22 trades, profit factor 0.70, max drawdown 47.5%, return -20.7%
- UNIUSDT: 17 trades, profit factor 0.82, max drawdown 27.1%, return -10.4%
- TRXUSDT: 79 trades, profit factor 1.21, max drawdown 44.6%, return 37.0%
- INJUSDT: 10 trades, profit factor 1.97, max drawdown 25.4%, return 44.9%
- AAVEUSDT: 20 trades, profit factor 0.41, max drawdown 41.0%, return -41.0%
- LTCUSDT: 45 trades, profit factor 0.91, max drawdown 53.9%, return -13.2%
- AVAXUSDT: 15 trades, profit factor 1.35, max drawdown 26.1%, return 18.5%
- BCHUSDT: 35 trades, profit factor 0.81, max drawdown 34.8%, return -22.5%
- XLMUSDT: 43 trades, profit factor 1.18, max drawdown 42.0%, return 26.7%
- HBARUSDT: 19 trades, profit factor 0.46, max drawdown 45.7%, return -32.0%
- FETUSDT: 9 trades, profit factor 5.67, max drawdown 20.7%, return 110.5%
- LSKUSDT: 13 trades, profit factor 0.92, max drawdown 35.6%, return -2.9%
- DASHUSDT: 35 trades, profit factor 1.46, max drawdown 39.7%, return 94.9%
- ZILUSDT: 22 trades, profit factor 1.41, max drawdown 32.4%, return 37.6%

## 7. regime_split — pass

Every regime with ≥ 10 trades keeps profit factor ≥ 0.80.

- above_sma: 184 trades, profit factor 1.43; holds
- below_sma: 125 trades, profit factor 2.08; holds
- undefined (SMA warm-up or no BTC bar): 5 trades, profit factor 0.48; not judged

## 8. validation_period — pass

- ok: profit factor 1.51 (required ≥ 1.05)
- ok: 85 closed trades (required ≥ 10)
- ok: max drawdown 14.3% (required ≤ 35.0%)
- total return 25.2%
- entries skipped for lack of free cash: 125

One shared account over 8 symbols; per symbol, its closed trades in that ledger:
- BTCUSDT: 22 trades, profit factor 0.97, net PnL -40.40, 0 entries skipped
- ETHUSDT: 12 trades, profit factor 1.85, net PnL 640.61, 2 entries skipped
- SOLUSDT: 3 trades, profit factor 0.49, net PnL -98.23, 27 entries skipped
- BNBUSDT: 24 trades, profit factor 1.08, net PnL 91.03, 34 entries skipped
- XRPUSDT: 10 trades, profit factor 1.28, net PnL 189.06, 3 entries skipped
- ADAUSDT: 5 trades, profit factor 4.96, net PnL 1,253.75, 21 entries skipped
- DOGEUSDT: 4 trades, profit factor 4.29, net PnL 493.64, 15 entries skipped
- LINKUSDT: 5 trades, profit factor 0.98, net PnL -12.55, 23 entries skipped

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

Pre-registered; all metrics after costs (fee 0.10% per side, slippage 0.05% per fill, next-bar-open execution).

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
