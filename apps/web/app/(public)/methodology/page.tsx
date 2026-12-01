import type { Metadata } from "next";
import Link from "next/link";
import { Card, PageHeader, Section } from "@/components/public/page-header";

export const metadata: Metadata = {
  title: "Methodology",
  description:
    "How Krok Labs judges a strategy: one physical data split, an execution contract with fees and slippage, a null baseline of 1,000 random-entry strategies, walk-forward, parameter-neighborhood robustness, adversarial review and a one-shot final test.",
  alternates: { canonical: "/methodology" },
};

const SPLIT = [
  {
    name: "Train",
    range: "2017-08 to 2024-10",
    note: "Everything a hypothesis may be built and tuned on.",
    width: "72%",
  },
  {
    name: "Validation",
    range: "2024-11 to 2026-04",
    note: "Held out; every touch is counted.",
    width: "18%",
  },
  {
    name: "Final test",
    range: "2026-05 onward",
    note: "Read once per candidate, by one manual command.",
    width: "10%",
  },
];

const GATES = [
  {
    name: "Train backtest",
    question: "Does it make money after costs on the data it was built from?",
    rule: "Profit factor ≥ 1.05, at least 40 trades, max drawdown ≤ 50% (thresholds v4), on one shared account across all of the spec's symbols.",
  },
  {
    name: "Null baseline",
    question: "Is it better than random timing?",
    rule: "1,000 seeded strategies enter at random with the same exits, exposure and trade count. The strategy must beat their 95th percentile. Added after an audit found an early survivor indistinguishable from random entries.",
  },
  {
    name: "Profit concentration",
    question: "Is the edge spread out, or a few lucky trades?",
    rule: "It has to survive without its top trades and be spread across years.",
  },
  {
    name: "Walk-forward",
    question: "Does it hold up out of sample, window after window?",
    rule: "Profitable in enough rolling out-of-sample windows (v1 asked for 60%).",
  },
  {
    name: "Parameter neighborhood",
    question: "Is it a plateau or a spike?",
    rule: "Every parameter is perturbed by ±20%; no perturbation may collapse the result.",
  },
  {
    name: "Cross-asset",
    question: "Does it only work on the coins it was picked for?",
    rule: "No catastrophe on any of 24 symbols, profitable on most.",
  },
  {
    name: "Regime split",
    question: "Does it need one market regime?",
    rule: "It must work with BTC both above and below its 200-day average.",
  },
  {
    name: "Validation window",
    question: "Does it work on data it never saw?",
    rule: "Profit factor ≥ 1.05 on the held-out window. Touches are counted, so the window is not reused silently.",
  },
  {
    name: "Adversarial review",
    question: "Can a second model break the numbers?",
    rule: "A different model attacks the metrics, not the prose, against a fixed checklist.",
  },
  {
    name: "One-shot final test",
    question: "Does it pass an exam that cannot be retaken?",
    rule: "Profit factor ≥ 1.05, at least 10 trades and max drawdown ≤ 35% on the untouched final-test range. One shot per candidate, ever; once a family has been examined, the window is spent for that family.",
  },
];

const CONTRACT = [
  ["Fees", "0.10% per side, on every fill"],
  ["Slippage", "0.05% per fill"],
  [
    "Fill timing",
    "Signal on a closed bar, fill at the next bar's open; a missed fill expires, it is never filled late",
  ],
  ["Capital", "One shared account across all symbols; entries are skipped when cash runs out"],
  [
    "Stops",
    "Anchored to the actual fill price and checked from the entry bar on; when one bar touches both stop and target, the stop wins",
  ],
  [
    "Data",
    "Closed candles only, UTC only, no look-ahead; money is exact decimals in the execution path",
  ],
];

export default function MethodologyPage() {
  return (
    <>
      <PageHeader eyebrow="Methodology" title="A machine for telling working ideas from illusions">
        <p>
          A strategy is data, not code: a strict spec built from a small vocabulary of indicator
          blocks. The same block functions drive the backtest, every validation gate, the live
          scanner and paper/live execution, so what is tested is what would trade.
        </p>
        <p>
          Success criteria are fixed before the first backtest. Thresholds change only through
          recorded decisions (v1 → v2-audit → v3-exec → v4), never to rescue a candidate.
        </p>
      </PageHeader>

      <Section
        id="data-split"
        title="One data split, physically separated"
        description="Binance spot candles for USDT pairs, split once. The final-test set lives in its own directory that research code cannot read."
      >
        <Card>
          <div className="flex h-3 overflow-hidden rounded-full">
            <div className="bg-ink-3/60" style={{ width: SPLIT[0]?.width }} />
            <div className="bg-warning/70" style={{ width: SPLIT[1]?.width }} />
            <div className="bg-positive/80" style={{ width: SPLIT[2]?.width }} />
          </div>
          <dl className="mt-5 grid gap-4 md:grid-cols-3">
            {SPLIT.map((part) => (
              <div key={part.name}>
                <dt className="text-ink text-[13px] font-medium">{part.name}</dt>
                <dd className="num text-ink-2 text-xs">{part.range}</dd>
                <dd className="text-ink-3 mt-1 text-xs">{part.note}</dd>
              </div>
            ))}
          </dl>
        </Card>
      </Section>

      <Section
        id="gates"
        title="The gates"
        description="Each gate asks one question. A hypothesis stops at the first gate it fails, so later data stays unspent."
      >
        <ol className="grid gap-3 md:grid-cols-2">
          {GATES.map((gate, index) => (
            <li key={gate.name} className="bg-panel border-line rounded-card border p-5">
              <div className="flex items-baseline gap-3">
                <span className="num text-brand text-xs">{String(index + 1).padStart(2, "0")}</span>
                <h3 className="font-display text-ink text-[15px] font-semibold">{gate.name}</h3>
              </div>
              <p className="text-ink mt-2 text-[13px]">{gate.question}</p>
              <p className="text-ink-2 mt-1.5 text-[13px] leading-relaxed">{gate.rule}</p>
            </li>
          ))}
        </ol>
        <p className="text-ink-3 text-xs">
          Human approval is always the last gate, and a live order needs a further explicit
          confirmation per signal.
        </p>
      </Section>

      <Section
        id="execution-contract"
        title="The execution contract and costs"
        description="One definition of how a strategy trades, binding for the backtest, every gate (null strategies included), the scanner and paper/live execution. Where an implementation disagrees with it, the implementation is the bug."
      >
        <Card className="p-0">
          <dl>
            {CONTRACT.map(([term, detail]) => (
              <div
                key={term}
                className="border-line-soft grid gap-1 border-t px-5 py-3.5 first:border-t-0 md:grid-cols-[10rem_minmax(0,1fr)]"
              >
                <dt className="text-ink text-[13px] font-medium">{term}</dt>
                <dd className="text-ink-2 text-[13px]">{detail}</dd>
              </div>
            ))}
          </dl>
        </Card>
      </Section>

      <Section
        id="calibration"
        title="Calibrating the funnel itself"
        description="A funnel is only useful if it rejects noise and admits real edges."
      >
        <div className="grid gap-4 md:grid-cols-2">
          <Card>
            <p className="num text-ink text-3xl">0 / 200</p>
            <p className="text-ink-2 mt-2 text-[13px] leading-relaxed">
              synthetic random-entry strategies passed the v4 funnel. It does not admit noise.
            </p>
          </Card>
          <Card>
            <p className="num text-ink text-3xl">4%</p>
            <p className="text-ink-2 mt-2 text-[13px] leading-relaxed">
              of planted 0.4%-per-trade edges passed the original v1 thresholds, which is why they
              were recalibrated: v1 rejected noise but had almost no power.
            </p>
          </Card>
        </div>
      </Section>

      <Section id="limits" title="What a pass does not mean">
        <Card>
          <p className="text-ink-2 text-[13px] leading-relaxed">
            One validation window, small samples and hundreds of trials make any single pass weak
            evidence. A final-test pass licenses forward paper trading, not an edge claim; the
            project&apos;s registered execution experiment explicitly does not count profit as a
            success criterion.{" "}
            <Link href="/examples" className="text-brand hover:underline">
              See how a report reads →
            </Link>
          </p>
        </Card>
      </Section>
    </>
  );
}
