import { describe, expect, it } from "vitest";
import {
  formatCountdown,
  formatDecimal,
  formatPercent,
  formatUsdt,
  formatUtc,
  pnlTone,
} from "@/lib/format";

describe("formatPercent", () => {
  it("moves the decimal point as text and rounds half-up", () => {
    expect(formatPercent("0.8333333333333333333333333333", { fractionDigits: 1 })).toBe("83.3%");
    expect(formatPercent("0.5", { fractionDigits: 0 })).toBe("50%");
    expect(formatPercent("1", { fractionDigits: 1 })).toBe("100.0%");
    expect(formatPercent("-0.003253253", { fractionDigits: 2 })).toBe("-0.33%");
    expect(formatPercent("0.045333", { fractionDigits: 2, signed: true })).toBe("+4.53%");
  });
});

describe("pnlTone", () => {
  it("derives the tone from the string alone", () => {
    expect(pnlTone("12.5")).toBe("positive");
    expect(pnlTone("-0.0001")).toBe("negative");
  });

  it("treats every spelling of zero and a missing value as neutral", () => {
    expect(pnlTone("0")).toBe("neutral");
    expect(pnlTone("-0.000")).toBe("neutral");
    expect(pnlTone(null)).toBe("neutral");
  });
});

describe("formatDecimal", () => {
  it("keeps the engine's precision and groups thousands", () => {
    expect(formatDecimal("76029.79")).toBe("76,029.79");
    expect(formatDecimal("0.00263054")).toBe("0.00263054");
    expect(formatDecimal("1234567.000100")).toBe("1,234,567.000100");
  });

  it("rounds half-up on the digits, including carries across the decimal point", () => {
    expect(formatUsdt("200.0")).toBe("200.00");
    expect(formatUsdt("1.005")).toBe("1.01");
    expect(formatUsdt("999.995")).toBe("1,000.00");
    expect(formatUsdt("-12.344")).toBe("-12.34");
  });

  it("does not turn tiny amounts into a float approximation", () => {
    expect(formatDecimal("0.1000000000000000055511151231257827")).toBe(
      "0.1000000000000000055511151231257827",
    );
  });

  it("signs pnl and drops the sign when it rounds to zero", () => {
    expect(formatUsdt("3.2", { signed: true })).toBe("+3.20");
    expect(formatUsdt("-3.2", { signed: true })).toBe("-3.20");
    expect(formatUsdt("-0.004", { signed: true })).toBe("0.00");
  });

  it("passes off-contract text through untouched rather than guessing", () => {
    expect(formatDecimal("1e-8")).toBe("1e-8");
  });
});

describe("time formatting", () => {
  it("renders timestamps in UTC regardless of the offset they arrive with", () => {
    expect(formatUtc("2026-11-05T12:00:00Z")).toBe("2026-11-05 12:00 UTC");
    expect(formatUtc("2026-11-05T14:30:00+02:00")).toBe("2026-11-05 12:30 UTC");
  });

  it("counts down in hours and minutes, then minutes and seconds", () => {
    expect(formatCountdown((2 * 3600 + 5 * 60 + 9) * 1000)).toBe("2h 05m");
    expect(formatCountdown((4 * 60 + 7) * 1000)).toBe("4m 07s");
    expect(formatCountdown(0)).toBe("expired");
  });
});
