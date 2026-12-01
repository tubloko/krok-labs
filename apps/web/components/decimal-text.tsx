import { formatDecimal, formatUsdt, PNL_TONE_CLASS, pnlTone } from "@/lib/format";
import { cn } from "@/lib/utils";

export function Price({ value }: { value: string | null }) {
  if (value === null) {
    return <span className="text-muted-foreground">—</span>;
  }
  return <span className="font-mono tabular-nums">{formatDecimal(value)}</span>;
}

export function Usdt({ value }: { value: string | null }) {
  if (value === null) {
    return <span className="text-muted-foreground">—</span>;
  }
  return <span className="font-mono tabular-nums">{formatUsdt(value)}</span>;
}

export function Pnl({ value }: { value: string | null }) {
  if (value === null) {
    return <span className="text-muted-foreground">—</span>;
  }
  return (
    <span className={cn("font-mono tabular-nums", PNL_TONE_CLASS[pnlTone(value)])}>
      {formatUsdt(value, { signed: true })}
    </span>
  );
}
