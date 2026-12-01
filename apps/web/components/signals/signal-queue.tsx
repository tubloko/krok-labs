"use client";

import Link from "next/link";
import type { ReactNode } from "react";
import { Price, Usdt } from "@/components/decimal-text";
import { Panel } from "@/components/panel";
import { ScrollPane } from "@/components/scroll-pane";
import {
  errorMessage,
  useSignalDecisions,
  useSignals,
  type SignalDecisions,
} from "@/components/signals/use-signals";
import { formatCountdown, formatUtc } from "@/lib/format";
import type { Signal } from "@/lib/schemas";
import { millisecondsUntil, pendingDecisions, remainingWindowFraction } from "@/lib/signal-timing";
import { useNow } from "@/lib/use-now";
import { cn } from "@/lib/utils";

const MARKET_FILL_NOTE =
  "Fills at the current Binance market price at the moment you click, not at the reference price; the quantity stays as proposed.";

export function CountBadge({ count }: { count: number }) {
  return (
    <span className="num bg-brand text-brand-ink rounded-md px-[7px] py-px text-[11px] font-semibold">
      {count}
    </span>
  );
}

export function SignalQueuePanel({
  count,
  allHref,
  refreshProblem,
  footer,
  className,
  children,
}: {
  count: number;
  allHref?: string;
  refreshProblem?: string;
  footer?: ReactNode;
  className?: string;
  children: ReactNode;
}) {
  return (
    <Panel
      aria-label="Signals waiting"
      title="Waiting for you"
      subtitle={refreshProblem && <span className="text-warning">{refreshProblem}</span>}
      actions={
        <>
          <CountBadge count={count} />
          {allHref !== undefined && (
            <Link href={allHref} className="text-ink-3 hover:text-ink text-[11px]">
              all →
            </Link>
          )}
        </>
      }
      className={cn("border-brand-border", className)}
    >
      {children}
      {footer !== undefined && (
        <p className="text-ink-3 shrink-0 px-[18px] pt-1 pb-3 text-[11px]">{footer}</p>
      )}
    </Panel>
  );
}

function TimeLeftBar({ signal, now }: { signal: Signal; now: number }) {
  const fraction = remainingWindowFraction(signal, now);
  if (fraction === null) {
    return null;
  }
  return (
    <div aria-hidden className="bg-line mt-2 h-[3px] overflow-hidden rounded-full">
      <div
        suppressHydrationWarning
        className="bg-brand h-full rounded-full"
        style={{ width: `${(fraction * 100).toFixed(1)}%` }}
      />
    </div>
  );
}

function ModeChip({ mode }: { mode: Signal["mode"] }) {
  if (mode !== "live") {
    return null;
  }
  return (
    <span className="bg-brand-tint text-brand rounded-chip px-1.5 py-px text-[10px] font-semibold uppercase">
      live · real money
    </span>
  );
}

function SignalDetails({ signal }: { signal: Signal }) {
  return (
    <dl className="mt-2.5 grid grid-cols-2 gap-2 md:grid-cols-4">
      {[
        { label: "Reference", value: <Price value={signal.reference_price} /> },
        {
          label: "Size",
          value: (
            <>
              <Usdt value={signal.proposed_notional} />
              <span className="text-ink-3"> · </span>
              <Price value={signal.proposed_quantity} />
            </>
          ),
        },
        {
          label: "Stop / TP",
          value: (
            <>
              <span className="text-negative">
                <Price value={signal.stop_price} />
              </span>
              {signal.take_profit_price !== null && (
                <>
                  <span className="text-ink-3"> · </span>
                  <Price value={signal.take_profit_price} />
                </>
              )}
            </>
          ),
        },
        {
          label: "Candle",
          value: <span className="num">{formatUtc(signal.signal_candle_open_time)}</span>,
        },
      ].map((detail) => (
        <div key={detail.label} className="bg-panel-3/60 rounded-md px-2.5 py-1.5">
          <dt className="text-ink-3 text-[10px] tracking-[.04em] uppercase">{detail.label}</dt>
          <dd className="mt-0.5 text-xs break-words md:truncate">{detail.value}</dd>
        </div>
      ))}
    </dl>
  );
}

function SignalQueueRow({
  signal,
  now,
  detailed,
  onBuy,
  onSkip,
  busy,
}: {
  signal: Signal;
  now: number;
  detailed: boolean;
  onBuy: SignalDecisions["onBuy"];
  onSkip: SignalDecisions["onSkip"];
  busy: boolean;
}) {
  return (
    <li
      data-testid={`queue-row-${signal.id}`}
      className="bg-panel-2 border-line rounded-row shrink-0 border px-3 py-2.5"
    >
      <div className="flex items-center gap-2.5">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1 md:flex-nowrap">
            <span className="num text-ink font-medium">{signal.symbol}</span>
            <span className="text-ink-3 text-[11px]">{signal.timeframe}</span>
            <ModeChip mode={signal.mode} />
            <span
              className="num text-ink-2 ml-auto text-[11px]"
              title={`expires ${formatUtc(signal.expires_at)}`}
              suppressHydrationWarning
            >
              {formatCountdown(millisecondsUntil(signal.expires_at, now))}
            </span>
          </div>
          <div className="text-ink-3 mt-0.5 truncate text-[11px]">
            {signal.strategy_name} · <Usdt value={signal.proposed_notional} /> USDT · stop{" "}
            <Price value={signal.stop_price} />
          </div>
        </div>
        <button
          type="button"
          onClick={() => void onBuy(signal)}
          disabled={busy}
          title={MARKET_FILL_NOTE}
          className="bg-brand text-brand-ink focus-visible:ring-ring/60 shrink-0 rounded-lg px-[18px] py-2 text-xs font-semibold transition-opacity outline-none hover:opacity-90 focus-visible:ring-[3px] disabled:opacity-50 max-md:min-h-11 max-md:px-5 max-md:text-[13px]"
        >
          BUY
        </button>
        <button
          type="button"
          onClick={() => void onSkip(signal)}
          disabled={busy}
          aria-label={`Skip ${signal.symbol}`}
          title="Skip: recorded so live statistics stay honest; the signal cannot be bought afterwards."
          className="border-line-strong text-ink-3 hover:text-ink focus-visible:ring-ring/60 shrink-0 rounded-lg border px-[11px] py-2 text-xs outline-none focus-visible:ring-[3px] disabled:opacity-50 max-md:min-h-11 max-md:min-w-11"
        >
          ✕
        </button>
      </div>
      {detailed && <SignalDetails signal={signal} />}
      <TimeLeftBar signal={signal} now={now} />
    </li>
  );
}

type SignalQueueListProps = SignalDecisions & {
  /** Already filtered to decidable signals (see pendingDecisions). */
  signals: Signal[];
  now: number;
  detailed?: boolean;
};

/** One click per decision: BUY and ✕ call the engine directly, no confirmation step. */
export function SignalQueueList({
  signals,
  now,
  detailed = false,
  onBuy,
  onSkip,
  busySignalId,
}: SignalQueueListProps) {
  if (signals.length === 0) {
    return (
      <p className="text-ink-3 px-[18px] py-6 text-center text-xs">
        Nothing waiting. The scanner writes a signal when a live strategy&apos;s entry fires on a
        closed candle.
      </p>
    );
  }
  return (
    <ScrollPane className="px-3.5">
      <ul className="flex flex-col gap-2">
        {signals.map((signal) => (
          <SignalQueueRow
            key={signal.id}
            signal={signal}
            now={now}
            detailed={detailed}
            onBuy={onBuy}
            onSkip={onSkip}
            busy={busySignalId === signal.id}
          />
        ))}
      </ul>
    </ScrollPane>
  );
}

/** The dashboard's queue: the full list of pending decisions, refreshed with the shared query. */
export function SignalQueue({
  initialSignals,
  className,
}: {
  initialSignals: Signal[];
  className?: string;
}) {
  const now = useNow();
  const signalsQuery = useSignals(initialSignals);
  const decisions = useSignalDecisions();
  const pending = pendingDecisions(signalsQuery.signals, now);
  return (
    <SignalQueuePanel
      count={pending.length}
      allHref="/signals"
      refreshProblem={
        signalsQuery.isError ? `refresh failed: ${errorMessage(signalsQuery.error)}` : undefined
      }
      className={className}
    >
      <SignalQueueList signals={pending} now={now} {...decisions} />
    </SignalQueuePanel>
  );
}
