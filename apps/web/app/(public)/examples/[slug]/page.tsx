import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import {
  IllustrativeEquityChart,
  NullBaselineChart,
  WalkForwardChart,
} from "@/components/public/example-charts";
import { Card, IllustrativeBadge } from "@/components/public/page-header";
import { exampleBySlug, illustrativeExamples } from "@/lib/public-data";
import { cn } from "@/lib/utils";

type Params = { params: Promise<{ slug: string }> };

export const dynamicParams = false;

export function generateStaticParams() {
  return illustrativeExamples.map((example) => ({ slug: example.slug }));
}

export async function generateMetadata({ params }: Params): Promise<Metadata> {
  const example = exampleBySlug((await params).slug);
  if (example === undefined) {
    return {};
  }
  return {
    title: `${example.title} (illustrative)`,
    description: `Illustrative report on synthetic data. ${example.summary}`,
    alternates: { canonical: `/examples/${example.slug}` },
  };
}

const RESULT_STYLES = {
  pass: "text-positive",
  fail: "text-negative",
  "not-run": "text-ink-3",
} as const;
const RESULT_LABELS = { pass: "Pass", fail: "Fail", "not-run": "Not run" } as const;

function formatRatio(value: number | null) {
  return value === null ? "—" : value.toFixed(2);
}
function formatPercent(value: number | null) {
  return value === null ? "—" : `${Math.round(value * 100)}%`;
}

export default async function ExamplePage({ params }: Params) {
  const example = exampleBySlug((await params).slug);
  if (example === undefined) {
    notFound();
  }
  return (
    <>
      <nav aria-label="Breadcrumb" className="text-ink-3 text-xs">
        <Link href="/examples" className="hover:text-ink">
          Examples
        </Link>{" "}
        / <span className="text-ink-2">{example.slug}</span>
      </nav>

      <header className="max-w-3xl space-y-4">
        <IllustrativeBadge />
        <h1 className="font-display text-ink text-3xl leading-tight font-semibold tracking-tight md:text-4xl">
          {example.title}
        </h1>
        <p className="text-ink-2 text-[15px] leading-relaxed">{example.summary}</p>
        <p className="text-ink-3 text-xs">
          {example.timeframe} · {example.symbols.join(", ")}
        </p>
      </header>

      <div
        role="note"
        className="border-warning/40 bg-warning/10 text-ink-2 rounded-card border px-4 py-3 text-[13px]"
      >
        <strong className="text-warning">Illustrative.</strong> Every number on this page is
        synthetic, generated to show the report format. It is not a backtest of a real strategy, not
        real money and not a performance claim.
      </div>

      <div className="grid gap-4 lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)]">
        <Card>
          <h2 className="font-display text-ink mb-1 text-base font-semibold">Equity by period</h2>
          <p className="text-ink-3 mb-3 text-xs">
            Train (grey), validation (amber) and final test (green); a period that was never reached
            is not drawn.
          </p>
          <IllustrativeEquityChart example={example} />
          <div className="-mx-5 mt-5 overflow-x-auto">
            <table className="w-full min-w-[32rem] text-[13px]">
              <thead className="text-ink-3 text-left text-[11px]">
                <tr>
                  {["Period", "Profit factor", "Trades", "Max drawdown", "Win rate"].map(
                    (label) => (
                      <th key={label} scope="col" className="px-5 py-3 font-normal">
                        {label}
                      </th>
                    ),
                  )}
                </tr>
              </thead>
              <tbody>
                {example.metrics.map((row) => (
                  <tr key={row.period} className="border-line-soft border-t">
                    <td className="text-ink px-5 py-3 capitalize">
                      {row.period.replace("-", " ")}
                    </td>
                    <td className="num px-5 py-3">{formatRatio(row.profit_factor)}</td>
                    <td className="num px-5 py-3">{row.trades ?? "—"}</td>
                    <td className="num px-5 py-3">{formatPercent(row.max_drawdown)}</td>
                    <td className="num px-5 py-3">{formatPercent(row.win_rate)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
        <Card className="p-0">
          <h2 className="font-display text-ink px-5 pt-5 text-base font-semibold">Gate results</h2>
          <ol className="mt-2">
            {example.gates.map((gate) => (
              <li
                key={gate.gate}
                className="border-line-soft grid grid-cols-[minmax(0,1fr)_auto] gap-x-3 border-t px-5 py-2.5"
              >
                <span className="text-ink text-[13px]">{gate.gate}</span>
                <span className={cn("text-[12px] font-medium", RESULT_STYLES[gate.result])}>
                  {RESULT_LABELS[gate.result]}
                </span>
                <span className="text-ink-3 col-span-2 text-xs">{gate.detail}</span>
              </li>
            ))}
          </ol>
        </Card>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <h2 className="font-display text-ink mb-1 text-base font-semibold">Null baseline</h2>
          <p className="text-ink-3 mb-3 text-xs">
            Profit factors of 1,000 seeded random-entry strategies with the same exits and exposure.
            The strategy beats {(example.null_baseline.percentile * 100).toFixed(1)}% of them; the
            gate needs 95%.
          </p>
          <NullBaselineChart example={example} />
        </Card>
        <Card>
          <h2 className="font-display text-ink mb-1 text-base font-semibold">
            Walk-forward windows
          </h2>
          <p className="text-ink-3 mb-3 text-xs">
            Return of each rolling out-of-sample window on the training data.
          </p>
          <WalkForwardChart example={example} />
        </Card>
      </div>

      <p className="text-ink-2 max-w-3xl text-[14px] leading-relaxed">
        <span className="text-ink font-medium">Outcome: </span>
        {example.outcome}
      </p>
    </>
  );
}
