"use client";

import Link from "next/link";
import { usePathname, useSearchParams } from "next/navigation";
import { dashboardView, type DashboardView } from "@/lib/dashboard-view";
import { cn } from "@/lib/utils";

const TABS: ReadonlyArray<{ view: DashboardView; label: string; href: string }> = [
  { view: "paper", label: "Paper", href: "/dashboard" },
  { view: "live", label: "Live (real money)", href: "/dashboard?mode=live" },
];

/** Top-bar mode switch, shown on the dashboard only; Live appears once the engine reports
 * live data, until then the dashboard is paper alone. */
export function DashboardModeTabs({ liveAvailable }: { liveAvailable: boolean }) {
  const pathname = usePathname();
  const searchParams = useSearchParams();
  if (pathname !== "/dashboard") {
    return null;
  }
  const active = dashboardView(searchParams.get("mode"), liveAvailable);
  const tabs = liveAvailable ? TABS : TABS.filter((tab) => tab.view === "paper");
  return (
    <nav
      aria-label="Dashboard mode"
      className="bg-panel border-line flex shrink-0 rounded-lg border p-0.5"
    >
      {tabs.map((tab) => (
        <Link
          key={tab.view}
          href={tab.href}
          aria-current={tab.view === active ? "page" : undefined}
          className={cn(
            "rounded-md px-2.5 py-1.5 text-xs font-medium whitespace-nowrap transition-colors md:px-3.5 md:py-1",
            tab.view === active ? "bg-panel-3 text-ink" : "text-ink-3 hover:text-ink",
          )}
        >
          {tab.label}
        </Link>
      ))}
    </nav>
  );
}
