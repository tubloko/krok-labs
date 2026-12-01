import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { SignalQueueList } from "@/components/signals/signal-queue";
import { signalSchema } from "@/lib/schemas";
import { pendingDecisions } from "@/lib/signal-timing";
import { expiredSignalPayload, pendingSignalPayload } from "@/test/engine-payloads";

const pendingSignal = signalSchema.parse(pendingSignalPayload);
const expiredSignal = signalSchema.parse(expiredSignalPayload);
const BEFORE_EXPIRY = new Date("2026-11-05T18:00:00Z").getTime();

function renderQueue(overrides: Partial<Parameters<typeof SignalQueueList>[0]> = {}) {
  const onBuy = vi.fn(async () => true);
  const onSkip = vi.fn(async () => true);
  render(
    <SignalQueueList
      signals={[pendingSignal]}
      now={BEFORE_EXPIRY}
      busySignalId={null}
      onBuy={onBuy}
      onSkip={onSkip}
      {...overrides}
    />,
  );
  return { onBuy, onSkip, row: screen.getByTestId(`queue-row-${pendingSignal.id}`) };
}

describe("pendingDecisions", () => {
  it("keeps only signals a human can still decide, closest expiry first", () => {
    const laterSignal = signalSchema.parse({
      ...pendingSignalPayload,
      id: "7d1e2f3a-4b5c-4d6e-8f70-819203a4b5c6",
      expires_at: "2026-11-05T22:00:00Z",
    });

    expect(pendingDecisions([laterSignal, expiredSignal, pendingSignal], BEFORE_EXPIRY)).toEqual([
      pendingSignal,
      laterSignal,
    ]);
  });

  it("drops a signal once its countdown runs out, even before the next poll", () => {
    const afterExpiry = new Date("2026-11-05T20:00:01Z").getTime();

    expect(pendingDecisions([pendingSignal], afterExpiry)).toEqual([]);
  });
});

describe("SignalQueueList", () => {
  it("offers BUY and skip on a pending signal with its countdown", () => {
    const { row } = renderQueue();

    expect(within(row).getByRole("button", { name: "BUY" })).toBeEnabled();
    expect(within(row).getByRole("button", { name: "Skip BTCUSDT" })).toBeEnabled();
    expect(within(row).getByText("2h 00m")).toBeInTheDocument();
  });

  it("buys in one click, with no confirmation step", async () => {
    const user = userEvent.setup();
    const { onBuy, onSkip, row } = renderQueue();

    await user.click(within(row).getByRole("button", { name: "BUY" }));

    expect(onBuy).toHaveBeenCalledExactlyOnceWith(pendingSignal);
    expect(onSkip).not.toHaveBeenCalled();
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });

  it("skips in one click", async () => {
    const user = userEvent.setup();
    const { onBuy, onSkip, row } = renderQueue();

    await user.click(within(row).getByRole("button", { name: "Skip BTCUSDT" }));

    expect(onSkip).toHaveBeenCalledExactlyOnceWith(pendingSignal);
    expect(onBuy).not.toHaveBeenCalled();
  });

  it("says BUY fills at the market price, not the reference", () => {
    const { row } = renderQueue();

    expect(within(row).getByRole("button", { name: "BUY" })).toHaveAttribute(
      "title",
      expect.stringMatching(/current Binance market price/),
    );
  });

  it("locks both buttons while that signal's decision is in flight", () => {
    const { row } = renderQueue({ busySignalId: pendingSignal.id });

    expect(within(row).getByRole("button", { name: "BUY" })).toBeDisabled();
    expect(within(row).getByRole("button", { name: "Skip BTCUSDT" })).toBeDisabled();
  });

  it("restates the proposed numbers in the detailed variant", () => {
    const { row } = renderQueue({ detailed: true });

    expect(within(row).getByText("0.00263054")).toBeInTheDocument();
    expect(within(row).getByText("76,029.79")).toBeInTheDocument();
    expect(within(row).getAllByText("73,748.8963").length).toBeGreaterThan(0);
  });
});
