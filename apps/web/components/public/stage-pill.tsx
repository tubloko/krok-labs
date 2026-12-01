import { STAGE_SHORT_LABELS, statusKind, STATUS_KIND_LABELS, type Stage } from "@/lib/public-data";
import { cn } from "@/lib/utils";

const STAGE_STYLES: Record<Stage, string> = {
  train: "bg-ink-2/13 text-ink-2",
  validation: "bg-warning/15 text-warning",
  review: "bg-brand-tint text-brand",
  "final-test": "bg-positive/15 text-positive",
};

export function StagePill({ stage }: { stage: Stage }) {
  return (
    <span
      className={cn(
        "rounded-chip inline-block px-2 py-0.5 text-[11px] font-medium whitespace-nowrap",
        STAGE_STYLES[stage],
      )}
    >
      {STAGE_SHORT_LABELS[stage]}
    </span>
  );
}

const STATUS_STYLES = {
  closed: "text-ink-3 border-line-strong",
  deprioritized: "text-ink-2 border-line-strong",
  open: "text-brand border-brand-border",
  passed: "text-positive border-positive/40",
} as const;

export function StatusPill({ status }: { status: string }) {
  const kind = statusKind(status);
  return (
    <span
      title={status}
      className={cn(
        "rounded-chip inline-block border px-2 py-0.5 text-[11px] whitespace-nowrap",
        STATUS_STYLES[kind],
      )}
    >
      {STATUS_KIND_LABELS[kind]}
    </span>
  );
}
