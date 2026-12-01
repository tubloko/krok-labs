import type { Signal } from "@/lib/schemas";

export function millisecondsUntil(timestamp: string, now: number): number {
  return new Date(timestamp).getTime() - now;
}

// The engine's `actionable` is the authority; the local clock only hides the buttons once the
// countdown has run out between two polls, so nobody clicks into a certain 409.
export function canDecide(signal: Signal, now: number): boolean {
  return signal.actionable && millisecondsUntil(signal.expires_at, now) > 0;
}

/** Signals waiting for a human decision, the one closest to expiry first. */
export function pendingDecisions(signals: Signal[], now: number): Signal[] {
  return signals
    .filter((signal) => canDecide(signal, now))
    .sort(
      (first, second) =>
        new Date(first.expires_at).getTime() - new Date(second.expires_at).getTime(),
    );
}

/** Share of the decision window still left, 0..1; null when the creation time is unknown. */
export function remainingWindowFraction(signal: Signal, now: number): number | null {
  if (signal.created_at === null) {
    return null;
  }
  const opened = new Date(signal.created_at).getTime();
  const closes = new Date(signal.expires_at).getTime();
  if (!(closes > opened)) {
    return null;
  }
  return Math.min(1, Math.max(0, (closes - now) / (closes - opened)));
}
