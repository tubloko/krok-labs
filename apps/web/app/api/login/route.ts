import { NextResponse, type NextRequest } from "next/server";
import { errorResponse, publicBuildNotFound, readSession } from "@/lib/api-route";
import { isDemoMode } from "@/lib/demo-mode";
import { clientAddress, LoginThrottle } from "@/lib/login-throttle";
import { loginRequestSchema } from "@/lib/schemas";
import { passwordMatches } from "@/lib/session";

// One per web process; see lib/login-throttle.ts for what it does and does not protect.
const loginThrottle = new LoginThrottle();

export async function POST(request: NextRequest) {
  if (isDemoMode()) {
    return publicBuildNotFound();
  }
  const client = clientAddress(request.headers);
  const now = Date.now();
  const verdict = loginThrottle.check(client, now);
  if (!verdict.allowed) {
    const minutes = Math.ceil(verdict.retryAfterSeconds / 60);
    const response = errorResponse(
      429,
      "too_many_attempts",
      `too many wrong passwords; try again in ${minutes} min`,
    );
    response.headers.set("Retry-After", String(verdict.retryAfterSeconds));
    return response;
  }
  const body = loginRequestSchema.safeParse(await request.json().catch(() => undefined));
  if (!body.success) {
    return errorResponse(400, "validation_error", "password is required");
  }
  if (!passwordMatches(body.data.password)) {
    loginThrottle.recordFailure(client, now);
    return errorResponse(401, "invalid_password", "wrong password");
  }
  loginThrottle.recordSuccess(client);
  const session = await readSession();
  session.authenticated = true;
  await session.save();
  return NextResponse.json({ ok: true });
}
