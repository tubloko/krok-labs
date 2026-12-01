"use client";

import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { callWebApi } from "@/lib/browser-api";
import { strategySchema, type Strategy } from "@/lib/schemas";

const TOGGLES = {
  live: { to: "paused", label: "Pause", pendingLabel: "Pausing…" },
  paused: { to: "live", label: "Resume", pendingLabel: "Resuming…" },
} as const;

export function StrategyStatusControl({ strategy }: { strategy: Strategy }) {
  const router = useRouter();

  if (strategy.status !== "live" && strategy.status !== "paused") {
    return (
      <Tooltip>
        <TooltipTrigger asChild>
          <span className="text-muted-foreground cursor-help text-xs underline decoration-dotted">
            CLI only
          </span>
        </TooltipTrigger>
        <TooltipContent className="max-w-64">
          Approval, retirement and the paper-test shortcut are deliberate CLI actions:
          <code className="font-mono"> engine strategy set-status</code>.
        </TooltipContent>
      </Tooltip>
    );
  }

  const toggle = TOGGLES[strategy.status];

  async function changeStatus(): Promise<boolean> {
    try {
      const updated = await callWebApi(`/api/strategies/${strategy.id}/status`, strategySchema, {
        method: "POST",
        body: { to: toggle.to },
      });
      toast.success(`${updated.name} is now ${updated.status}`);
      router.refresh();
      return true;
    } catch (error) {
      toast.error(`${toggle.label} failed`, {
        description: error instanceof Error ? error.message : "unexpected error",
      });
      return false;
    }
  }

  return (
    <ConfirmDialog
      trigger={
        <Button size="sm" variant="outline">
          {toggle.label}
        </Button>
      }
      title={`${toggle.label} ${strategy.name}?`}
      confirmLabel={toggle.label}
      pendingLabel={toggle.pendingLabel}
      onConfirm={changeStatus}
      description={
        toggle.to === "paused" ? (
          <p>
            The scanner stops creating signals for this strategy. Open paper positions keep being
            managed (stop, take profit, time exit).
          </p>
        ) : (
          <p>
            The scanner starts creating signals for this strategy again from the next closed candle.
          </p>
        )
      }
    />
  );
}
