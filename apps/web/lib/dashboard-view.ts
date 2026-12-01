export type DashboardView = "paper" | "live";

/** Live only when asked for and the engine has live data; otherwise the dashboard is paper. */
export function dashboardView(requestedMode: string | null, liveAvailable: boolean): DashboardView {
  return liveAvailable && requestedMode === "live" ? "live" : "paper";
}
