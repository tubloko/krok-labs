import { Panel } from "@/components/panel";
import { ScrollPane } from "@/components/scroll-pane";
import { formatUsdt } from "@/lib/format";
import type { ResearchFunnel } from "@/lib/schemas";

export function ResearchFunnelCard({ funnel }: { funnel: ResearchFunnel }) {
  const { ai_spend: aiSpend } = funnel;
  return (
    <Panel title="Research funnel" className="flex-1">
      <ScrollPane className="space-y-4 px-[18px]">
        <dl className="space-y-1.5 text-xs">
          {Object.entries(funnel.counts).map(([status, count]) => (
            <div key={status} className="flex justify-between">
              <dt className="text-ink-2 capitalize">{status}</dt>
              <dd className={count === 0 ? "num text-ink-3" : "num text-ink"}>{count}</dd>
            </div>
          ))}
          <div className="border-line flex justify-between border-t pt-1.5">
            <dt>Total hypotheses</dt>
            <dd className="num text-ink">{funnel.total}</dd>
          </div>
        </dl>
        <div className="border-line space-y-1 border-t pt-3 text-xs">
          <div className="text-ink-3 text-[11px]">AI spend this month (UTC)</div>
          <div className="num">
            ${formatUsdt(aiSpend.month_to_date_usd)}{" "}
            <span className="text-ink-3">/ ${formatUsdt(aiSpend.monthly_cap_usd)}</span>
          </div>
          <div className="text-ink-3 text-[11px]">
            ${formatUsdt(aiSpend.remaining_usd)} left before propose/review stop
          </div>
        </div>
      </ScrollPane>
    </Panel>
  );
}
