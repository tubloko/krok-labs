import type { Metadata } from "next";
import Link from "next/link";
import { IllustrativeBadge, PageHeader } from "@/components/public/page-header";
import { illustrativeExamples } from "@/lib/public-data";

export const metadata: Metadata = {
  title: "Illustrative backtest reports",
  description:
    "How a Krok Labs validation report reads, shown on synthetic data: a candidate that passes every gate, one that dies on the held-out window, and one that random entries match.",
  alternates: { canonical: "/examples" },
};

export default function ExamplesPage() {
  return (
    <>
      <PageHeader eyebrow="Examples" title="How a validation report reads">
        <p>
          Three typical outcomes of the funnel, drawn on <strong>synthetic data</strong>. The
          numbers are made up to illustrate the report format; they are not the results of any real
          strategy and say nothing about future returns.
        </p>
      </PageHeader>
      <ul className="grid gap-4 md:grid-cols-3">
        {illustrativeExamples.map((example) => {
          const failed = example.gates.find((gate) => gate.result === "fail");
          return (
            <li key={example.slug}>
              <Link
                href={`/examples/${example.slug}`}
                className="bg-panel border-line rounded-panel hover:border-line-strong flex h-full flex-col gap-3 border p-5 transition-colors"
              >
                <IllustrativeBadge />
                <h2 className="font-display text-ink text-lg leading-snug font-semibold">
                  {example.title}
                </h2>
                <p className="text-ink-2 text-[13px] leading-relaxed">{example.summary}</p>
                <p
                  className={`mt-auto pt-2 text-[13px] font-medium ${failed ? "text-negative" : "text-positive"}`}
                >
                  {failed ? `Stopped at: ${failed.gate}` : "Passed every gate"}
                </p>
              </Link>
            </li>
          );
        })}
      </ul>
    </>
  );
}
