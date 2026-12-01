import { Pnl } from "@/components/decimal-text";
import { StatusBadge } from "@/components/status-badge";
import { StrategyStatusControl } from "@/components/strategies/strategy-status-control";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import type { Strategy } from "@/lib/schemas";

export function StrategiesTable({ strategies }: { strategies: Strategy[] }) {
  if (strategies.length === 0) {
    return (
      <p className="text-ink-3 p-8 text-center text-xs">
        No strategies yet. They appear once a hypothesis gets a spec in the research pipeline.
      </p>
    );
  }
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Strategy</TableHead>
          <TableHead>Status</TableHead>
          <TableHead>Hypothesis</TableHead>
          <TableHead className="text-right">Paper positions</TableHead>
          <TableHead className="text-right">Realized PnL</TableHead>
          <TableHead className="text-right">Control</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {strategies.map((strategy) => (
          <TableRow key={strategy.id}>
            <TableCell className="max-w-72 whitespace-normal max-md:min-w-44">
              <div className="text-ink">{strategy.name}</div>
              <div className="text-ink-3 text-[11px]">
                {strategy.timeframe ?? "no timeframe"} · {strategy.symbols.join(", ")}
              </div>
            </TableCell>
            <TableCell>
              <StatusBadge status={strategy.status} />
            </TableCell>
            <TableCell className="max-w-80 whitespace-normal max-md:min-w-52">
              <div>{strategy.hypothesis_title}</div>
              <div className="mt-1">
                <StatusBadge status={strategy.hypothesis_status} />
              </div>
            </TableCell>
            <TableCell className="num text-right">
              {strategy.open_position_count} open
              <div className="text-ink-3 text-[11px]">{strategy.closed_position_count} closed</div>
            </TableCell>
            <TableCell className="text-right">
              <Pnl value={strategy.realized_pnl_total} />
            </TableCell>
            <TableCell className="text-right">
              <StrategyStatusControl strategy={strategy} />
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}
