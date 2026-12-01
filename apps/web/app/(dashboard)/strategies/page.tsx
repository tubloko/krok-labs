import { EngineUnavailable } from "@/components/engine-unavailable";
import { Panel } from "@/components/panel";
import { ScrollPane } from "@/components/scroll-pane";
import { ResearchFunnelCard } from "@/components/strategies/research-funnel-card";
import { StrategiesTable } from "@/components/strategies/strategies-table";
import { fetchResearchFunnel, fetchStrategies, loadFromEngine } from "@/lib/engine-api";

export const dynamic = "force-dynamic";

export default async function StrategiesPage() {
  const [strategies, funnel] = await Promise.all([
    loadFromEngine(fetchStrategies),
    loadFromEngine(fetchResearchFunnel),
  ]);
  return (
    <div className="grid min-h-0 flex-1 grid-cols-[1fr_18rem] gap-3 max-md:flex max-md:flex-col">
      <Panel
        aria-label="Strategies"
        title="Strategies"
        subtitle={strategies.ok ? `${strategies.data.length} total` : undefined}
      >
        <ScrollPane className="px-2">
          {strategies.ok ? (
            <StrategiesTable strategies={strategies.data} />
          ) : (
            <EngineUnavailable problem={strategies.problem} />
          )}
        </ScrollPane>
      </Panel>
      <aside className="flex min-h-0 flex-col">
        {funnel.ok ? (
          <ResearchFunnelCard funnel={funnel.data} />
        ) : (
          <EngineUnavailable problem={funnel.problem} />
        )}
      </aside>
    </div>
  );
}
