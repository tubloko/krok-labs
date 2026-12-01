import type { ComponentProps, ReactNode } from "react";
import { cn } from "@/lib/utils";

type PanelProps = Omit<ComponentProps<"section">, "title"> & {
  title?: ReactNode;
  subtitle?: ReactNode;
  /** Right side of the header row: tabs, a count, a link. */
  actions?: ReactNode;
};

/** The rounded surface every dashboard block sits on. A flex column, so a ScrollPane child can
 * take the remaining height. Below md, where the page scrolls, it is as tall as its content:
 * the flex sizing and height caps a page passes in only apply from md up. */
export function Panel({ title, subtitle, actions, className, children, ...props }: PanelProps) {
  return (
    <section
      className={cn(
        "bg-panel border-line rounded-panel flex min-h-0 flex-col overflow-hidden border max-md:max-h-none max-md:flex-none",
        className,
      )}
      {...props}
    >
      {(title !== undefined || actions !== undefined) && (
        <PanelHeader title={title} subtitle={subtitle} actions={actions} />
      )}
      {children}
    </section>
  );
}

export function PanelHeader({
  title,
  subtitle,
  actions,
  className,
}: {
  title?: ReactNode;
  subtitle?: ReactNode;
  actions?: ReactNode;
  className?: string;
}) {
  return (
    <div className={cn("flex shrink-0 items-center gap-2.5 px-[18px] pt-3.5 pb-2", className)}>
      {title !== undefined && (
        <h2 className="font-display text-ink text-[13px] font-semibold whitespace-nowrap">
          {title}
        </h2>
      )}
      {subtitle !== undefined && (
        <span className="text-ink-3 min-w-0 truncate text-[11px]">{subtitle}</span>
      )}
      {actions !== undefined && (
        <div className="ml-auto flex shrink-0 items-center gap-2">{actions}</div>
      )}
    </div>
  );
}
