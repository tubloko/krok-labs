import { notFound } from "next/navigation";
import { Suspense, type ReactNode } from "react";
import { DashboardModeTabs } from "@/components/dashboard/mode-tabs";
import { HealthStrip, HealthStripPlaceholder } from "@/components/health-strip";
import { MobileLogoutButton, NavRail } from "@/components/nav-rail";
import { PageDescription, PageTitle } from "@/components/page-context";
import { isDemoMode } from "@/lib/demo-mode";
import { fetchDashboardModes, fetchSignals, loadFromEngine } from "@/lib/engine-api";

// Every dashboard screen reads live engine state; nothing here may be prerendered at build time.
export const dynamic = "force-dynamic";

async function NavRailWithSignals() {
  const signals = await loadFromEngine(fetchSignals);
  return <NavRail initialSignals={signals.ok ? signals.data : undefined} />;
}

async function TopBarContext() {
  const modes = await loadFromEngine(fetchDashboardModes);
  const liveAvailable = modes.ok && modes.data.modes.includes("live");
  return (
    <>
      <PageTitle liveAvailable={liveAvailable} />
      <DashboardModeTabs liveAvailable={liveAvailable} />
      <PageDescription liveAvailable={liveAvailable} />
    </>
  );
}

/**
 * A full-bleed terminal from md up: the window never scrolls, only panels inside a page do.
 * Below md the page scrolls as one column and the rail becomes a bottom tab bar, so main
 * reserves --kl-tabbar-offset under its content.
 */
export default function DashboardLayout({ children }: { children: ReactNode }) {
  // The trading cockpit does not exist in the public analytics build (lib/demo-mode.ts).
  if (isDemoMode()) {
    notFound();
  }
  return (
    <div className="flex min-h-dvh md:h-dvh md:overflow-hidden">
      <Suspense fallback={<NavRail />}>
        <NavRailWithSignals />
      </Suspense>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="border-line flex min-h-(--kl-topbar-height) shrink-0 flex-wrap items-center gap-x-3 gap-y-2 border-b px-3 py-2 md:h-(--kl-topbar-height) md:flex-nowrap md:gap-5 md:px-[22px] md:py-0">
          <Suspense fallback={null}>
            <TopBarContext />
          </Suspense>
          <div className="ml-auto flex shrink-0 items-center gap-1 md:pl-2">
            <Suspense fallback={<HealthStripPlaceholder />}>
              <HealthStrip />
            </Suspense>
            <MobileLogoutButton />
          </div>
        </header>
        <main className="flex min-h-0 flex-1 flex-col gap-3 px-3 pt-3 pb-[calc(var(--kl-tabbar-offset)+16px)] md:px-[22px] md:pt-3.5 md:pb-[18px]">
          {children}
        </main>
      </div>
    </div>
  );
}
