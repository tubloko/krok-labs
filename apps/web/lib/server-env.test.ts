import { describe, expect, it, vi } from "vitest";
import { parseServerEnv, ServerEnvError } from "@/lib/server-env";

vi.mock("server-only", () => ({}));

const GOOD_SECRET = "x".repeat(40);

describe("parseServerEnv", () => {
  it("refuses the change-me placeholder password with a clear error", () => {
    expect(() =>
      parseServerEnv({ KROK_WEB_PASSWORD: "change-me", SESSION_SECRET: GOOD_SECRET }),
    ).toThrow(ServerEnvError);
    expect(() =>
      parseServerEnv({ KROK_WEB_PASSWORD: "change-me-please-12345", SESSION_SECRET: GOOD_SECRET }),
    ).toThrow(/placeholder/);
  });

  it("refuses a short password and a placeholder session secret", () => {
    expect(() =>
      parseServerEnv({ KROK_WEB_PASSWORD: "short", SESSION_SECRET: GOOD_SECRET }),
    ).toThrow(/at least 16/);
    expect(() =>
      parseServerEnv({
        KROK_WEB_PASSWORD: "a-real-long-passphrase",
        SESSION_SECRET: `change-me${GOOD_SECRET}`,
      }),
    ).toThrow(/SESSION_SECRET/);
  });

  it("accepts a real configuration", () => {
    expect(
      parseServerEnv({ KROK_WEB_PASSWORD: "a-real-long-passphrase", SESSION_SECRET: GOOD_SECRET }),
    ).toMatchObject({ ENGINE_API_BASE_URL: "http://127.0.0.1:8777" });
  });
});
