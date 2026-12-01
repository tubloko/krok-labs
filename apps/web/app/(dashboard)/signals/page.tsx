import { EngineUnavailable } from "@/components/engine-unavailable";
import { SignalsBoard } from "@/components/signals/signals-board";
import { fetchSignals, loadFromEngine } from "@/lib/engine-api";

export const dynamic = "force-dynamic";

export default async function SignalsPage() {
  const signals = await loadFromEngine(fetchSignals);
  return signals.ok ? (
    <SignalsBoard initialSignals={signals.data} />
  ) : (
    <EngineUnavailable problem={signals.problem} />
  );
}
