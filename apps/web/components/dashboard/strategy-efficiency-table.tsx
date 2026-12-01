import { Pnl } from "@/components/decimal-text";
import { StatusBadge } from "@/components/status-badge";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatDecimal, formatPercent } from "@/lib/format";
import type { DashboardStrategy } from "@/lib/schemas";
import { cn } from "@/lib/utils";

// docs/decisions.md (2026-11-08, dashboard v1): efficiency over fewer closed trades is luck,
// shown greyed and never used to rank.
export const MINIMUM_CLOSED_TRADES_TO_RANK = 30;
export const SAMPLE_TOO_SMALL_TITLE = "n < 30 closed trades: sample too small to rank";

type Cell = { text: string; greyed: boolean; title: string | undefined };

export function returnPerDollarDayCell(strategy: DashboardStrategy): Cell {
  const value = strategy.actual_return_per_dollar_day;
  const greyed = strategy.closed_trade_count < MINIMUM_CLOSED_TRADES_TO_RANK;
  return {
    text: value === null ? "—" : formatPercent(value, { fractionDigits: 2, signed: true }),
    greyed,
    title: greyed ? SAMPLE_TOO_SMALL_TITLE : undefined,
  };
}

function Fraction({ value, fractionDigits }: { value: string | null; fractionDigits: number }) {
  if (value === null) {
    return <span className="text-muted-foreground">—</span>;
  }
  return <span className="font-mono tabular-nums">{formatPercent(value, { fractionDigits })}</span>;
}

export function StrategyEfficiencyTable({ strategies }: { strategies: DashboardStrategy[] }) {
  if (strategies.length === 0) {
    return (
      <p className="text-ink-3 p-6 text-center text-xs">No strategy accounts in this mode yet.</p>
    );
  }
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Strategy</TableHead>
          <TableHead>Status</TableHead>
          <TableHead className="text-right">Trades (n)</TableHead>
          <TableHead className="text-right">Win rate</TableHead>
          <TableHead className="text-right">Realized PnL</TableHead>
          <TableHead className="text-right">Unrealized PnL</TableHead>
          <TableHead className="text-right">Utilization</TableHead>
          <TableHead className="text-right">%/dollar-day</TableHead>
          <TableHead className="text-right">Train PF</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {strategies.map((strategy) => {
          const efficiency = returnPerDollarDayCell(strategy);
          return (
            <TableRow key={strategy.strategy_id}>
              <TableCell className="text-ink max-w-72 whitespace-normal max-md:min-w-44">
                {strategy.strategy_name}
              </TableCell>
              <TableCell>
                <StatusBadge status={strategy.status} />
              </TableCell>
              <TableCell className="num text-right">{strategy.closed_trade_count}</TableCell>
              <TableCell className="text-right">
                <Fraction value={strategy.win_rate} fractionDigits={0} />
              </TableCell>
              <TableCell className="text-right">
                <Pnl value={strategy.realized_pnl} />
              </TableCell>
              <TableCell className="text-right">
                <Pnl value={strategy.unrealized_pnl} />
              </TableCell>
              <TableCell className="text-right">
                <Fraction value={strategy.utilization_fraction} fractionDigits={1} />
              </TableCell>
              <TableCell
                data-testid={`return-per-dollar-day-${strategy.strategy_id}`}
                data-greyed={efficiency.greyed}
                title={efficiency.title}
                className={cn(
                  "text-right font-mono tabular-nums",
                  efficiency.greyed && "text-ink-3 opacity-60",
                )}
              >
                {efficiency.text}
              </TableCell>
              <TableCell className="text-ink-2 num text-right">
                {strategy.train_profit_factor === null
                  ? "—"
                  : formatDecimal(strategy.train_profit_factor, { fractionDigits: 2 })}
              </TableCell>
            </TableRow>
          );
        })}
      </TableBody>
    </Table>
  );
}
