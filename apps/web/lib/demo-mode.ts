/**
 * The public analytics build: DEMO_MODE=1 at build time (next.config.ts inlines it as
 * NEXT_PUBLIC_DEMO_MODE so server code, the middleware and client components agree).
 *
 * In this build the app is a read-only research showcase: the research overview, the family
 * explorer, the methodology and illustrative backtest views, all rendered from committed
 * public data (public-data/). There is no login, no engine connection and no trading
 * surface: the middleware answers 404 for every trading page and API route, and those
 * routes refuse on their own as well (defence in depth). No secret is needed to run it.
 */
export function isDemoMode(): boolean {
  return process.env.NEXT_PUBLIC_DEMO_MODE === "1";
}
