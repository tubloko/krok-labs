import type { ReactNode } from "react";
import { Pnl, Usdt } from "@/components/decimal-text";
import { EquityChart } from "@/components/dashboard/equity-chart";
import { MoneyCards } from "@/components/dashboard/money-cards";
import { ShadowObservers } from "@/components/dashboard/shadow-observers";
import { StrategyEfficiencyTable } from "@/components/dashboard/strategy-efficiency-table";
import { EngineUnavailable } from "@/components/engine-unavailable";
import { Panel } from "@/components/panel";
import { ScrollPane } from "@/components/scroll-pane";
import { SignalQueue } from "@/components/signals/signal-queue";
import {
  fetchDashboardModes,
  fetchDashboardStrategies,
  fetchDashboardSummary,
  fetchEquityCurve,
  fetchSignals,
  loadFromEngine,
  type EngineLoad,
} from "@/lib/engine-api";
import { dashboardView } from "@/lib/dashboard-view";
import { formatUtc } from "@/lib/format";
import type {
  DashboardMode,
  DashboardStrategy,
  DashboardSummary,
  EquityCurve,
  Signal,
} from "@/lib/schemas";

export const dynamic = "force-dynamic";

/** The money cards' slot; its mobile order is explained on DashboardGrid. */
const SUMMARY_SLOT_CLASS = "shrink-0 max-md:order-2";

type DashboardPageProps = {
  searchParams: Promise<{ mode?: string | string[] }>;
};

export default async function DashboardPage({ searchParams }: DashboardPageProps) {
  const [{ mode: requestedMode }, modes] = await Promise.all([
    searchParams,
    loadFromEngine(fetchDashboardModes),
  ]);
  const liveAvailable = modes.ok && modes.data.modes.includes("live");
  const view = dashboardView(
    typeof requestedMode === "string" ? requestedMode : null,
    liveAvailable,
  );
  return view === "live" ? <LiveDashboard /> : <PaperDashboard />;
}

function liveFreeCashNote(summary: DashboardSummary) {
  return summary.as_of === null
    ? "no exchange snapshot yet"
    : `exchange reading ${formatUtc(summary.as_of)}`;
}

const NO_DEPOSIT_NOTE =
  "No deposit recorded yet (engine live deposit --amount …), so trading PnL is unknown.";

async function LiveDashboard() {
  const [summary, curve, strategies, signals] = await Promise.all([
    loadFromEngine(() => fetchDashboardSummary("live")),
    loadFromEngine(() => fetchEquityCurve("live")),
    loadFromEngine(() => fetchDashboardStrategies("live")),
    loadFromEngine(fetchSignals),
  ]);
  return (
    <>
      <div
        title={summary.ok && summary.data.deposits_total === null ? NO_DEPOSIT_NOTE : undefined}
        className={SUMMARY_SLOT_CLASS}
      >
        {summary.ok ? (
          <MoneyCards summary={summary.data} freeCashNote={liveFreeCashNote(summary.data)} />
        ) : (
          <EngineUnavailable problem={summary.problem} />
        )}
      </div>
      <DashboardGrid
        mode="live"
        summary={summary}
        strategies={strategies}
        curve={curve}
        signals={signals}
      />
    </>
  );
}

async function PaperDashboard() {
  const [summary, curve, strategies, signals, shadowSummary, shadowStrategies] = await Promise.all([
    loadFromEngine(() => fetchDashboardSummary("paper")),
    loadFromEngine(() => fetchEquityCurve("paper")),
    loadFromEngine(() => fetchDashboardStrategies("paper")),
    loadFromEngine(fetchSignals),
    loadFromEngine(() => fetchDashboardSummary("shadow")),
    loadFromEngine(() => fetchDashboardStrategies("shadow")),
  ]);
  return (
    <>
      <div className={SUMMARY_SLOT_CLASS}>
        {summary.ok ? (
          <MoneyCards summary={summary.data} />
        ) : (
          <EngineUnavailable problem={summary.problem} />
        )}
      </div>
      <DashboardGrid
        mode="paper"
        summary={summary}
        strategies={strategies}
        curve={curve}
        signals={signals}
        shadow={
          <ShadowObservers
            summary={shadowSummary}
            strategies={shadowStrategies}
            className="flex-1 max-md:order-5"
          />
        }
      />
    </>
  );
}

/**
 * Below md the page is one scrolling column and the grid's wrappers dissolve (display: contents),
 * so every panel becomes a sibling of the summary and takes its place by order: the queue first
 * (a Telegram signal link lands here to press BUY), then the money cards, the equity curve, the
 * strategies and the shadow observers.
 */
function DashboardGrid({
  mode,
  summary,
  strategies,
  curve,
  signals,
  shadow,
}: {
  mode: DashboardMode;
  summary: EngineLoad<DashboardSummary>;
  strategies: EngineLoad<{ strategies: DashboardStrategy[] }>;
  curve: EngineLoad<EquityCurve>;
  signals: EngineLoad<Signal[]>;
  shadow?: ReactNode;
}) {
  const accountCount = strategies.ok ? strategies.data.strategies.length : null;
  return (
    <div className="grid min-h-0 flex-1 grid-cols-[minmax(0,1.9fr)_minmax(0,1fr)] gap-3 max-md:contents">
      <div className="flex min-h-0 flex-col gap-3 max-md:contents">
        <Panel
          aria-label="Strategies"
          title="Strategies"
          subtitle={
            accountCount === null
              ? mode
              : `${mode} · ${accountCount} account${accountCount === 1 ? "" : "s"}`
          }
          className="flex-[1.5] max-md:order-4"
        >
          <ScrollPane className="px-2">
            {strategies.ok ? (
              <StrategyEfficiencyTable strategies={strategies.data.strategies} />
            ) : (
              <EngineUnavailable problem={strategies.problem} />
            )}
          </ScrollPane>
        </Panel>
        {shadow}
      </div>
      <div className="flex min-h-0 flex-col gap-3 max-md:contents">
        {signals.ok ? (
          <SignalQueue initialSignals={signals.data} className="flex-[1.4] max-md:order-1" />
        ) : (
          <Panel title="Waiting for you" className="border-brand-border flex-[1.4] max-md:order-1">
            <div className="px-3.5 pb-3">
              <EngineUnavailable problem={signals.problem} />
            </div>
          </Panel>
        )}
        <Panel
          aria-label="Equity curve"
          title="Equity"
          subtitle={
            summary.ok ? (
              <>
                deposits <Usdt value={summary.data.deposits_total} /> · trading{" "}
                <Pnl value={summary.data.trading_pnl} />
              </>
            ) : undefined
          }
          className="flex-1 max-md:order-3"
        >
          <div className="flex min-h-0 flex-1 flex-col px-3.5 pb-3">
            {curve.ok ? (
              <EquityChart curve={curve.data} />
            ) : (
              <EngineUnavailable problem={curve.problem} />
            )}
          </div>
        </Panel>
      </div>
    </div>
  );
}
