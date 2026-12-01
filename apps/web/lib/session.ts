import "server-only";
import { createHash, timingSafeEqual } from "node:crypto";
import type { SessionOptions } from "iron-session";
import { serverEnv } from "@/lib/server-env";

export type SessionData = { authenticated: true };

const SESSION_COOKIE_NAME = "krok_session";
const SESSION_TTL_SECONDS = 60 * 60 * 24 * 14;

export function sessionOptions(): SessionOptions {
  return {
    password: serverEnv().SESSION_SECRET,
    cookieName: SESSION_COOKIE_NAME,
    ttl: SESSION_TTL_SECONDS,
    cookieOptions: {
      httpOnly: true,
      sameSite: "lax",
      secure: process.env.NODE_ENV === "production",
      path: "/",
    },
  };
}

export function isAuthenticated(session: Partial<SessionData>): boolean {
  return session.authenticated === true;
}

// Hashing first gives equal-length buffers, which timingSafeEqual requires, without leaking
// the password length through an early return.
export function passwordMatches(candidate: string): boolean {
  const expected = createHash("sha256").update(serverEnv().KROK_WEB_PASSWORD).digest();
  const actual = createHash("sha256").update(candidate).digest();
  return timingSafeEqual(expected, actual);
}
