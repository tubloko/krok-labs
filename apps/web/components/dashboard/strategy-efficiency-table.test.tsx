import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import {
  SAMPLE_TOO_SMALL_TITLE,
  StrategyEfficiencyTable,
  returnPerDollarDayCell,
} from "@/components/dashboard/strategy-efficiency-table";
import { dashboardStrategySchema } from "@/lib/schemas";
import { dashboardStrategyPayload } from "@/test/engine-payloads";

const thinSample = dashboardStrategySchema.parse(dashboardStrategyPayload);
const fullSample = dashboardStrategySchema.parse({
  ...dashboardStrategyPayload,
  strategy_id: "0b6f3c1e-8a2d-4e5f-9c7b-1d2e3f4a5b6c",
  closed_trade_count: 30,
  actual_return_per_dollar_day: "0.0012",
});

describe("return per dollar-day cell", () => {
  it("greys the value with the sample-size warning under 30 closed trades", () => {
    expect(returnPerDollarDayCell(thinSample)).toEqual({
      text: "-0.33%",
      greyed: true,
      title: SAMPLE_TOO_SMALL_TITLE,
    });
    expect(returnPerDollarDayCell({ ...thinSample, closed_trade_count: 29 }).greyed).toBe(true);
  });

  it("shows it plainly from 30 closed trades on", () => {
    expect(returnPerDollarDayCell(fullSample)).toEqual({
      text: "+0.12%",
      greyed: false,
      title: undefined,
    });
  });

  it("renders the greyed cell with its title in the table", () => {
    render(<StrategyEfficiencyTable strategies={[thinSample, fullSample]} />);

    const thinCell = screen.getByTestId(`return-per-dollar-day-${thinSample.strategy_id}`);
    const fullCell = screen.getByTestId(`return-per-dollar-day-${fullSample.strategy_id}`);
    expect(thinCell).toHaveAttribute("data-greyed", "true");
    expect(thinCell).toHaveAttribute("title", SAMPLE_TOO_SMALL_TITLE);
    expect(fullCell).toHaveAttribute("data-greyed", "false");
    expect(fullCell).not.toHaveAttribute("title");
  });
});
