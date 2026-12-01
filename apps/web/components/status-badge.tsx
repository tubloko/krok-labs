import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";

const WAITING = "bg-brand-tint text-brand";
const GOOD = "bg-positive/13 text-positive";
const BAD = "bg-negative/13 text-negative";
const NEUTRAL = "bg-ink-2/13 text-ink-2";
const FADED = "bg-transparent text-ink-3";

const STATUS_STYLES: Record<string, string> = {
  pending: WAITING,
  confirmed: GOOD,
  skipped: FADED,
  expired: FADED,
  skipped_insufficient_cash: FADED,
  rejected_by_risk: BAD,
  opening: WAITING,
  open: GOOD,
  closing: WAITING,
  closed: FADED,
  live: GOOD,
  paused: WAITING,
  candidate: NEUTRAL,
  approved: WAITING,
  retired: FADED,
  shadow: NEUTRAL,
  rejected: BAD,
  stop: BAD,
  take_profit: GOOD,
  time: NEUTRAL,
  strategy_rule: NEUTRAL,
  manual: NEUTRAL,
};

export function StatusBadge({ status }: { status: string }) {
  return (
    <Badge
      variant="outline"
      className={cn(
        "rounded-chip border-transparent px-2 py-0.5 text-[11px] font-normal",
        STATUS_STYLES[status] ?? NEUTRAL,
      )}
    >
      {status.replaceAll("_", " ")}
    </Badge>
  );
}
