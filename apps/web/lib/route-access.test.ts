import { describe, expect, it } from "vitest";
import { routeAccess } from "@/lib/route-access";

describe("routeAccess", () => {
  it("sends anonymous page visits to the login page", () => {
    expect(routeAccess("/signals", false)).toBe("redirect-to-login");
    expect(routeAccess("/", false)).toBe("redirect-to-login");
  });

  it("answers anonymous API calls with 401 instead of a redirect", () => {
    expect(routeAccess("/api/signals/abc/confirm", false)).toBe("unauthorized");
    expect(routeAccess("/api/strategies/abc/status", false)).toBe("unauthorized");
  });

  it("keeps the login page and login route reachable without a session", () => {
    expect(routeAccess("/login", false)).toBe("allow");
    expect(routeAccess("/api/login", false)).toBe("allow");
  });

  it("does not treat look-alike paths as public", () => {
    expect(routeAccess("/login-bypass", false)).toBe("redirect-to-login");
    expect(routeAccess("/api/login/../signals", false)).toBe("unauthorized");
  });

  it("lets a signed-in user through and away from the login page", () => {
    expect(routeAccess("/positions", true)).toBe("allow");
    expect(routeAccess("/login", true)).toBe("redirect-to-home");
  });
});
