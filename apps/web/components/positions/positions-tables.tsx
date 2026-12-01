import type { ReactNode } from "react";
import { Pnl, Price, Usdt } from "@/components/decimal-text";
import { StatusBadge } from "@/components/status-badge";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatUtc } from "@/lib/format";
import type { Position } from "@/lib/schemas";

const MILLISECONDS_PER_HOUR = 3_600_000;

function EmptyState({ children }: { children: string }) {
  return <p className="text-ink-3 p-6 text-center text-xs">{children}</p>;
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="min-w-0">
      <div className="text-ink-3 text-[10px] tracking-[.04em] uppercase">{label}</div>
      <div className="mt-0.5 truncate text-xs">{children}</div>
    </div>
  );
}

function heldHours(position: Position): string {
  if (position.closed_at === null) {
    return "—";
  }
  const held =
    (new Date(position.closed_at).getTime() - new Date(position.opened_at).getTime()) /
    MILLISECONDS_PER_HOUR;
  return held < 1 ? "<1h" : `${Math.round(held)}h`;
}

export function OpenPositionCards({ positions }: { positions: Position[] }) {
  if (positions.length === 0) {
    return <EmptyState>No open positions.</EmptyState>;
  }
  return (
    <ul className="flex flex-col gap-2">
      {positions.map((position) => (
        <li
          key={position.id}
          className="bg-panel-2 rounded-row grid grid-cols-3 items-center gap-3 px-3.5 py-3 md:grid-cols-[1.4fr_repeat(6,minmax(0,1fr))_auto]"
        >
          <div className="min-w-0 max-md:col-span-3">
            <div className="flex items-center gap-2">
              <span className="num text-ink text-[15px] font-medium">{position.symbol}</span>
              <span className="text-ink-3 text-[11px]">{position.timeframe}</span>
              {position.status !== "open" && <StatusBadge status={position.status} />}
            </div>
            <div className="text-ink-3 mt-0.5 truncate text-[11px]" title={position.strategy_name}>
              {position.strategy_name} · {position.mode}
            </div>
          </div>
          <Field label="Entry">
            <Price value={position.average_entry_price} />
            <div className="num text-ink-3 truncate text-[10px]">
              {formatUtc(position.opened_at)}
            </div>
          </Field>
          <Field label="Last">
            <Price value={position.last_price} />
          </Field>
          <Field label="Quantity">
            <Price value={position.quantity} />
          </Field>
          <Field label="Stop">
            <span className="text-negative">
              <Price value={position.stop_price} />
            </span>
          </Field>
          <Field label="Take profit">
            <Price value={position.take_profit_price} />
          </Field>
          <Field label="Unrealized">
            <Pnl value={position.unrealized_pnl} />
          </Field>
          <span
            className="num text-ink-2 bg-hover rounded-md px-2 py-1 text-[11px] whitespace-nowrap max-md:col-span-3 max-md:justify-self-start"
            title="The time exit closes the position at this candle at the latest"
          >
            exits by {formatUtc(position.max_holding_until)}
          </span>
        </li>
      ))}
    </ul>
  );
}

export function ClosedPositionsTable({ positions }: { positions: Position[] }) {
  if (positions.length === 0) {
    return <EmptyState>No closed positions yet.</EmptyState>;
  }
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Closed</TableHead>
          <TableHead>Symbol</TableHead>
          <TableHead>Strategy</TableHead>
          <TableHead>Mode</TableHead>
          <TableHead>Exit</TableHead>
          <TableHead className="text-right">Held</TableHead>
          <TableHead className="text-right">Quantity</TableHead>
          <TableHead className="text-right">Entry</TableHead>
          <TableHead className="text-right">Fees</TableHead>
          <TableHead className="text-right">Realized PnL</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {positions.map((position) => (
          <TableRow key={position.id}>
            <TableCell className="num text-ink-3">
              {position.closed_at === null ? "—" : formatUtc(position.closed_at)}
            </TableCell>
            <TableCell>
              <span className="num text-ink">{position.symbol}</span>{" "}
              <span className="text-ink-3">{position.timeframe}</span>
            </TableCell>
            <TableCell className="text-ink-2 max-w-56 truncate">{position.strategy_name}</TableCell>
            <TableCell className="text-ink-2 text-[11px]">{position.mode}</TableCell>
            <TableCell>
              {position.exit_reason === null ? (
                <span className="text-ink-3">—</span>
              ) : (
                <StatusBadge status={position.exit_reason} />
              )}
            </TableCell>
            <TableCell className="num text-ink-2 text-right">{heldHours(position)}</TableCell>
            <TableCell className="text-right">
              <Price value={position.quantity} />
            </TableCell>
            <TableCell className="text-right">
              <Price value={position.average_entry_price} />
            </TableCell>
            <TableCell className="text-ink-2 text-right">
              <Usdt value={position.fees_total} />
            </TableCell>
            <TableCell className="text-right">
              <Pnl value={position.realized_pnl} />
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}
