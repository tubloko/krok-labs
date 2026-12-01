import "server-only";
import type { z } from "zod";
import {
  dashboardModesSchema,
  dashboardStrategiesSchema,
  dashboardSummarySchema,
  equityCurveSchema,
  errorEnvelopeSchema,
  healthSchema,
  positionListSchema,
  positionSchema,
  researchFunnelSchema,
  signalListSchema,
  signalSchema,
  strategyListSchema,
  strategySchema,
  type DashboardMode,
  type StrategyStatusChange,
} from "@/lib/schemas";
import { isDemoMode } from "@/lib/demo-mode";
import { serverEnv } from "@/lib/server-env";

const ENGINE_REQUEST_TIMEOUT_MS = 10_000;
// Confirm fetches the live Binance price inside the request, so it gets more headroom.
const ENGINE_CONFIRM_TIMEOUT_MS = 20_000;

/** The engine answered with its error envelope (404 unknown id, 409 invalid state, ...). */
export class EngineApiError extends Error {
  constructor(
    readonly status: number,
    readonly type: string,
    message: string,
  ) {
    super(message);
    this.name = "EngineApiError";
  }
}

/** The engine could not be reached, timed out, or answered with something off-contract. */
export class EngineUnavailableError extends Error {
  constructor(message: string, options?: { cause: unknown }) {
    super(message, options);
    this.name = "EngineUnavailableError";
  }
}

type EngineRequest = {
  method?: "GET" | "POST";
  body?: unknown;
  timeoutMs?: number;
};

async function engineRequest<Schema extends z.ZodType>(
  path: string,
  schema: Schema,
  { method = "GET", body, timeoutMs = ENGINE_REQUEST_TIMEOUT_MS }: EngineRequest = {},
): Promise<z.infer<Schema>> {
  // The public analytics build (lib/demo-mode.ts) has no engine and no trading surface.
  if (isDemoMode()) {
    throw new EngineApiError(404, "not_found", "not available in the public analytics build");
  }
  const url = new URL(`/v1${path}`, serverEnv().ENGINE_API_BASE_URL);
  let response: Response;
  try {
    response = await fetch(url, {
      method,
      cache: "no-store",
      headers: body === undefined ? undefined : { "content-type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(timeoutMs),
    });
  } catch (error) {
    throw new EngineUnavailableError(`engine API unreachable at ${url.origin}`, { cause: error });
  }

  const payload: unknown = await response.json().catch(() => undefined);
  if (!response.ok) {
    const envelope = errorEnvelopeSchema.safeParse(payload);
    if (envelope.success) {
      throw new EngineApiError(
        response.status,
        envelope.data.error.type,
        envelope.data.error.message,
      );
    }
    throw new EngineUnavailableError(
      `engine API answered ${response.status} without an error body`,
    );
  }

  const parsed = schema.safeParse(payload);
  if (!parsed.success) {
    throw new EngineUnavailableError(
      `engine API response for ${method} ${path} broke the contract: ${parsed.error.message}`,
      { cause: parsed.error },
    );
  }
  return parsed.data;
}

export function fetchHealth() {
  return engineRequest("/health", healthSchema);
}

export function fetchSignals() {
  return engineRequest("/signals", signalListSchema);
}

export function confirmSignal(signalId: string) {
  return engineRequest(`/signals/${encodeURIComponent(signalId)}/confirm`, positionSchema, {
    method: "POST",
    timeoutMs: ENGINE_CONFIRM_TIMEOUT_MS,
  });
}

export function skipSignal(signalId: string) {
  return engineRequest(`/signals/${encodeURIComponent(signalId)}/skip`, signalSchema, {
    method: "POST",
  });
}

export function fetchPositions() {
  return engineRequest("/positions", positionListSchema);
}

export function fetchStrategies() {
  return engineRequest("/strategies", strategyListSchema);
}

export function changeStrategyStatus(strategyId: string, change: StrategyStatusChange) {
  return engineRequest(`/strategies/${encodeURIComponent(strategyId)}/status`, strategySchema, {
    method: "POST",
    body: change,
  });
}

export function fetchResearchFunnel() {
  return engineRequest("/research/funnel", researchFunnelSchema);
}

export function fetchDashboardModes() {
  return engineRequest("/dashboard/modes", dashboardModesSchema);
}

export function fetchDashboardSummary(mode: DashboardMode) {
  return engineRequest(`/dashboard/summary?mode=${mode}`, dashboardSummarySchema);
}

export function fetchEquityCurve(mode: DashboardMode) {
  return engineRequest(`/dashboard/equity-curve?mode=${mode}`, equityCurveSchema);
}

export function fetchDashboardStrategies(mode: DashboardMode) {
  return engineRequest(`/dashboard/strategies?mode=${mode}`, dashboardStrategiesSchema);
}

export type EngineLoad<Data> = { ok: true; data: Data } | { ok: false; problem: string };

/** For server components: an engine outage becomes a banner, never a crashed page. */
export async function loadFromEngine<Data>(load: () => Promise<Data>): Promise<EngineLoad<Data>> {
  try {
    return { ok: true, data: await load() };
  } catch (error) {
    if (error instanceof EngineUnavailableError || error instanceof EngineApiError) {
      console.warn(`engine call failed: ${error.message}`);
      return { ok: false, problem: error.message };
    }
    throw error;
  }
}
