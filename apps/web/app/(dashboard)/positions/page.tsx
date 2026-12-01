import { EngineUnavailable } from "@/components/engine-unavailable";
import { Panel } from "@/components/panel";
import { ClosedPositionsTable, OpenPositionCards } from "@/components/positions/positions-tables";
import { ScrollPane } from "@/components/scroll-pane";
import { fetchPositions, loadFromEngine } from "@/lib/engine-api";

export const dynamic = "force-dynamic";

export default async function PositionsPage() {
  const positions = await loadFromEngine(fetchPositions);
  if (!positions.ok) {
    return <EngineUnavailable problem={positions.problem} />;
  }
  const open = positions.data.filter((position) => position.status !== "closed");
  const closed = positions.data.filter((position) => position.status === "closed");
  return (
    <>
      <Panel
        aria-label="Open positions"
        title="Open"
        subtitle={`${open.length} position${open.length === 1 ? "" : "s"}`}
        className="max-h-[45%] shrink-0"
      >
        <ScrollPane className="px-3">
          <OpenPositionCards positions={open} />
        </ScrollPane>
      </Panel>
      <Panel
        aria-label="Closed positions"
        title="History"
        subtitle={`latest ${closed.length} closed · every exit, every reason`}
        className="flex-1"
      >
        <ScrollPane className="px-2">
          <ClosedPositionsTable positions={closed} />
        </ScrollPane>
      </Panel>
    </>
  );
}
