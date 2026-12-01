import { getIronSession, nextProxyCookies } from "iron-session";
import { NextResponse, type NextRequest } from "next/server";
import { isDemoMode } from "@/lib/demo-mode";
import { publicRouteAccess, routeAccess } from "@/lib/route-access";
import { isAuthenticated, sessionOptions, type SessionData } from "@/lib/session";

// Any path outside the allow-list is rewritten here; no page exists at it, so Next renders
// app/not-found.tsx with a 404 status.
const PUBLIC_NOT_FOUND_PATH = "/__not-found";

function publicBuildMiddleware(request: NextRequest) {
  switch (publicRouteAccess(request.nextUrl.pathname)) {
    case "allow":
      return NextResponse.next();
    case "redirect-to-overview":
      return NextResponse.redirect(new URL("/research", request.url));
    case "not-found":
      if (request.nextUrl.pathname.startsWith("/api")) {
        return NextResponse.json(
          { error: { type: "not_found", message: "not available in the public analytics build" } },
          { status: 404 },
        );
      }
      return NextResponse.rewrite(new URL(PUBLIC_NOT_FOUND_PATH, request.url));
  }
}

export async function middleware(request: NextRequest) {
  if (isDemoMode()) {
    return publicBuildMiddleware(request);
  }
  const response = NextResponse.next();
  const session = await getIronSession<SessionData>(
    nextProxyCookies(request, response),
    sessionOptions(),
  );
  const { pathname } = request.nextUrl;

  switch (routeAccess(pathname, isAuthenticated(session))) {
    case "allow":
      return response;
    case "redirect-to-home":
      return NextResponse.redirect(new URL("/signals", request.url));
    case "redirect-to-login":
      return NextResponse.redirect(new URL("/login", request.url));
    case "unauthorized":
      return NextResponse.json(
        { error: { type: "unauthorized", message: "sign in first" } },
        { status: 401 },
      );
  }
}

export const config = {
  runtime: "nodejs",
  matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"],
};
