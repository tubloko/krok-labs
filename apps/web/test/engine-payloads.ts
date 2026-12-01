// Shapes copied from a real engine API response (GET /v1/signals, /v1/positions).

export const pendingSignalPayload = {
  id: "268119a9-3bbd-4d96-b663-8223ac43572c",
  strategy_id: "3662c7a0-0795-4d3f-a8e6-5cb7646d5583",
  strategy_name: "learning mean reversion",
  symbol: "BTCUSDT",
  timeframe: "4h",
  mode: "paper",
  status: "pending",
  reference_price: "76029.79",
  proposed_quantity: "0.00263054",
  proposed_notional: "200.0",
  stop_price: "73748.8963",
  take_profit_price: null,
  signal_candle_open_time: "2026-11-05T12:00:00Z",
  created_at: "2026-11-05T17:52:44.422572Z",
  expires_at: "2026-11-05T20:00:00Z",
  decided_at: null,
  actionable: true,
} as const;

export const expiredSignalPayload = {
  ...pendingSignalPayload,
  id: "5f0c7f2e-5b8e-4c51-9f4a-2d7e0b1c3a44",
  symbol: "ETHUSDT",
  status: "expired",
  reference_price: "2412.55",
  take_profit_price: "2600.1",
  signal_candle_open_time: "2026-11-04T08:00:00Z",
  created_at: "2026-11-04T12:01:30Z",
  expires_at: "2026-11-04T16:00:00Z",
  actionable: false,
} as const;

export const openPositionPayload = {
  id: "9a1b7c3d-0e2f-4a5b-8c6d-7e8f9a0b1c2d",
  strategy_id: "3662c7a0-0795-4d3f-a8e6-5cb7646d5583",
  strategy_name: "learning mean reversion",
  signal_id: "268119a9-3bbd-4d96-b663-8223ac43572c",
  symbol: "BTCUSDT",
  timeframe: "4h",
  mode: "paper",
  status: "open",
  quantity: "0.00263054",
  average_entry_price: "76100.12",
  stop_price: "73748.8963",
  take_profit_price: null,
  max_holding_until: "2026-11-09T20:00:00Z",
  opened_at: "2026-11-05T18:10:02.115Z",
  closed_at: null,
  exit_reason: null,
  realized_pnl: null,
  fees_total: "0.2001834",
  last_price: "75980.00",
  unrealized_pnl: "-0.51616",
} as const;

// Shapes of GET /v1/dashboard/summary and /v1/dashboard/strategies on the local paper book.
export const dashboardSummaryPayload = {
  mode: "paper",
  as_of: null,
  equity: "598.7396351148729127000",
  free_cash: "578.7688728484729127000",
  committed: "19.9707622664",
  committed_at_cost: "19.9999145946600000000",
  realized_pnl: "-1.2312125568670873000",
  unrealized_pnl: "-0.0291523282600000000",
  deposits_total: "600",
  trading_pnl: "-1.2603648851270873000",
  accounts: [
    {
      strategy_id: "6c2d04e9-be43-4b05-b2d1-c250d1e9a947",
      strategy_name: "Hourly quiet carry in the majors above the daily mean",
      status: "live",
      cash: "180.0000854053400000000",
      equity: "199.9708476717400000000",
      realized_pnl: "0",
      unrealized_pnl: "-0.0291523282600000000",
      closed_trade_count: 0,
    },
  ],
} as const;

export const dashboardStrategyPayload = {
  strategy_id: "3662c7a0-0795-4d3f-a8e6-5cb7646d5583",
  strategy_name: "learning mean reversion",
  status: "live",
  closed_trade_count: 1,
  win_rate: "0",
  realized_pnl: "-1.2312125568670873000",
  unrealized_pnl: "0",
  average_hold_hours: "45.41086819305555555555555556",
  utilization_fraction: "0",
  actual_return_per_dollar_day: "-0.003253253470517666735182022092",
  train_profit_factor: "0.650286108029958",
} as const;
