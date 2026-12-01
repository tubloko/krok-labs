// In-memory brute-force brake for the single-password login (fix wave 2): after
// LOGIN_FAILURE_LIMIT wrong passwords from one client inside LOGIN_FAILURE_WINDOW_MS, that
// client is refused (429 + Retry-After) without the password even being checked, until the
// oldest counted failure ages out. A correct password clears the client's record. State lives
// in the web process, so a restart forgets it: a brake on guessing, not an audit trail.

export const LOGIN_FAILURE_LIMIT = 5;
export const LOGIN_FAILURE_WINDOW_MS = 15 * 60 * 1000;
// Bounds the memory a flood of distinct addresses can take; the least recently failing
// client is forgotten first.
export const MAXIMUM_TRACKED_CLIENTS = 10_000;
const UNKNOWN_CLIENT = "unknown";

export type ThrottleVerdict = { allowed: true } | { allowed: false; retryAfterSeconds: number };

export class LoginThrottle {
  private readonly failuresByClient = new Map<string, number[]>();

  constructor(
    private readonly failureLimit = LOGIN_FAILURE_LIMIT,
    private readonly windowMs = LOGIN_FAILURE_WINDOW_MS,
    private readonly maximumClients = MAXIMUM_TRACKED_CLIENTS,
  ) {}

  check(client: string, nowMs: number): ThrottleVerdict {
    const failures = this.recentFailures(client, nowMs);
    if (failures.length < this.failureLimit) {
      return { allowed: true };
    }
    // Allowed again once fewer than failureLimit failures remain inside the window.
    const unlockingFailure = failures[failures.length - this.failureLimit] ?? nowMs;
    const waitMs = unlockingFailure + this.windowMs - nowMs;
    return { allowed: false, retryAfterSeconds: Math.max(1, Math.ceil(waitMs / 1000)) };
  }

  recordFailure(client: string, nowMs: number): void {
    const failures = this.recentFailures(client, nowMs);
    failures.push(nowMs);
    // Re-inserted so the Map's order stays "least recently failing first".
    this.failuresByClient.delete(client);
    this.failuresByClient.set(client, failures);
    while (this.failuresByClient.size > this.maximumClients) {
      const oldest = this.failuresByClient.keys().next();
      if (oldest.done === true) {
        break;
      }
      this.failuresByClient.delete(oldest.value);
    }
  }

  recordSuccess(client: string): void {
    this.failuresByClient.delete(client);
  }

  private recentFailures(client: string, nowMs: number): number[] {
    const failures = this.failuresByClient.get(client) ?? [];
    return failures.filter((failedAtMs) => nowMs - failedAtMs < this.windowMs);
  }
}

/**
 * The client address as Caddy reports it. Caddy sets X-Forwarded-For to the connecting
 * address (it does not trust one sent by the client); the rightmost entry is taken, the one
 * the nearest proxy wrote, so a forged leading entry cannot pick another client's bucket.
 */
export function clientAddress(headers: Headers): string {
  const forwardedFor = headers.get("x-forwarded-for");
  const nearest = forwardedFor
    ?.split(",")
    .map((entry) => entry.trim())
    .filter((entry) => entry !== "")
    .at(-1);
  return nearest ?? UNKNOWN_CLIENT;
}
