import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

export function StatLabel({ children }: { children: ReactNode }) {
  return <div className="text-ink-2 text-[11px] tracking-[.04em] uppercase">{children}</div>;
}

export function StatValue({ children }: { children: ReactNode }) {
  return (
    <div className="num mt-1.5 truncate text-lg leading-tight font-medium md:text-2xl">
      {children}
    </div>
  );
}

export function StatFootnote({ children }: { children: ReactNode }) {
  return <div className="text-ink-3 mt-1 text-[11px]">{children}</div>;
}

export function StatCardFrame({
  label,
  className,
  children,
}: {
  label: string;
  className?: string;
  children: ReactNode;
}) {
  return (
    <section
      aria-label={label}
      className={cn(
        "bg-panel border-line rounded-card min-w-0 border px-3 py-3 md:px-4 md:py-3.5",
        className,
      )}
    >
      {children}
    </section>
  );
}

export function StatCard({
  label,
  value,
  footnote,
  className,
}: {
  label: string;
  value: ReactNode;
  footnote?: ReactNode;
  className?: string;
}) {
  return (
    <StatCardFrame label={label} className={className}>
      <StatLabel>{label}</StatLabel>
      <StatValue>{value}</StatValue>
      {footnote !== undefined && <StatFootnote>{footnote}</StatFootnote>}
    </StatCardFrame>
  );
}
