import { Pnl, Usdt } from "@/components/decimal-text";
import { EngineUnavailable } from "@/components/engine-unavailable";
import { Panel } from "@/components/panel";
import { ScrollPane } from "@/components/scroll-pane";
import type { EngineLoad } from "@/lib/engine-api";
import type { DashboardStrategy, DashboardSummary } from "@/lib/schemas";

const SHADOW_EXPLANATION =
  "Strategies watched in shadow, traded on paper by the scanner alone. Experimental observation data, not money: nothing here enters the numbers above.";

/** The shadow track, always on screen and always labelled as not money. */
export function ShadowObservers({
  summary,
  strategies,
  className,
}: {
  summary: EngineLoad<DashboardSummary>;
  strategies: EngineLoad<{ strategies: DashboardStrategy[] }>;
  className?: string;
}) {
  return (
    <Panel
      aria-label="Shadow observers"
      title="Shadow observers"
      subtitle={
        <span title={SHADOW_EXPLANATION}>
          auto-simulated · not money
          {summary.ok && (
            <>
              {" "}
              · equity <Usdt value={summary.data.equity} /> · realized{" "}
              <Pnl value={summary.data.realized_pnl} /> · unrealized{" "}
              <Pnl value={summary.data.unrealized_pnl} />
            </>
          )}
        </span>
      }
      className={className}
    >
      {!summary.ok && (
        <div className="shrink-0 px-[18px] pb-2">
          <EngineUnavailable problem={summary.problem} />
        </div>
      )}
      <ScrollPane className="pr-2.5 pl-[18px]">
        {!strategies.ok ? (
          <EngineUnavailable problem={strategies.problem} />
        ) : strategies.data.strategies.length === 0 ? (
          <p className="text-ink-3 py-4 text-xs">No strategies in shadow.</p>
        ) : (
          <ul className="text-ink-2 grid grid-cols-1 gap-x-6 text-xs md:grid-cols-2">
            {strategies.data.strategies.map((strategy) => (
              <li
                key={strategy.strategy_id}
                className="border-line-soft flex justify-between gap-3 border-t py-[7px] pr-2"
              >
                <span className="min-w-0 truncate" title={strategy.strategy_name}>
                  {strategy.strategy_name}
                </span>
                <span
                  className="shrink-0"
                  title={`${strategy.closed_trade_count} closed trade${strategy.closed_trade_count === 1 ? "" : "s"}, realized PnL`}
                >
                  <Pnl value={strategy.realized_pnl} />
                </span>
              </li>
            ))}
          </ul>
        )}
      </ScrollPane>
    </Panel>
  );
}
