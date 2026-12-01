import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { SignalsTable } from "@/components/signals/signals-table";
import { signalSchema } from "@/lib/schemas";
import { expiredSignalPayload, pendingSignalPayload } from "@/test/engine-payloads";

const pendingSignal = signalSchema.parse(pendingSignalPayload);
const expiredSignal = signalSchema.parse(expiredSignalPayload);
const BEFORE_EXPIRY = new Date("2026-11-05T18:00:00Z").getTime();

function renderTable(now = BEFORE_EXPIRY) {
  render(<SignalsTable signals={[pendingSignal, expiredSignal]} now={now} />);
}

describe("SignalsTable", () => {
  it("shows an actionable signal unmuted, with its figures and countdown", () => {
    renderTable();
    const row = screen.getByTestId(`signal-row-${pendingSignal.id}`);

    expect(row).toHaveAttribute("data-muted", "false");
    expect(within(row).getByText("2h 00m")).toBeInTheDocument();
    expect(within(row).getByText("76,029.79")).toBeInTheDocument();
    expect(within(row).getByText("pending")).toBeInTheDocument();
  });

  it("renders an expired signal muted, with its status", () => {
    renderTable();
    const row = screen.getByTestId(`signal-row-${expiredSignal.id}`);

    expect(row).toHaveAttribute("data-muted", "true");
    expect(within(row).getByText("expired")).toBeInTheDocument();
  });

  it("never offers a decision: BUY and skip live in the queue, not in the history", () => {
    renderTable();

    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("mutes a pending signal once the countdown runs out, even before the next poll", () => {
    renderTable(new Date("2026-11-05T20:00:01Z").getTime());
    const row = screen.getByTestId(`signal-row-${pendingSignal.id}`);

    expect(row).toHaveAttribute("data-muted", "true");
  });
});
