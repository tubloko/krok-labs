import { fetchHealth, loadFromEngine } from "@/lib/engine-api";
import { formatUtc } from "@/lib/format";
import { cn } from "@/lib/utils";

function StatusDot({ tone }: { tone: "ok" | "warning" | "down" }) {
  return (
    <span
      aria-hidden
      className={cn(
        "inline-block size-[7px] rounded-full",
        tone === "ok" && "bg-positive",
        tone === "warning" && "bg-warning",
        tone === "down" && "bg-negative",
      )}
    />
  );
}

export function HealthStripPlaceholder() {
  return <span className="text-ink-3 text-xs">Checking engine…</span>;
}

/** Engine status, last scanner pass and the deployed release, for the top bar. Below md only the
 * status dot shows (its label stays for screen readers); "Engine unreachable" always shows. */
export async function HealthStrip() {
  const health = await loadFromEngine(fetchHealth);
  if (!health.ok) {
    return (
      <span className="flex items-center gap-1.5 text-xs">
        <StatusDot tone="down" />
        <span className="text-negative">Engine unreachable</span>
      </span>
    );
  }
  const { database, last_scan: lastScan, release } = health.data;
  return (
    <span className="text-ink-2 flex items-center gap-4 text-xs">
      <span className="flex items-center gap-1.5">
        <StatusDot tone={database === "ok" ? "ok" : "warning"} />
        <span className="max-md:sr-only">
          {database === "ok" ? "Engine ok" : "Engine up, database error"}
        </span>
        <span className="text-ink-3 max-md:hidden">·</span>
        {lastScan === null ? (
          <span className="max-md:hidden">no scan yet</span>
        ) : (
          <span className="max-md:hidden">
            last scan <span className="num text-ink">{formatUtc(lastScan.started_at)}</span>
            {lastScan.status !== "ok" && (
              <span className="text-negative"> ({lastScan.status})</span>
            )}
            {` · ${lastScan.signals_created} signal${lastScan.signals_created === 1 ? "" : "s"}`}
          </span>
        )}
      </span>
      {release !== null && (
        <span
          className="num text-ink-3 border-line rounded-md border px-2 py-[3px] max-md:hidden"
          title={`release deployed ${formatUtc(release.deployed_at)}`}
        >
          {release.commit.slice(0, 7)}
          {release.dirty && <span className="text-warning"> +uncommitted</span>}
        </span>
      )}
    </span>
  );
}
