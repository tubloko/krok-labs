"use client";

import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ReferenceLine,
  XAxis,
  YAxis,
} from "recharts";
import {
  ChartContainer,
  ChartTooltip,
  ChartTooltipContent,
  type ChartConfig,
} from "@/components/ui/chart";
import type { IllustrativeExample } from "@/lib/public-data";

const CHART_CLASS =
  "aspect-auto h-64 w-full text-[10px] [&_.recharts-cartesian-axis-tick_text]:font-mono";

const EQUITY_CONFIG = {
  train: { label: "Train", color: "var(--kl-ink-3)" },
  validation: { label: "Validation", color: "var(--kl-warn)" },
  final: { label: "Final test", color: "var(--kl-up)" },
} satisfies ChartConfig;

/** Equity per period as three areas, so the hand-off from train to held-out data is visible. */
export function IllustrativeEquityChart({ example }: { example: IllustrativeExample }) {
  const rows = example.equity.map((point, index, all) => {
    const next = all[index + 1];
    // Each period's series also carries the first point of the next period, so the line joins.
    const joins = (period: string) => point.period === period || next?.period === period;
    return {
      month: point.month,
      train: point.period === "train" ? point.equity : undefined,
      validation: joins("validation") && point.period !== "final-test" ? point.equity : undefined,
      final: joins("final-test") ? point.equity : undefined,
    };
  });
  return (
    <ChartContainer config={EQUITY_CONFIG} className={CHART_CLASS}>
      <AreaChart data={rows} margin={{ top: 6, left: 0, right: 8, bottom: 0 }}>
        <CartesianGrid vertical={false} stroke="var(--kl-line-soft)" />
        <XAxis dataKey="month" tickLine={false} axisLine={false} minTickGap={40} />
        <YAxis tickLine={false} axisLine={false} width={44} domain={["auto", "auto"]} />
        <ChartTooltip content={<ChartTooltipContent />} />
        {(["train", "validation", "final"] as const).map((key) => (
          <Area
            key={key}
            dataKey={key}
            type="monotone"
            stroke={`var(--color-${key})`}
            strokeWidth={1.6}
            fill={`var(--color-${key})`}
            fillOpacity={0.08}
            dot={false}
            connectNulls={false}
            isAnimationActive={false}
          />
        ))}
      </AreaChart>
    </ChartContainer>
  );
}

const NULL_CONFIG = {
  count: { label: "Random-entry strategies", color: "var(--kl-ink-3)" },
} satisfies ChartConfig;

/** The 1,000 random-entry profit factors, with the strategy's own as a reference line. */
export function NullBaselineChart({ example }: { example: IllustrativeExample }) {
  const { histogram, strategy_profit_factor: strategyPf } = example.null_baseline;
  const strategyBin = histogram.reduce(
    (best, bin) => (bin.from <= strategyPf ? bin.bin : best),
    histogram[0]?.bin ?? "",
  );
  return (
    <ChartContainer config={NULL_CONFIG} className={CHART_CLASS}>
      <BarChart data={histogram} margin={{ top: 18, left: 0, right: 8, bottom: 0 }}>
        <CartesianGrid vertical={false} stroke="var(--kl-line-soft)" />
        <XAxis dataKey="bin" tickLine={false} axisLine={false} minTickGap={16} />
        <YAxis tickLine={false} axisLine={false} width={36} />
        <ChartTooltip
          content={<ChartTooltipContent labelFormatter={(label) => `PF from ${label}`} />}
        />
        <Bar
          dataKey="count"
          fill="var(--color-count)"
          radius={[2, 2, 0, 0]}
          isAnimationActive={false}
        />
        <ReferenceLine
          x={strategyBin}
          stroke="var(--kl-accent)"
          strokeWidth={2}
          label={{
            value: `strategy PF ${strategyPf.toFixed(2)}`,
            position: "top",
            fill: "var(--kl-accent)",
            fontSize: 11,
          }}
        />
      </BarChart>
    </ChartContainer>
  );
}

const WALK_CONFIG = {
  return_pct: { label: "Window return %", color: "var(--kl-up)" },
} satisfies ChartConfig;

export function WalkForwardChart({ example }: { example: IllustrativeExample }) {
  return (
    <ChartContainer config={WALK_CONFIG} className={CHART_CLASS}>
      <BarChart data={example.walk_forward} margin={{ top: 6, left: 0, right: 8, bottom: 0 }}>
        <CartesianGrid vertical={false} stroke="var(--kl-line-soft)" />
        <XAxis dataKey="window" tickLine={false} axisLine={false} />
        <YAxis tickLine={false} axisLine={false} width={36} unit="%" />
        <ReferenceLine y={0} stroke="var(--kl-line-strong)" />
        <ChartTooltip content={<ChartTooltipContent />} />
        <Bar dataKey="return_pct" radius={[2, 2, 0, 0]} isAnimationActive={false}>
          {example.walk_forward.map((window) => (
            <Cell
              key={window.window}
              fill={window.return_pct >= 0 ? "var(--kl-up)" : "var(--kl-down)"}
            />
          ))}
        </Bar>
      </BarChart>
    </ChartContainer>
  );
}
