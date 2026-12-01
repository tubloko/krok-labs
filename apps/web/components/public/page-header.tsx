import type { ReactNode } from "react";

export function PageHeader({
  eyebrow,
  title,
  children,
}: {
  eyebrow?: string;
  title: string;
  children?: ReactNode;
}) {
  return (
    <header className="max-w-3xl space-y-3">
      {eyebrow !== undefined && (
        <p className="text-brand text-xs font-medium tracking-[.08em] uppercase">{eyebrow}</p>
      )}
      <h1 className="font-display text-ink text-3xl leading-tight font-semibold tracking-tight md:text-4xl">
        {title}
      </h1>
      {children !== undefined && (
        <div className="text-ink-2 space-y-3 text-[15px] leading-relaxed">{children}</div>
      )}
    </header>
  );
}

export function Section({
  title,
  description,
  children,
  id,
}: {
  title: string;
  description?: ReactNode;
  children: ReactNode;
  id?: string;
}) {
  return (
    <section
      id={id}
      className="scroll-mt-20 space-y-4"
      aria-labelledby={id ? `${id}-title` : undefined}
    >
      <div className="max-w-3xl space-y-1.5">
        <h2
          id={id ? `${id}-title` : undefined}
          className="font-display text-ink text-xl font-semibold"
        >
          {title}
        </h2>
        {description !== undefined && (
          <div className="text-ink-2 text-sm leading-relaxed">{description}</div>
        )}
      </div>
      {children}
    </section>
  );
}

export function Card({ children, className = "" }: { children: ReactNode; className?: string }) {
  return (
    <div className={`bg-panel border-line rounded-panel min-w-0 border p-5 ${className}`}>
      {children}
    </div>
  );
}

export function IllustrativeBadge() {
  return (
    <span className="bg-warning/15 text-warning rounded-chip px-2 py-0.5 text-[11px] font-semibold tracking-[.06em] uppercase">
      Illustrative · synthetic data
    </span>
  );
}
