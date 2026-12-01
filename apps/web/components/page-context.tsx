"use client";

import { usePathname, useSearchParams } from "next/navigation";
import { dashboardView, type DashboardView } from "@/lib/dashboard-view";

type PageText = { title: string; description: string };

const DASHBOARD_TEXT: Record<DashboardView, PageText> = {
  paper: {
    title: "Dashboard",
    description:
      "Paper money across the per-strategy accounts. Open positions are marked at the last closed candle; realized and unrealized PnL are never added together here.",
  },
  live: {
    title: "Dashboard",
    description:
      "Real money on the exchange account. Cash and equity are the last scanner pass's reading of the exchange; trading PnL is equity minus the deposits you recorded.",
  },
};

const PAGE_TEXT: Record<string, PageText> = {
  "/signals": {
    title: "Signals",
    description:
      "A paper BUY opens a virtual position, nothing reaches the exchange. Refreshes every 30 seconds; times in UTC.",
  },
  "/positions": {
    title: "Positions",
    description:
      "Unrealized PnL marks at the last closed candle after the entry fee; the exit fee is not anticipated.",
  },
  "/strategies": {
    title: "Strategies",
    description:
      "Pause and resume live strategies here; approval, retirement and paper-test enabling stay in the engine CLI.",
  },
};

function usePageText(liveAvailable: boolean): PageText | undefined {
  const pathname = usePathname();
  const searchParams = useSearchParams();
  return pathname === "/dashboard"
    ? DASHBOARD_TEXT[dashboardView(searchParams.get("mode"), liveAvailable)]
    : PAGE_TEXT[pathname];
}

/** The top bar's page slot: the screen's name. */
export function PageTitle({ liveAvailable }: { liveAvailable: boolean }) {
  const text = usePageText(liveAvailable);
  return text === undefined ? null : (
    <h1 className="font-display text-ink shrink-0 text-[15px] font-semibold">{text.title}</h1>
  );
}

/** What the screen shows, muted and truncated; the full sentence is in the tooltip. Hidden below
 * md, where the top bar has room for the title alone. */
export function PageDescription({ liveAvailable }: { liveAvailable: boolean }) {
  const text = usePageText(liveAvailable);
  return text === undefined ? null : (
    <p
      className="text-ink-3 hidden min-w-0 flex-1 truncate text-[11px] md:block"
      title={text.description}
    >
      {text.description}
    </p>
  );
}
