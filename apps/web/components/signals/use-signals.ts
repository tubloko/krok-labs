"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { callWebApi } from "@/lib/browser-api";
import { formatDecimal } from "@/lib/format";
import {
  positionSchema,
  signalListSchema,
  signalSchema,
  type Position,
  type Signal,
} from "@/lib/schemas";

const SIGNALS_QUERY_KEY = ["signals"] as const;
const SIGNALS_REFRESH_INTERVAL_MS = 30_000;

export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "unexpected error";
}

/**
 * The one signals query of the app: the nav badge, the dashboard queue and the signals page
 * all read this cache, so a BUY anywhere updates every view on the next refetch.
 */
export function useSignals(initialSignals?: Signal[]) {
  const query = useQuery({
    queryKey: SIGNALS_QUERY_KEY,
    queryFn: () => callWebApi("/api/signals", signalListSchema),
    initialData: initialSignals,
    refetchInterval: SIGNALS_REFRESH_INTERVAL_MS,
  });
  return { ...query, signals: query.data ?? initialSignals ?? [] };
}

export type SignalDecisions = {
  /** Resolve true when the engine accepted the decision. */
  onBuy: (signal: Signal) => Promise<boolean>;
  onSkip: (signal: Signal) => Promise<boolean>;
  busySignalId: string | null;
};

export function useSignalDecisions(): SignalDecisions {
  const queryClient = useQueryClient();
  const router = useRouter();

  const replaceSignal = (updated: Signal) =>
    queryClient.setQueryData<Signal[]>(SIGNALS_QUERY_KEY, (signals) =>
      signals?.map((signal) => (signal.id === updated.id ? updated : signal)),
    );

  const buy = useMutation({
    mutationFn: (signal: Signal) =>
      callWebApi(`/api/signals/${signal.id}/confirm`, positionSchema, { method: "POST" }),
    onSuccess: (position: Position) => {
      toast.success(
        `${position.mode === "live" ? "Live" : "Paper"} position opened: ${position.symbol}`,
        {
          description: `${formatDecimal(position.quantity)} @ ${formatDecimal(position.average_entry_price)}, stop ${formatDecimal(position.stop_price)}`,
          action: { label: "Positions", onClick: () => router.push("/positions") },
        },
      );
    },
  });

  const skip = useMutation({
    mutationFn: (signal: Signal) =>
      callWebApi(`/api/signals/${signal.id}/skip`, signalSchema, { method: "POST" }),
    onSuccess: (skipped: Signal) => {
      replaceSignal(skipped);
      toast(`Signal skipped: ${skipped.symbol}`);
    },
  });

  async function runDecision(decision: () => Promise<unknown>, failureTitle: string) {
    try {
      await decision();
      return true;
    } catch (error) {
      toast.error(failureTitle, { description: errorMessage(error) });
      return false;
    } finally {
      await queryClient.invalidateQueries({ queryKey: SIGNALS_QUERY_KEY });
      router.refresh();
    }
  }

  const busySignalId = buy.isPending
    ? (buy.variables?.id ?? null)
    : skip.isPending
      ? (skip.variables?.id ?? null)
      : null;

  return {
    onBuy: (signal) => runDecision(() => buy.mutateAsync(signal), "BUY failed"),
    onSkip: (signal) => runDecision(() => skip.mutateAsync(signal), "SKIP failed"),
    busySignalId,
  };
}
