import { describe, expect, it } from "vitest";
import { clientAddress, LoginThrottle } from "@/lib/login-throttle";

const MINUTE_MS = 60 * 1000;
const START_MS = Date.UTC(2026, 10, 10, 12, 0);

function failTimes(throttle: LoginThrottle, client: string, times: number[]) {
  for (const time of times) {
    throttle.recordFailure(client, time);
  }
}

describe("login throttle", () => {
  it("blocks the fifth failure inside 15 minutes until the oldest one ages out", () => {
    const throttle = new LoginThrottle();
    failTimes(
      throttle,
      "203.0.113.7",
      [0, 1, 2, 3].map((minute) => START_MS + minute * MINUTE_MS),
    );
    expect(throttle.check("203.0.113.7", START_MS + 4 * MINUTE_MS)).toEqual({ allowed: true });

    throttle.recordFailure("203.0.113.7", START_MS + 4 * MINUTE_MS);

    // The failure at minute 0 expires at minute 15: 11 minutes from minute 4.
    expect(throttle.check("203.0.113.7", START_MS + 4 * MINUTE_MS)).toEqual({
      allowed: false,
      retryAfterSeconds: 11 * 60,
    });
    expect(throttle.check("203.0.113.7", START_MS + 15 * MINUTE_MS - 1)).toMatchObject({
      allowed: false,
    });
    expect(throttle.check("203.0.113.7", START_MS + 15 * MINUTE_MS)).toEqual({ allowed: true });
  });

  it("counts each client on its own and forgets a client after a correct password", () => {
    const throttle = new LoginThrottle();
    const minuteTimes = [0, 1, 2, 3, 4].map((minute) => START_MS + minute * MINUTE_MS);
    failTimes(throttle, "198.51.100.1", minuteTimes);

    expect(throttle.check("198.51.100.2", START_MS + 5 * MINUTE_MS)).toEqual({ allowed: true });

    failTimes(throttle, "198.51.100.2", minuteTimes.slice(0, 4));
    throttle.recordSuccess("198.51.100.2");
    throttle.recordFailure("198.51.100.2", START_MS + 5 * MINUTE_MS);
    expect(throttle.check("198.51.100.2", START_MS + 5 * MINUTE_MS)).toEqual({ allowed: true });
  });

  it("keeps memory bounded by forgetting the least recently failing client", () => {
    const throttle = new LoginThrottle(1, 15 * MINUTE_MS, 2);
    throttle.recordFailure("first", START_MS);
    throttle.recordFailure("second", START_MS + 1);
    throttle.recordFailure("third", START_MS + 2);

    expect(throttle.check("first", START_MS + 3)).toEqual({ allowed: true });
    expect(throttle.check("third", START_MS + 3)).toMatchObject({ allowed: false });
  });
});

describe("client address", () => {
  it("takes the entry the nearest proxy wrote, never a forged leading one", () => {
    expect(clientAddress(new Headers({ "x-forwarded-for": "203.0.113.7" }))).toBe("203.0.113.7");
    expect(clientAddress(new Headers({ "x-forwarded-for": "10.0.0.1, 203.0.113.7 " }))).toBe(
      "203.0.113.7",
    );
    expect(clientAddress(new Headers())).toBe("unknown");
  });
});
