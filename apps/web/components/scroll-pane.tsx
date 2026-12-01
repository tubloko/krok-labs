import type { ComponentProps } from "react";
import { cn } from "@/lib/utils";

type ScrollPaneProps = ComponentProps<"div"> & {
  /** Classes for the bottom fade; override its colour when the pane sits on another surface. */
  veilClassName?: string;
};

/**
 * The only place the app scrolls from md up: the page itself never does. Table headers stick to
 * the top (the shadcn table's own overflow container is neutralised so the sticky header resolves
 * against this pane), and a gradient veil over the bottom edge says there is more below.
 *
 * Below md the page scrolls instead, so the pane is as tall as its content and only scrolls
 * sideways (a wide table); with no inner vertical scroll there is no veil either.
 */
export function ScrollPane({ className, veilClassName, children, ...props }: ScrollPaneProps) {
  return (
    <>
      <div
        data-slot="scroll-pane"
        className={cn(
          "relative min-h-0 flex-1 overflow-auto max-md:flex-none",
          "[&_[data-slot=table-container]]:overflow-visible",
          "[&_th]:bg-panel [&_th]:sticky [&_th]:top-0 [&_th]:z-[2]",
          className,
        )}
        {...props}
      >
        {children}
        <div aria-hidden className="h-2.5" />
      </div>
      <div
        aria-hidden
        className={cn(
          "to-panel pointer-events-none relative z-[3] -mt-[26px] h-[26px] shrink-0 bg-linear-to-b from-transparent max-md:hidden",
          veilClassName,
        )}
      />
    </>
  );
}
