import { z } from "zod";

// Mirrors apps/engine/src/engine/api/schemas.py. Money, prices, quantities and pnl arrive as
// fixed-point decimal strings and stay strings: a JSON number or exponent notation here means
// the engine broke its contract, so parsing fails loudly instead of rendering a rounded float.
export const decimalString = z
  .string()
  .regex(/^-?\d+(\.\d+)?$/, "expected a fixed-point decimal string");

const utcTimestamp = z.iso.datetime({ offset: true });

export const signalStatusSchema = z.enum([
  "pending",
  "confirmed",
  "skipped",
  "expired",
  "skipped_insufficient_cash",
  "rejected_by_risk",
]);
export const positionStatusSchema = z.enum(["opening", "open", "closing", "closed"]);
export const strategyStatusSchema = z.enum([
  "candidate",
  "approved",
  "live",
  "paused",
  "retired",
  "shadow",
]);
// shadow: paper-only observation, every signal confirmed by the engine's scanner, never here.
export const tradingModeSchema = z.enum(["paper", "live", "shadow"]);

export const lastScanSchema = z.object({
  started_at: utcTimestamp,
  status: z.string(),
  signals_created: z.number().int(),
});

// What deploy/deploy.sh recorded about the deployed tree; null on development machines.
export const releaseSchema = z.object({
  commit: z.string(),
  dirty: z.boolean(),
  deployed_at: utcTimestamp,
});

export const healthSchema = z.object({
  status: z.literal("ok"),
  database: z.enum(["ok", "error"]),
  last_scan: lastScanSchema.nullable(),
  release: releaseSchema.nullable(),
});

export const signalSchema = z.object({
  id: z.uuid(),
  strategy_id: z.uuid(),
  strategy_name: z.string(),
  symbol: z.string(),
  timeframe: z.string(),
  mode: tradingModeSchema,
  status: signalStatusSchema,
  reference_price: decimalString,
  proposed_quantity: decimalString,
  proposed_notional: decimalString,
  stop_price: decimalString,
  take_profit_price: decimalString.nullable(),
  signal_candle_open_time: utcTimestamp,
  created_at: utcTimestamp.nullable(),
  expires_at: utcTimestamp,
  decided_at: utcTimestamp.nullable(),
  actionable: z.boolean(),
});
export const signalListSchema = z.array(signalSchema);

export const positionSchema = z.object({
  id: z.uuid(),
  strategy_id: z.uuid(),
  strategy_name: z.string(),
  signal_id: z.uuid(),
  symbol: z.string(),
  timeframe: z.string(),
  mode: tradingModeSchema,
  status: positionStatusSchema,
  quantity: decimalString,
  average_entry_price: decimalString,
  stop_price: decimalString,
  take_profit_price: decimalString.nullable(),
  max_holding_until: utcTimestamp,
  opened_at: utcTimestamp,
  closed_at: utcTimestamp.nullable(),
  exit_reason: z.string().nullable(),
  realized_pnl: decimalString.nullable(),
  fees_total: decimalString,
  last_price: decimalString.nullable(),
  unrealized_pnl: decimalString.nullable(),
});
export const positionListSchema = z.array(positionSchema);

export const strategySchema = z.object({
  id: z.uuid(),
  name: z.string(),
  status: strategyStatusSchema,
  timeframe: z.string().nullable(),
  symbols: z.array(z.string()),
  hypothesis_id: z.uuid(),
  hypothesis_title: z.string(),
  hypothesis_status: z.string(),
  created_at: utcTimestamp,
  open_position_count: z.number().int(),
  closed_position_count: z.number().int(),
  realized_pnl_total: decimalString,
});
export const strategyListSchema = z.array(strategySchema);

export const researchFunnelSchema = z.object({
  counts: z.record(z.string(), z.number().int()),
  total: z.number().int(),
  ai_spend: z.object({
    month_to_date_usd: decimalString,
    monthly_cap_usd: decimalString,
    remaining_usd: decimalString,
  }),
});

export const dashboardModeSchema = z.enum(["paper", "shadow", "live"]);

// paper and shadow always; live only once the engine has live money to show.
export const dashboardModesSchema = z.object({ modes: z.array(dashboardModeSchema) });

export const dashboardAccountSchema = z.object({
  strategy_id: z.uuid(),
  strategy_name: z.string(),
  status: strategyStatusSchema,
  cash: decimalString,
  equity: decimalString.nullable(),
  realized_pnl: decimalString,
  unrealized_pnl: decimalString.nullable(),
  closed_trade_count: z.number().int(),
});

// Marked figures (equity, committed, unrealized_pnl, trading_pnl) are null when an open
// position has no price to mark at; the engine never falls back to cost silently.
// Live: equity, free_cash and committed come from the last exchange snapshot (as_of) and are
// null before the first one; deposits_total (and trading_pnl) are null until a deposit is
// recorded; accounts is empty. as_of is null for the simulated modes.
export const dashboardSummarySchema = z.object({
  mode: dashboardModeSchema,
  as_of: utcTimestamp.nullable(),
  equity: decimalString.nullable(),
  free_cash: decimalString.nullable(),
  committed: decimalString.nullable(),
  committed_at_cost: decimalString,
  realized_pnl: decimalString,
  unrealized_pnl: decimalString.nullable(),
  deposits_total: decimalString.nullable(),
  trading_pnl: decimalString.nullable(),
  accounts: z.array(dashboardAccountSchema),
});

export const equityCurveSchema = z.object({
  mode: dashboardModeSchema,
  points: z.array(z.object({ taken_at: utcTimestamp, equity: decimalString })),
});

// win_rate, utilization_fraction and actual_return_per_dollar_day are fractions as decimal
// strings; train_profit_factor is the research reference, not paper evidence.
export const dashboardStrategySchema = z.object({
  strategy_id: z.uuid(),
  strategy_name: z.string(),
  status: strategyStatusSchema,
  closed_trade_count: z.number().int(),
  win_rate: decimalString.nullable(),
  realized_pnl: decimalString,
  unrealized_pnl: decimalString.nullable(),
  average_hold_hours: decimalString.nullable(),
  utilization_fraction: decimalString.nullable(),
  actual_return_per_dollar_day: decimalString.nullable(),
  train_profit_factor: decimalString.nullable(),
});

export const dashboardStrategiesSchema = z.object({
  mode: dashboardModeSchema,
  strategies: z.array(dashboardStrategySchema),
});

export const errorEnvelopeSchema = z.object({
  error: z.object({ type: z.string(), message: z.string() }),
});

// The web UI may only pause and resume. Every other transition (approval, retirement, the
// paper-test shortcut) is a deliberate CLI action, so the proxy refuses it.
export const strategyStatusChangeSchema = z.strictObject({
  to: z.enum(["live", "paused"]),
});

export const loginRequestSchema = z.strictObject({
  password: z.string().min(1).max(512),
});

export type Health = z.infer<typeof healthSchema>;
export type Release = z.infer<typeof releaseSchema>;
export type Signal = z.infer<typeof signalSchema>;
export type Position = z.infer<typeof positionSchema>;
export type Strategy = z.infer<typeof strategySchema>;
export type StrategyStatus = z.infer<typeof strategyStatusSchema>;
export type ResearchFunnel = z.infer<typeof researchFunnelSchema>;
export type DashboardMode = z.infer<typeof dashboardModeSchema>;
export type DashboardSummary = z.infer<typeof dashboardSummarySchema>;
export type EquityCurve = z.infer<typeof equityCurveSchema>;
export type DashboardStrategy = z.infer<typeof dashboardStrategySchema>;
export type StrategyStatusChange = z.infer<typeof strategyStatusChangeSchema>;
