import { describe, expect, it } from "vitest";
import {
  dashboardSummarySchema,
  positionListSchema,
  signalListSchema,
  strategyStatusChangeSchema,
} from "@/lib/schemas";
import {
  dashboardSummaryPayload,
  expiredSignalPayload,
  openPositionPayload,
  pendingSignalPayload,
} from "@/test/engine-payloads";

describe("engine payload schemas", () => {
  it("parse a real signals and positions payload, keeping money as strings", () => {
    const [signal] = signalListSchema.parse([pendingSignalPayload, expiredSignalPayload]);
    const [position] = positionListSchema.parse([openPositionPayload]);

    expect(signal?.proposed_notional).toBe("200.0");
    expect(position?.unrealized_pnl).toBe("-0.51616");
  });

  it("reject a money field that arrives as a JSON number", () => {
    const result = signalListSchema.safeParse([
      { ...pendingSignalPayload, reference_price: 76029.79 },
    ]);
    expect(result.success).toBe(false);

    const positionResult = positionListSchema.safeParse([
      { ...openPositionPayload, unrealized_pnl: -0.51616 },
    ]);
    expect(positionResult.success).toBe(false);
  });

  it("reject exponent notation, which would hide a float round-trip upstream", () => {
    const result = signalListSchema.safeParse([
      { ...pendingSignalPayload, proposed_quantity: "2.6e-3" },
    ]);
    expect(result.success).toBe(false);
  });

  it("reject a status the engine does not define", () => {
    const result = signalListSchema.safeParse([{ ...pendingSignalPayload, status: "filled" }]);
    expect(result.success).toBe(false);
  });
});

describe("dashboard summary schema", () => {
  it("parses a summary with money as exact strings and unknown marks as null", () => {
    const summary = dashboardSummarySchema.parse(dashboardSummaryPayload);
    expect(summary.equity).toBe("598.7396351148729127000");
    expect(summary.accounts[0]?.closed_trade_count).toBe(0);

    const unmarked = dashboardSummarySchema.parse({
      ...dashboardSummaryPayload,
      equity: null,
      committed: null,
      unrealized_pnl: null,
      trading_pnl: null,
    });
    expect(unmarked.equity).toBeNull();
  });

  it("rejects a float equity and a mode the engine does not serve", () => {
    expect(
      dashboardSummarySchema.safeParse({ ...dashboardSummaryPayload, equity: 598.74 }).success,
    ).toBe(false);
    expect(
      dashboardSummarySchema.safeParse({ ...dashboardSummaryPayload, mode: "testnet" }).success,
    ).toBe(false);
  });

  it("parses a live summary before its first exchange snapshot and deposit", () => {
    const live = dashboardSummarySchema.parse({
      ...dashboardSummaryPayload,
      mode: "live",
      as_of: null,
      equity: null,
      free_cash: null,
      committed: null,
      deposits_total: null,
      trading_pnl: null,
      accounts: [],
    });
    expect(live.free_cash).toBeNull();
    expect(live.deposits_total).toBeNull();
  });
});

describe("strategy status change from the browser", () => {
  it("allows only pause and resume, never the CLI-only paper-test shortcut", () => {
    expect(strategyStatusChangeSchema.safeParse({ to: "paused" }).success).toBe(true);
    expect(strategyStatusChangeSchema.safeParse({ to: "retired" }).success).toBe(false);
    expect(strategyStatusChangeSchema.safeParse({ to: "live", paper_test: true }).success).toBe(
      false,
    );
  });
});
