import "server-only";
import { z } from "zod";

const PLACEHOLDER_PREFIX = "change-me";
const MIN_PASSWORD_LENGTH = 16;

function isNotPlaceholder(value: string): boolean {
  return !value.toLowerCase().startsWith(PLACEHOLDER_PREFIX);
}

const serverEnvSchema = z.object({
  KROK_WEB_PASSWORD: z
    .string(`KROK_WEB_PASSWORD must be set`)
    .min(
      MIN_PASSWORD_LENGTH,
      `KROK_WEB_PASSWORD must be at least ${MIN_PASSWORD_LENGTH} characters`,
    )
    .refine(isNotPlaceholder, {
      message: `KROK_WEB_PASSWORD is still the "${PLACEHOLDER_PREFIX}" placeholder; set a real password`,
    }),
  SESSION_SECRET: z
    .string("SESSION_SECRET must be set")
    .min(32, "SESSION_SECRET must be at least 32 characters")
    .refine(isNotPlaceholder, {
      message: `SESSION_SECRET is still the "${PLACEHOLDER_PREFIX}" placeholder; generate one (openssl rand -base64 32)`,
    }),
  ENGINE_API_BASE_URL: z.url().default("http://127.0.0.1:8777"),
});

export type ServerEnv = z.infer<typeof serverEnvSchema>;

/** The web app refuses to run (outside demo mode) with a missing, short or placeholder secret. */
export class ServerEnvError extends Error {
  constructor(problems: string[]) {
    super(
      `Refusing to start the web app: ${problems.join("; ")}. See apps/web/.env.local.example.`,
    );
    this.name = "ServerEnvError";
  }
}

export function parseServerEnv(env: Record<string, string | undefined>): ServerEnv {
  const parsed = serverEnvSchema.safeParse({
    KROK_WEB_PASSWORD: env.KROK_WEB_PASSWORD,
    SESSION_SECRET: env.SESSION_SECRET,
    ENGINE_API_BASE_URL: env.ENGINE_API_BASE_URL || undefined,
  });
  if (!parsed.success) {
    throw new ServerEnvError(parsed.error.issues.map((issue) => issue.message));
  }
  return parsed.data;
}

let cachedServerEnv: ServerEnv | undefined;

// Read lazily, not at import: `next build` imports server modules without the runtime env.
// instrumentation.ts calls it once at server start so a bad config fails fast.
export function serverEnv(): ServerEnv {
  cachedServerEnv ??= parseServerEnv(process.env);
  return cachedServerEnv;
}
