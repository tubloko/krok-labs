export type RouteAccess = "allow" | "redirect-to-login" | "unauthorized" | "redirect-to-home";
export type PublicRouteAccess = "allow" | "redirect-to-overview" | "not-found";

const PUBLIC_PATHS = new Set(["/login", "/api/login"]);

function isApiPath(pathname: string): boolean {
  return pathname === "/api" || pathname.startsWith("/api/");
}

export function routeAccess(pathname: string, authenticated: boolean): RouteAccess {
  if (PUBLIC_PATHS.has(pathname)) {
    return authenticated && pathname === "/login" ? "redirect-to-home" : "allow";
  }
  if (authenticated) {
    return "allow";
  }
  return isApiPath(pathname) ? "unauthorized" : "redirect-to-login";
}

// The analytics pages and the files search engines and link previews ask for. Everything
// else (the trading cockpit, login, every /api route) does not exist in the public build.
const PUBLIC_BUILD_EXACT = new Set([
  "/research",
  "/families",
  "/methodology",
  "/examples",
  "/robots.txt",
  "/sitemap.xml",
  "/og.png",
]);
const PUBLIC_BUILD_PREFIXES = ["/families/", "/examples/"];
const SLUG = /^[a-z0-9-]+$/;

/** Allow-list routing for the public analytics build (lib/demo-mode.ts). */
export function publicRouteAccess(pathname: string): PublicRouteAccess {
  if (pathname === "/") {
    return "redirect-to-overview";
  }
  if (PUBLIC_BUILD_EXACT.has(pathname)) {
    return "allow";
  }
  for (const prefix of PUBLIC_BUILD_PREFIXES) {
    if (pathname.startsWith(prefix) && SLUG.test(pathname.slice(prefix.length))) {
      return "allow";
    }
  }
  return "not-found";
}
