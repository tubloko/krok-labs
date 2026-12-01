"use client";

import { Area, AreaChart, CartesianGrid, XAxis, YAxis } from "recharts";
import {
  ChartContainer,
  ChartTooltip,
  ChartTooltipContent,
  type ChartConfig,
} from "@/components/ui/chart";
import { formatUsdt, formatUtc } from "@/lib/format";
import type { EquityCurve } from "@/lib/schemas";

const CHART_CONFIG = {
  plotted: { label: "Equity", color: "var(--kl-accent)" },
} satisfies ChartConfig;

type ChartRow = { taken_at: string; equity: string; plotted: number };

function isChartRow(value: unknown): value is ChartRow {
  return (
    typeof value === "object" &&
    value !== null &&
    "taken_at" in value &&
    typeof value.taken_at === "string" &&
    "equity" in value &&
    typeof value.equity === "string"
  );
}

/** Fills its flex parent's remaining height; below md, where panels size to content, a fixed one. */
export function EquityChart({ curve }: { curve: EquityCurve }) {
  return (
    <div className="relative min-h-0 flex-1 max-md:h-52 max-md:flex-none">
      <EquityChartBody curve={curve} />
    </div>
  );
}

function EquityChartBody({ curve }: { curve: EquityCurve }) {
  if (curve.points.length === 0) {
    return (
      <p className="text-ink-3 flex h-full items-center justify-center text-xs">
        No {curve.mode} account snapshots recorded yet.
      </p>
    );
  }
  // Number() only positions a point on the axis; every figure shown is the engine's string.
  const rows: ChartRow[] = curve.points.map((point) => ({
    taken_at: point.taken_at,
    equity: point.equity,
    plotted: Number(point.equity),
  }));
  return (
    <ChartContainer
      config={CHART_CONFIG}
      className="absolute inset-0 aspect-auto text-[10px] [&_.recharts-cartesian-axis-tick_text]:font-mono"
    >
      <AreaChart data={rows} margin={{ top: 4, left: 0, right: 4, bottom: 0 }}>
        <CartesianGrid vertical={false} stroke="var(--kl-line-soft)" />
        <XAxis
          dataKey="taken_at"
          tickLine={false}
          axisLine={false}
          minTickGap={48}
          tickFormatter={(takenAt: string) => takenAt.slice(5, 10)}
        />
        <YAxis domain={["auto", "auto"]} tickLine={false} axisLine={false} width={48} />
        <ChartTooltip
          content={
            <ChartTooltipContent
              hideIndicator
              labelFormatter={(_label, payload) => {
                const row: unknown = payload[0]?.payload;
                return isChartRow(row) ? formatUtc(row.taken_at) : null;
              }}
              formatter={(_value, _name, item) => {
                const row: unknown = item.payload;
                return isChartRow(row) ? `${formatUsdt(row.equity)} USDT` : null;
              }}
            />
          }
        />
        <Area
          dataKey="plotted"
          type="linear"
          stroke="var(--color-plotted)"
          strokeWidth={1.6}
          fill="var(--kl-accent-fill)"
          fillOpacity={1}
          dot={false}
          activeDot={{ r: 3, strokeWidth: 0, fill: "var(--color-plotted)" }}
          isAnimationActive={false}
        />
      </AreaChart>
    </ChartContainer>
  );
}
