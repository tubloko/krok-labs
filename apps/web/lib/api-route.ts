import "server-only";
import { getIronSession } from "iron-session";
import { cookies } from "next/headers";
import { NextResponse } from "next/server";
import { z } from "zod";
import { isDemoMode } from "@/lib/demo-mode";
import { EngineApiError, EngineUnavailableError } from "@/lib/engine-api";
import { isAuthenticated, sessionOptions, type SessionData } from "@/lib/session";

export function errorResponse(status: number, type: string, message: string) {
  return NextResponse.json({ error: { type, message } }, { status });
}

export async function readSession() {
  return getIronSession<SessionData>(await cookies(), sessionOptions());
}

const engineIdSchema = z.uuid();

/** Path ids are validated before they are spliced into an engine URL. */
export function parseEngineId(rawId: string): string | null {
  const parsed = engineIdSchema.safeParse(rawId);
  return parsed.success ? parsed.data : null;
}

/** Every trading/API route answers 404 in the public analytics build (lib/demo-mode.ts). */
export function publicBuildNotFound() {
  return errorResponse(404, "not_found", "not available in the public analytics build");
}

export function malformedIdResponse() {
  return errorResponse(400, "validation_error", "malformed id");
}

/**
 * Runs one engine call for the browser: re-checks the session (the middleware is the first
 * gate; this one survives a matcher mistake) and maps engine failures onto the same error
 * envelope the engine uses.
 */
export async function respondFromEngine(call: () => Promise<unknown>): Promise<NextResponse> {
  if (isDemoMode()) {
    return publicBuildNotFound();
  }
  if (!isAuthenticated(await readSession())) {
    return errorResponse(401, "unauthorized", "sign in first");
  }
  try {
    return NextResponse.json(await call());
  } catch (error) {
    if (error instanceof EngineApiError) {
      return errorResponse(error.status, error.type, error.message);
    }
    if (error instanceof EngineUnavailableError) {
      console.warn(`engine call failed: ${error.message}`);
      return errorResponse(502, "engine_unavailable", error.message);
    }
    throw error;
  }
}
