# data/

Market data lives here as parquet files and is **not** committed (the folder is gitignored
except this file). The engine reads it from `KROK_DATA_DIR` (default `data`, relative to the
repo root).

## Layout

```
data/
  candles/{SYMBOL}/{TF}/{YYYY-MM}.parquet   spot klines: 1m from Binance, 1h/4h aggregated from 1m
  funding/{SYMBOL}.parquet                  USDT-M perpetual funding settlements
  open_interest/{SYMBOL}.parquet            USDT-M perpetual 5-minute open interest
  long_short/{SYMBOL}.parquet               USDT-M perpetual 5-minute long/short ratios
  final-test/                               the held-out exam set, same sub-layout
    candles/ funding/ open_interest/ long_short/
```

Timestamps are UTC epoch milliseconds. Raw files are immutable; updates only append.

## Download

```bash
make data-update      # uv run --project apps/engine engine data-update
make data-integrity   # gap and integrity check, recorded in market_data_status
```

`data-update` downloads the full history of every configured symbol from
[data.binance.vision](https://data.binance.vision) (monthly/daily archives) and extends the
tail through the public Binance REST API. No API key is needed. The full archive for the
24-symbol universe is several GB (about 2.5 GB at the time of the pause) and takes on the
order of an hour. Bars on or after the final-test cutoff (2026-05-01) are written under
`data/final-test/`, which only `engine research final-test --confirm` ever reads.

Binance data is subject to Binance's own terms of use; it is not redistributed here.
