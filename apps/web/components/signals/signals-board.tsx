"use client";

import { Panel } from "@/components/panel";
import { ScrollPane } from "@/components/scroll-pane";
import { SignalQueueList, SignalQueuePanel } from "@/components/signals/signal-queue";
import { SignalsTable } from "@/components/signals/signals-table";
import { errorMessage, useSignalDecisions, useSignals } from "@/components/signals/use-signals";
import { formatUtc } from "@/lib/format";
import type { Signal } from "@/lib/schemas";
import { pendingDecisions } from "@/lib/signal-timing";
import { useNow } from "@/lib/use-now";

function outcomeSummary(signals: Signal[]): string {
  const counts = new Map<string, number>();
  for (const signal of signals) {
    counts.set(signal.status, (counts.get(signal.status) ?? 0) + 1);
  }
  return [...counts.entries()]
    .map(([status, count]) => `${count} ${status.replaceAll("_", " ")}`)
    .join(" · ");
}

/** The signals page: every pending decision on the left, the recent history on the right (below
 * md, stacked with the queue on top). */
export function SignalsBoard({ initialSignals }: { initialSignals: Signal[] }) {
  const now = useNow();
  const signalsQuery = useSignals(initialSignals);
  const decisions = useSignalDecisions();
  const { signals } = signalsQuery;
  const pending = pendingDecisions(signals, now);

  return (
    <div className="grid min-h-0 flex-1 grid-cols-[1fr_1.25fr] gap-3 max-md:flex max-md:flex-col">
      <SignalQueuePanel
        count={pending.length}
        refreshProblem={
          signalsQuery.isError
            ? `Refresh failed (${errorMessage(signalsQuery.error)}); showing signals as of ${formatUtc(new Date(signalsQuery.dataUpdatedAt).toISOString())}.`
            : undefined
        }
        footer="BUY opens the position at once (a paper signal never reaches the exchange; a live one passes the risk engine first). It fills at the current Binance market price at that moment, not at the reference price; the quantity stays as proposed. A signal nobody decides on expires and is counted honestly."
      >
        <SignalQueueList signals={pending} now={now} detailed {...decisions} />
      </SignalQueuePanel>
      <Panel
        title="Recent signals"
        subtitle={
          signals.length === 0
            ? "none yet"
            : `latest ${signals.length} · ${outcomeSummary(signals)}`
        }
      >
        <ScrollPane className="px-2">
          <SignalsTable signals={signals} now={now} />
        </ScrollPane>
      </Panel>
    </div>
  );
}
