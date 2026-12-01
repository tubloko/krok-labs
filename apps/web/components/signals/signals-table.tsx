import { Price, Usdt } from "@/components/decimal-text";
import { StatusBadge } from "@/components/status-badge";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatCountdown, formatUtc } from "@/lib/format";
import type { Signal } from "@/lib/schemas";
import { canDecide, millisecondsUntil } from "@/lib/signal-timing";
import { cn } from "@/lib/utils";

/** "11-05 12:00": month-day and time, the year and zone are in the tooltip and the header. */
function shortUtc(timestamp: string): string {
  return formatUtc(timestamp).slice(5, 16);
}

function ExpiryCell({ signal, now }: { signal: Signal; now: number }) {
  if (signal.status !== "pending") {
    return (
      <span className="text-ink-3">
        {signal.decided_at ? `decided ${shortUtc(signal.decided_at)}` : "—"}
      </span>
    );
  }
  return (
    <span className="num" suppressHydrationWarning>
      {formatCountdown(millisecondsUntil(signal.expires_at, now))}
    </span>
  );
}

/** The signal history. Decisions are made in the queue next to it, never from this table. */
export function SignalsTable({ signals, now }: { signals: Signal[]; now: number }) {
  if (signals.length === 0) {
    return (
      <p className="text-ink-3 p-8 text-center text-xs">
        No signals yet. The scanner writes one when a live strategy&apos;s entry fires on a closed
        candle.
      </p>
    );
  }
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Candle (UTC)</TableHead>
          <TableHead>Symbol</TableHead>
          <TableHead>Strategy</TableHead>
          <TableHead className="text-right">Reference</TableHead>
          <TableHead className="text-right">Proposed</TableHead>
          <TableHead className="text-right">Stop / TP</TableHead>
          <TableHead>Outcome</TableHead>
          <TableHead>Expires in</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {signals.map((signal) => {
          const decidable = canDecide(signal, now);
          return (
            <TableRow
              key={signal.id}
              data-testid={`signal-row-${signal.id}`}
              data-muted={!decidable}
              className={cn(!decidable && "text-ink-2")}
            >
              <TableCell
                className="num text-ink-3"
                title={formatUtc(signal.signal_candle_open_time)}
              >
                {shortUtc(signal.signal_candle_open_time)}
              </TableCell>
              <TableCell>
                <span className={cn("num", decidable && "text-ink font-medium")}>
                  {signal.symbol}
                </span>{" "}
                <span className="text-ink-3">{signal.timeframe}</span>
                {signal.mode !== "paper" && <span className="text-ink-3"> · {signal.mode}</span>}
              </TableCell>
              <TableCell className="text-ink-2 max-w-44 truncate">{signal.strategy_name}</TableCell>
              <TableCell className="text-right">
                <Price value={signal.reference_price} />
              </TableCell>
              <TableCell className="text-right">
                <Usdt value={signal.proposed_notional} /> <span className="text-ink-3">USDT</span>
                <div className="text-ink-3 text-[11px]">
                  <Price value={signal.proposed_quantity} />
                </div>
              </TableCell>
              <TableCell className="text-right">
                <Price value={signal.stop_price} />
                {signal.take_profit_price !== null && (
                  <div className="text-ink-3 text-[11px]">
                    TP <Price value={signal.take_profit_price} />
                  </div>
                )}
              </TableCell>
              <TableCell>
                <StatusBadge status={signal.status} />
              </TableCell>
              <TableCell>
                <ExpiryCell signal={signal} now={now} />
              </TableCell>
            </TableRow>
          );
        })}
      </TableBody>
    </Table>
  );
}
