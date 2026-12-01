import type { Metadata } from "next";
import Link from "next/link";
import { ContactForm } from "@/components/public/contact-form";
import { SocialLinks } from "@/components/public/social-links";
import { Pipeline, StageDistribution } from "@/components/public/funnel";
import { Card, PageHeader, Section } from "@/components/public/page-header";
import { StagePill } from "@/components/public/stage-pill";
import { StatCard } from "@/components/stat-card";
import {
  families,
  familyFunnel,
  GROUP_LABELS,
  ledger,
  STAGES,
  STAGE_SHORT_LABELS,
} from "@/lib/public-data";

export const metadata: Metadata = {
  title: "Research overview",
  description:
    "~680 crypto strategy hypotheses in 40 mechanism families, run through a pre-registered validation funnel. Two families passed the one-shot final test; most died on data they were not built from.",
  alternates: { canonical: "/research" },
};

const LESSONS = [
  {
    title: "Most ideas die where they should",
    body: "29 of 40 families never got a member past the train-side gates (null baseline, robustness, walk-forward and the rest). That is the funnel working: it stops ideas before they can spend the held-out data.",
  },
  {
    title: "The held-out window is the real wall",
    body: "Seven families looked real on training data and then lost money on the 2024-11 to 2026-04 validation window. Positioning-driven effects paid during the 2021-2024 leverage era and stopped after it.",
  },
  {
    title: "More conditions make it worse",
    body: "Refining a near-miss with extra filters (volume, bar shape, weekday) shrinks the sample and lowers the result. Each added condition has to earn its place against the null baseline.",
  },
  {
    title: "A pass is weak evidence",
    body: "Two families passed the one-shot final test, and the adversarial review later rejected one of them. Small samples, one validation window and many trials mean a pass licenses forward paper trading, not an edge claim.",
  },
];

export default function ResearchOverviewPage() {
  const funnel = familyFunnel();
  const hypothesesApprox = families.reduce((sum, family) => sum + family.members_approx, 0);
  const groups = Object.keys(GROUP_LABELS);

  return (
    <>
      <PageHeader eyebrow="Research overview" title="What survives an honest validation funnel?">
        <p>
          Krok Labs is a research-to-execution workbench for crypto spot strategies. An AI generator
          (or a human) proposes a strategy as a strict data spec, never as code, and every
          hypothesis is judged against success criteria fixed before its first backtest, on data it
          was not built from.
        </p>
        <p>
          This page summarises the outcome of that search. Most hypotheses failed, and the
          interesting part is <em>where</em> they failed.
        </p>
      </PageHeader>

      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <StatCard
          label="Hypotheses"
          value={ledger.hypothesis_rows}
          footnote={`database rows, snapshot ${ledger.snapshot_date}`}
        />
        <StatCard
          label="Mechanism families"
          value={funnel.tested}
          footnote={`~${hypothesesApprox} members in the ledger`}
        />
        <StatCard
          label="Passed final test"
          value={<span className="text-positive">{funnel.passedFinalTest}</span>}
          footnote="families, one shot each"
        />
        <StatCard
          label="Still approved"
          value={funnel.approved}
          footnote="after adversarial review"
        />
      </div>

      <Section
        id="pipeline"
        title="The pipeline"
        description={
          <>
            Counts are families whose best member reached at least that step. The ledger records
            each family&apos;s deepest step, not every hypothesis&apos;s, so per-hypothesis gate
            counts are not published.{" "}
            <Link href="/methodology" className="text-brand hover:underline">
              How each gate works →
            </Link>
          </>
        }
      >
        <Pipeline
          steps={[
            {
              title: "Hypothesis",
              detail:
                "A mechanism claim and pre-registered success criteria, filled into a strict spec.",
              count: String(ledger.hypothesis_rows),
              countLabel: `hypotheses in ${funnel.tested} families`,
            },
            {
              title: "Train-side gates",
              detail:
                "Backtest after costs, null baseline, concentration, walk-forward, neighborhood, cross-asset, regime.",
              count: String(funnel.passedTrainSide),
              countLabel: "families passed",
            },
            {
              title: "Validation window",
              detail:
                "Held-out 2024-11 to 2026-04, never used to build the idea. Touches are counted.",
              count: String(funnel.passedValidation),
              countLabel: "families passed",
              tone: "brand",
            },
            {
              title: "Adversarial review",
              detail:
                "A second model attacks the numbers, not the prose, against a fixed checklist.",
              count: String(funnel.passedReview),
              countLabel: "families passed",
            },
            {
              title: "One-shot final test",
              detail: "A single irreversible exam on 2026-05 onward, data no one had read.",
              count: String(funnel.passedFinalTest),
              countLabel: "families passed",
              tone: "positive",
            },
            {
              title: "Human approval",
              detail:
                "Always the last gate; any live order needs a further confirmation per signal.",
              count: String(funnel.approved),
              countLabel: "family approved for forward paper",
            },
          ]}
        />
      </Section>

      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.15fr)]">
        <Card>
          <h2 className="font-display text-ink mb-1 text-base font-semibold">
            Where the families died
          </h2>
          <p className="text-ink-3 mb-5 text-xs">
            Deepest stage reached by each family&apos;s best member. Hypothesis counts are the
            ledger&apos;s approximate member counts.
          </p>
          <StageDistribution families={families} />
        </Card>
        <Card className="overflow-x-auto">
          <h2 className="font-display text-ink mb-1 text-base font-semibold">By data plane</h2>
          <p className="text-ink-3 mb-4 text-xs">
            Families per vocabulary group and the deepest stage they reached.
          </p>
          <table className="w-full min-w-[30rem] text-[13px]">
            <thead>
              <tr className="text-ink-3 text-left text-[11px]">
                <th className="py-1.5 pr-2 font-normal">Group</th>
                {STAGES.map((stage) => (
                  <th key={stage} className="px-2 py-1.5 text-right font-normal">
                    {STAGE_SHORT_LABELS[stage]}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {groups.map((group) => {
                const inGroup = families.filter((family) => family.group === group);
                return (
                  <tr key={group} className="border-line-soft border-t">
                    <td className="text-ink py-2 pr-2">{GROUP_LABELS[group]}</td>
                    {STAGES.map((stage) => {
                      const count = inGroup.filter(
                        (family) => family.deepest_stage === stage,
                      ).length;
                      return (
                        <td
                          key={stage}
                          className={`num px-2 py-2 text-right ${count === 0 ? "text-ink-3" : "text-ink"}`}
                        >
                          {count === 0 ? "·" : count}
                        </td>
                      );
                    })}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </Card>
      </div>

      <Section id="survivors" title="The two families that passed the final test">
        <div className="grid gap-4 md:grid-cols-2">
          {families
            .filter((family) => family.deepest_stage === "final-test")
            .map((family) => (
              <Link
                key={family.number}
                href={`/families/${family.number}`}
                className="bg-panel border-line rounded-panel hover:border-line-strong block space-y-3 border p-5 transition-colors"
              >
                <div className="flex items-center gap-2">
                  <span className="num text-ink-3 text-xs">#{family.number}</span>
                  <StagePill stage={family.deepest_stage} />
                </div>
                <h3 className="font-display text-ink text-lg font-semibold">{family.name}</h3>
                <p className="text-ink-2 text-[13px] leading-relaxed">{family.lesson}</p>
              </Link>
            ))}
        </div>
      </Section>

      <Section id="lessons" title="What the search taught">
        <div className="grid gap-4 md:grid-cols-2">
          {LESSONS.map((lesson) => (
            <Card key={lesson.title}>
              <h3 className="font-display text-ink mb-2 text-[15px] font-semibold">
                {lesson.title}
              </h3>
              <p className="text-ink-2 text-[13px] leading-relaxed">{lesson.body}</p>
            </Card>
          ))}
        </div>
        <p className="text-ink-3 text-xs">
          Source: the project&apos;s research family ledger (snapshot {ledger.snapshot_date}).{" "}
          <Link href="/families" className="text-brand hover:underline">
            Explore all {families.length} families →
          </Link>
        </p>
      </Section>

      <Section
        id="contact"
        title="Contact"
        description="Questions, corrections or ideas about the research? Leave a message here."
      >
        <ContactForm />
        <SocialLinks />
      </Section>
    </>
  );
}
