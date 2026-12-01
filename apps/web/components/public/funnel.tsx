import { STAGES, STAGE_LABELS, type Family, type Stage } from "@/lib/public-data";
import { cn } from "@/lib/utils";

const BAR_STYLES: Record<Stage, string> = {
  train: "bg-ink-3/60",
  validation: "bg-warning/70",
  review: "bg-brand/80",
  "final-test": "bg-positive/80",
};

/** Families by the deepest stage their best member reached, as proportional bars. */
export function StageDistribution({ families }: { families: Family[] }) {
  const rows = STAGES.map((stage) => {
    const members = families.filter((family) => family.deepest_stage === stage);
    return {
      stage,
      count: members.length,
      hypotheses: members.reduce((sum, family) => sum + family.members_approx, 0),
    };
  });
  const max = Math.max(...rows.map((row) => row.count));
  return (
    <ul className="space-y-3">
      {rows.map((row) => (
        <li
          key={row.stage}
          className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-1.5"
        >
          <span className="text-ink-2 text-[13px]">{STAGE_LABELS[row.stage]}</span>
          <span className="num text-ink text-right text-[13px]">
            {row.count} {row.count === 1 ? "family" : "families"}
            <span className="text-ink-3"> · ~{row.hypotheses} hyp.</span>
          </span>
          <div className="bg-panel-2 col-span-2 h-2.5 overflow-hidden rounded-full">
            <div
              className={cn("h-full rounded-full", BAR_STYLES[row.stage])}
              style={{ width: `${Math.max((row.count / max) * 100, 2)}%` }}
            />
          </div>
        </li>
      ))}
    </ul>
  );
}

export type PipelineStep = {
  title: string;
  detail: string;
  count?: string;
  countLabel?: string;
  tone?: "neutral" | "brand" | "positive";
};

/** The research pipeline as a row of connected steps (a column below md). */
export function Pipeline({ steps }: { steps: PipelineStep[] }) {
  return (
    <ol className="grid gap-3 md:grid-cols-3 lg:grid-cols-6">
      {steps.map((step, index) => (
        <li
          key={step.title}
          className={cn(
            "bg-panel border-line rounded-card relative flex flex-col gap-2 border p-4",
            step.tone === "brand" && "border-brand-border",
            step.tone === "positive" && "border-positive/40",
          )}
        >
          <span className="text-ink-3 num text-[11px]">{String(index + 1).padStart(2, "0")}</span>
          <span className="font-display text-ink text-[15px] font-semibold">{step.title}</span>
          <span className="text-ink-2 text-xs leading-relaxed">{step.detail}</span>
          {step.count !== undefined && (
            <span className="mt-auto pt-2">
              <span
                className={cn(
                  "num text-2xl font-medium",
                  step.tone === "positive" ? "text-positive" : "text-ink",
                )}
              >
                {step.count}
              </span>
              <span className="text-ink-3 block text-[11px]">{step.countLabel}</span>
            </span>
          )}
        </li>
      ))}
    </ol>
  );
}
