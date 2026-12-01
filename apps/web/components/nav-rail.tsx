"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";
import { useLogout } from "@/components/use-logout";
import { useSignals } from "@/components/signals/use-signals";
import type { Signal } from "@/lib/schemas";
import { pendingDecisions } from "@/lib/signal-timing";
import { useNow } from "@/lib/use-now";
import { cn } from "@/lib/utils";

const PENDING_CLOCK_INTERVAL_MS = 15_000;

function RailIcon({ children }: { children: ReactNode }) {
  return (
    <svg
      width="18"
      height="18"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      aria-hidden
      className="shrink-0"
    >
      {children}
    </svg>
  );
}

const NAV_ITEMS = [
  {
    href: "/dashboard",
    label: "Dashboard",
    icon: (
      <RailIcon>
        <rect x="3" y="3" width="8" height="10" rx="1.5" />
        <rect x="13" y="3" width="8" height="5" rx="1.5" />
        <rect x="13" y="10" width="8" height="11" rx="1.5" />
        <rect x="3" y="15" width="8" height="6" rx="1.5" />
      </RailIcon>
    ),
  },
  {
    href: "/signals",
    label: "Signals",
    icon: (
      <RailIcon>
        <path d="M4 14l4-4 4 3 4-6 4 4" />
        <path d="M4 20h16" />
      </RailIcon>
    ),
  },
  {
    href: "/positions",
    label: "Positions",
    icon: (
      <RailIcon>
        <path d="M5 4v16M5 8h7v6H5M19 20V4M19 16h-5v-6h5" />
      </RailIcon>
    ),
  },
  {
    href: "/strategies",
    label: "Strategies",
    icon: (
      <RailIcon>
        <path d="M9 3h6v4H9zM4 17h6v4H4zM14 17h6v4h-6zM12 7v5M7 17v-3h10v3" />
      </RailIcon>
    ),
  },
] as const;

const LOGOUT_ICON = (
  <RailIcon>
    <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />
    <path d="M16 17l5-5-5-5" />
    <path d="M21 12H9" />
  </RailIcon>
);

function isActive(pathname: string, href: string): boolean {
  return pathname === href || pathname.startsWith(`${href}/`);
}

const ITEM_CLASS =
  "relative box-border flex h-10 w-full items-center gap-3 rounded-[9px] px-[11px] whitespace-nowrap outline-none focus-visible:ring-2 focus-visible:ring-ring/60";

function RailLabel({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <span
      className={cn(
        "-translate-x-1.5 text-[13px] font-medium opacity-0 transition-[opacity,transform] delay-[50ms] duration-150 ease-out",
        "group-has-[:focus-visible]/rail:translate-x-0 group-has-[:focus-visible]/rail:opacity-100 group-hover/rail:translate-x-0 group-hover/rail:opacity-100",
        className,
      )}
    >
      {children}
    </span>
  );
}

/**
 * The main navigation. From md up it is the 64px icon rail: hovering it (or keyboard focus inside
 * it) slides it out to 216px over the content with labels; the content never reflows because the
 * rail's footprint stays 64px. Below md the same items sit in a bottom tab bar instead.
 */
export function NavRail({ initialSignals }: { initialSignals?: Signal[] }) {
  const pathname = usePathname();
  const now = useNow(PENDING_CLOCK_INTERVAL_MS);
  const { signals } = useSignals(initialSignals);
  const pendingCount = pendingDecisions(signals, now).length;
  return (
    <>
      <DesktopRail pathname={pathname} pendingCount={pendingCount} />
      <MobileTabBar pathname={pathname} pendingCount={pendingCount} />
    </>
  );
}

type NavStateProps = { pathname: string; pendingCount: number };

function DesktopRail({ pathname, pendingCount }: NavStateProps) {
  const { logout, pending: loggingOut } = useLogout();

  return (
    <nav
      aria-label="Main"
      className="group/rail relative hidden w-(--kl-rail-width) shrink-0 md:block"
    >
      <div
        className={cn(
          "bg-rail border-line absolute inset-y-0 left-0 z-20 box-border flex w-(--kl-rail-width) flex-col gap-1 overflow-hidden border-r px-3 py-3.5",
          "transition-[width,box-shadow] duration-[180ms] ease-in-out",
          "group-has-[:focus-visible]/rail:w-(--kl-rail-width-open) group-has-[:focus-visible]/rail:shadow-[12px_0_36px_rgba(0,0,0,.45)] group-hover/rail:w-(--kl-rail-width-open) group-hover/rail:shadow-[12px_0_36px_rgba(0,0,0,.45)]",
        )}
      >
        <div className="mb-3 box-border flex h-10 items-center gap-3 px-[5px]">
          <div className="bg-brand text-brand-ink font-display flex size-[30px] shrink-0 items-center justify-center rounded-lg text-[15px] font-semibold">
            K
          </div>
          <RailLabel className="font-display text-ink text-sm font-semibold">Krok Labs</RailLabel>
        </div>
        {NAV_ITEMS.map((item) => {
          const active = isActive(pathname, item.href);
          const showsPending = item.href === "/signals" && pendingCount > 0;
          return (
            <Link
              key={item.href}
              href={item.href}
              aria-current={active ? "page" : undefined}
              className={cn(
                ITEM_CLASS,
                active ? "bg-brand-tint text-brand" : "text-ink-2 hover:bg-hover hover:text-ink",
              )}
            >
              {item.icon}
              {showsPending && (
                <span
                  aria-hidden
                  className="bg-brand absolute top-[7px] left-[25px] size-[7px] rounded-full transition-opacity duration-100 group-has-[:focus-visible]/rail:opacity-0 group-hover/rail:opacity-0"
                />
              )}
              <RailLabel>{item.label}</RailLabel>
              {showsPending && (
                <span className="num bg-brand text-brand-ink ml-auto rounded-[5px] px-[7px] py-px text-[10px] font-semibold opacity-0 transition-opacity delay-[50ms] duration-150 group-has-[:focus-visible]/rail:opacity-100 group-hover/rail:opacity-100">
                  {pendingCount}
                  <span className="sr-only"> waiting</span>
                </span>
              )}
            </Link>
          );
        })}
        <div className="flex-1" />
        <button
          type="button"
          onClick={logout}
          disabled={loggingOut}
          className={cn(ITEM_CLASS, "text-ink-2 hover:bg-hover hover:text-ink disabled:opacity-50")}
        >
          {LOGOUT_ICON}
          <RailLabel>{loggingOut ? "Logging out…" : "Log out"}</RailLabel>
        </button>
      </div>
    </nav>
  );
}

/** Below md: the rail's items as a fixed bottom tab bar, clear of the home indicator. */
function MobileTabBar({ pathname, pendingCount }: NavStateProps) {
  return (
    <nav
      aria-label="Main"
      className="bg-rail border-line fixed inset-x-0 bottom-0 z-30 border-t pb-[env(safe-area-inset-bottom)] md:hidden"
    >
      <ul className="grid h-(--kl-tabbar-height) grid-cols-4 gap-1 px-2 py-1.5">
        {NAV_ITEMS.map((item) => {
          const active = isActive(pathname, item.href);
          const showsPending = item.href === "/signals" && pendingCount > 0;
          return (
            <li key={item.href} className="min-w-0">
              <Link
                href={item.href}
                aria-current={active ? "page" : undefined}
                className={cn(
                  "focus-visible:ring-ring/60 flex h-full flex-col items-center justify-center gap-1 rounded-[9px] text-[10px] font-medium outline-none focus-visible:ring-2",
                  active ? "bg-brand-tint text-brand" : "text-ink-2 active:bg-hover",
                )}
              >
                <span className="relative">
                  {item.icon}
                  {showsPending && (
                    <span className="num bg-brand text-brand-ink absolute -top-1.5 left-3 rounded-[5px] px-[5px] text-[10px] leading-[14px] font-semibold">
                      {pendingCount}
                      <span className="sr-only"> waiting</span>
                    </span>
                  )}
                </span>
                <span className="max-w-full truncate">{item.label}</span>
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}

/** Below md the rail and its log-out button are hidden; this one sits in the top bar instead. */
export function MobileLogoutButton() {
  const { logout, pending: loggingOut } = useLogout();
  return (
    <button
      type="button"
      onClick={logout}
      disabled={loggingOut}
      aria-label={loggingOut ? "Logging out…" : "Log out"}
      title="Log out"
      className="text-ink-2 hover:bg-hover hover:text-ink focus-visible:ring-ring/60 -mr-1.5 flex size-10 items-center justify-center rounded-[9px] outline-none focus-visible:ring-2 disabled:opacity-50 md:hidden"
    >
      {LOGOUT_ICON}
    </button>
  );
}
