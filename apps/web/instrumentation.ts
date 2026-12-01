import { isDemoMode } from "@/lib/demo-mode";

/**
 * Runs once when the Next.js server starts (not during `next build`). Outside demo mode the
 * server refuses to start (exit code 1) with a missing, short or placeholder password or
 * session secret, instead of failing on the first request.
 */
export async function register() {
  if (process.env.NEXT_RUNTIME !== "nodejs" || isDemoMode()) {
    return;
  }
  const { serverEnv, ServerEnvError } = await import("@/lib/server-env");
  try {
    serverEnv();
  } catch (error) {
    if (error instanceof ServerEnvError) {
      console.error(error.message);
      process.exit(1);
    }
    throw error;
  }
}
