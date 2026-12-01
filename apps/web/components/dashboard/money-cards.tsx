import type { ReactNode } from "react";
import { Pnl, Usdt } from "@/components/decimal-text";
import {
  StatCard,
  StatCardFrame,
  StatFootnote,
  StatLabel,
  StatValue,
} from "@/components/stat-card";
import type { DashboardSummary } from "@/lib/schemas";

function Amount({ value }: { value: string | null }) {
  return (
    <>
      <Usdt value={value} />
      {value !== null && <span className="text-ink-3 ml-1.5 text-xs font-normal">USDT</span>}
    </>
  );
}

type MoneyCardsProps = {
  summary: DashboardSummary;
  /** Extra context under Free cash (live: when the exchange was last read). */
  freeCashNote?: ReactNode;
};

/** Four cards in a row; below md equity and PnL span the width, free cash and in-positions pair up. */
export function MoneyCards({ summary, freeCashNote }: MoneyCardsProps) {
  const accountCount = summary.accounts.length;
  return (
    <div className="grid shrink-0 grid-cols-2 gap-3 md:grid-cols-[1fr_1fr_1fr_1.2fr]">
      <StatCard
        label="Equity"
        className="max-md:col-span-2"
        value={<Amount value={summary.equity} />}
        footnote={
          <>
            deposits <Usdt value={summary.deposits_total} /> · trading{" "}
            <Pnl value={summary.trading_pnl} />
          </>
        }
      />
      <StatCard
        label="Free cash"
        value={<Amount value={summary.free_cash} />}
        footnote={
          freeCashNote ??
          (accountCount > 0
            ? `across ${accountCount} strategy account${accountCount === 1 ? "" : "s"}`
            : undefined)
        }
      />
      <StatCard
        label="In positions"
        value={<Amount value={summary.committed} />}
        footnote={
          <>
            at cost <Usdt value={summary.committed_at_cost} />
          </>
        }
      />
      <StatCardFrame label="PnL" className="flex gap-4 max-md:col-span-2">
        <div className="min-w-0 flex-1">
          <StatLabel>Realized</StatLabel>
          <StatValue>
            <Pnl value={summary.realized_pnl} />
          </StatValue>
        </div>
        <div aria-hidden className="bg-line w-px self-stretch" />
        <div className="min-w-0 flex-1">
          <StatLabel>Unrealized</StatLabel>
          <StatValue>
            <Pnl value={summary.unrealized_pnl} />
          </StatValue>
          <StatFootnote>never summed with realized</StatFootnote>
        </div>
      </StatCardFrame>
    </div>
  );
}
