import { z } from "zod";
import familiesFile from "@/public-data/families.json";
import examplesFile from "@/public-data/illustrative-examples.json";

/**
 * Data behind the public analytics pages. Both files are committed and public:
 * - families.json is generated from docs/research-families.md
 *   (scripts/families-from-ledger.mjs) and holds only what that ledger publishes;
 * - illustrative-examples.json is SYNTHETIC (scripts/illustrative-examples.mjs): made-up
 *   backtests that show how a report reads, not results of any real strategy.
 */

export const STAGES = ["train", "validation", "review", "final-test"] as const;
export type Stage = (typeof STAGES)[number];

export const STAGE_LABELS: Record<Stage, string> = {
  train: "Died at the train-side gates",
  validation: "Passed train-side, died on the validation window",
  review: "Passed validation, failed adversarial review",
  "final-test": "Passed the one-shot final test",
};

export const STAGE_SHORT_LABELS: Record<Stage, string> = {
  train: "Train-side gates",
  validation: "Validation window",
  review: "Adversarial review",
  "final-test": "Final test",
};

export const GROUP_LABELS: Record<string, string> = {
  "price-shape": "Price shape",
  funding: "Funding",
  "open-interest": "Open interest",
  calendar: "Calendar",
  microstructure: "Microstructure / levels",
  regime: "Regime",
  positioning: "Positioning direction",
};

export const familySchema = z.object({
  number: z.number().int().positive(),
  name: z.string().min(1),
  mechanism: z.string().min(1),
  group: z.enum(Object.keys(GROUP_LABELS) as [string, ...string[]]),
  group_title: z.string(),
  members_approx: z.number().int().nonnegative(),
  best_depth: z.string(),
  deepest_stage: z.enum(STAGES),
  status: z.string(),
  lesson: z.string(),
});
export type Family = z.infer<typeof familySchema>;

export const familiesFileSchema = z.object({
  source: z.string(),
  snapshot_date: z.iso.date(),
  hypothesis_rows: z.number().int().positive(),
  families: z.array(familySchema).min(1),
});

export type StatusKind = "closed" | "deprioritized" | "open" | "passed";

export function statusKind(status: string): StatusKind {
  if (status.startsWith("CLEAN-EXAM-PASSED")) return "passed";
  if (status.startsWith("OPEN")) return "open";
  if (status.startsWith("DEPRIORITIZED")) return "deprioritized";
  return "closed";
}

export const STATUS_KIND_LABELS: Record<StatusKind, string> = {
  closed: "Closed",
  deprioritized: "Deprioritized",
  open: "Open",
  passed: "Passed final test",
};

export const ledger = familiesFileSchema.parse(familiesFile);
export const families: Family[] = ledger.families;

export function familyByNumber(number: number): Family | undefined {
  return families.find((family) => family.number === number);
}

export function stageIndex(stage: Stage): number {
  return STAGES.indexOf(stage);
}

/** Families whose best member got at least as far as each stage (a family-level funnel). */
export function familyFunnel(list: Family[] = families) {
  const reached = (minimum: number) =>
    list.filter((family) => stageIndex(family.deepest_stage) >= minimum).length;
  return {
    tested: list.length,
    passedTrainSide: reached(1),
    passedValidation: reached(2),
    // Only reviewed candidates were allowed to sit the final test.
    passedReview: reached(3),
    passedFinalTest: list.filter((family) => family.deepest_stage === "final-test").length,
    approved: list.filter((family) => family.status === "CLEAN-EXAM-PASSED").length,
  };
}

export function countBy<Key extends string>(list: Family[], key: (family: Family) => Key) {
  const counts = new Map<Key, number>();
  for (const family of list) {
    counts.set(key(family), (counts.get(key(family)) ?? 0) + 1);
  }
  return counts;
}

// Illustrative (synthetic) backtest examples.

const decimalNumber = z.number().finite();

export const exampleSchema = z.object({
  slug: z.string().regex(/^[a-z0-9-]+$/),
  title: z.string(),
  summary: z.string(),
  outcome: z.string(),
  timeframe: z.string(),
  symbols: z.array(z.string()),
  gates: z.array(
    z.object({
      gate: z.string(),
      result: z.enum(["pass", "fail", "not-run"]),
      detail: z.string(),
    }),
  ),
  metrics: z.array(
    z.object({
      period: z.enum(["train", "validation", "final-test"]),
      profit_factor: decimalNumber.nullable(),
      trades: z.number().int().nullable(),
      max_drawdown: decimalNumber.nullable(),
      win_rate: decimalNumber.nullable(),
    }),
  ),
  equity: z.array(
    z.object({
      month: z.string().regex(/^\d{4}-\d{2}$/),
      period: z.enum(["train", "validation", "final-test"]),
      equity: decimalNumber,
    }),
  ),
  walk_forward: z.array(z.object({ window: z.string(), return_pct: decimalNumber })),
  null_baseline: z.object({
    strategy_profit_factor: decimalNumber,
    percentile: decimalNumber,
    histogram: z.array(z.object({ bin: z.string(), from: decimalNumber, count: z.number().int() })),
  }),
});
export type IllustrativeExample = z.infer<typeof exampleSchema>;

export const illustrativeExamples: IllustrativeExample[] = z
  .array(exampleSchema)
  .parse(examplesFile.examples);

export function exampleBySlug(slug: string): IllustrativeExample | undefined {
  return illustrativeExamples.find((example) => example.slug === slug);
}
