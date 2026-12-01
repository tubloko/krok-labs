import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { Card } from "@/components/public/page-header";
import { StagePill, StatusPill } from "@/components/public/stage-pill";
import {
  familyByNumber,
  families,
  GROUP_LABELS,
  STAGES,
  STAGE_LABELS,
  STAGE_SHORT_LABELS,
  stageIndex,
} from "@/lib/public-data";
import { cn } from "@/lib/utils";

type Params = { params: Promise<{ number: string }> };

export const dynamicParams = false;

export function generateStaticParams() {
  return families.map((family) => ({ number: String(family.number) }));
}

async function familyFromParams({ params }: Params) {
  const { number } = await params;
  return /^\d+$/.test(number) ? familyByNumber(Number(number)) : undefined;
}

export async function generateMetadata(props: Params): Promise<Metadata> {
  const family = await familyFromParams(props);
  if (family === undefined) {
    return {};
  }
  return {
    title: `#${family.number} ${family.name}`,
    description:
      `${family.mechanism}. Deepest stage: ${STAGE_LABELS[family.deepest_stage].toLowerCase()}. ${family.lesson}`.slice(
        0,
        300,
      ),
    alternates: { canonical: `/families/${family.number}` },
  };
}

function StageTrack({ reached }: { reached: (typeof STAGES)[number] }) {
  const reachedIndex = stageIndex(reached);
  return (
    <ol className="grid grid-cols-2 gap-2 md:grid-cols-4">
      {STAGES.map((stage, index) => {
        const state =
          index < reachedIndex ? "passed" : index === reachedIndex ? "ended" : "not-reached";
        const passedAll = reached === "final-test" && index === reachedIndex;
        return (
          <li
            key={stage}
            className={cn(
              "rounded-card border p-3",
              state === "passed" && "border-positive/30 bg-positive/5",
              state === "ended" &&
                (passedAll
                  ? "border-positive/50 bg-positive/10"
                  : "border-brand-border bg-brand-tint"),
              state === "not-reached" && "border-line opacity-55",
            )}
          >
            <span className="text-ink-3 block text-[11px] tracking-[.04em] uppercase">
              {state === "passed"
                ? "Passed"
                : state === "ended"
                  ? passedAll
                    ? "Passed"
                    : "Stopped here"
                  : "Not reached"}
            </span>
            <span className="text-ink mt-1 block text-[13px] font-medium">
              {STAGE_SHORT_LABELS[stage]}
            </span>
          </li>
        );
      })}
    </ol>
  );
}

export default async function FamilyPage(props: Params) {
  const family = await familyFromParams(props);
  if (family === undefined) {
    notFound();
  }
  const index = families.indexOf(family);
  const previous = families[index - 1];
  const next = families[index + 1];
  const siblings = families.filter(
    (other) => other.group === family.group && other.number !== family.number,
  );

  return (
    <>
      <nav aria-label="Breadcrumb" className="text-ink-3 text-xs">
        <Link href="/families" className="hover:text-ink">
          Families
        </Link>{" "}
        / <span className="text-ink-2">#{family.number}</span>
      </nav>

      <header className="max-w-3xl space-y-4">
        <div className="flex flex-wrap items-center gap-2">
          <span className="num text-ink-3 text-sm">#{family.number}</span>
          <StagePill stage={family.deepest_stage} />
          <StatusPill status={family.status} />
        </div>
        <h1 className="font-display text-ink text-3xl leading-tight font-semibold tracking-tight md:text-4xl">
          {family.name}
        </h1>
        <p className="text-ink-2 text-[15px] leading-relaxed">
          <span className="text-ink-3">Mechanism claim: </span>
          {family.mechanism}
        </p>
      </header>

      <section aria-label="Funnel depth" className="space-y-3">
        <h2 className="font-display text-ink text-lg font-semibold">How far it got</h2>
        <StageTrack reached={family.deepest_stage} />
      </section>

      <div className="grid items-start gap-4 md:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
        <Card>
          <h2 className="font-display text-ink mb-2 text-base font-semibold">Lesson</h2>
          <p className="text-ink-2 text-[14px] leading-relaxed">{family.lesson}</p>
        </Card>
        <Card>
          <dl className="space-y-3 text-[13px]">
            {[
              ["Data plane", family.group_title],
              ["Members", `~${family.members_approx} hypotheses`],
              ["Best depth", family.best_depth],
              ["Ledger status", family.status],
            ].map(([label, value]) => (
              <div key={label}>
                <dt className="text-ink-3 text-[11px] tracking-[.04em] uppercase">{label}</dt>
                <dd className="text-ink mt-0.5">{value}</dd>
              </div>
            ))}
          </dl>
          <p className="text-ink-3 mt-4 text-[11px] leading-relaxed">
            Best depth = checks passed out of the suite of that era: 6 or 8 include the validation
            window, 5 or 7 are the train-side checks only; +R = adversarial review passed, +FT =
            one-shot final test passed.{" "}
            <Link href="/methodology" className="text-brand hover:underline">
              Methodology
            </Link>
          </p>
        </Card>
      </div>

      {siblings.length > 0 && (
        <section className="space-y-3">
          <h2 className="font-display text-ink text-lg font-semibold">
            Other {GROUP_LABELS[family.group]?.toLowerCase()} families
          </h2>
          <ul className="grid grid-cols-[minmax(0,1fr)] gap-2 md:grid-cols-2">
            {siblings.map((sibling) => (
              <li key={sibling.number}>
                <Link
                  href={`/families/${sibling.number}`}
                  className="bg-panel border-line rounded-card hover:border-line-strong flex items-center gap-3 border px-4 py-3"
                >
                  <span className="num text-ink-3 w-6 text-xs">{sibling.number}</span>
                  <span className="text-ink min-w-0 flex-1 truncate">{sibling.name}</span>
                  <StagePill stage={sibling.deepest_stage} />
                </Link>
              </li>
            ))}
          </ul>
        </section>
      )}

      <nav
        aria-label="Family navigation"
        className="border-line flex justify-between gap-4 border-t pt-6 text-[13px]"
      >
        {previous ? (
          <Link
            href={`/families/${previous.number}`}
            className="text-ink-2 hover:text-ink min-w-0 truncate"
          >
            ← #{previous.number} {previous.name}
          </Link>
        ) : (
          <span />
        )}
        {next ? (
          <Link
            href={`/families/${next.number}`}
            className="text-ink-2 hover:text-ink min-w-0 truncate text-right"
          >
            #{next.number} {next.name} →
          </Link>
        ) : (
          <span />
        )}
      </nav>
    </>
  );
}
