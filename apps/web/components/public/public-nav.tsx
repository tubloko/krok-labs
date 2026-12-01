"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { cn } from "@/lib/utils";

export const PUBLIC_NAV = [
  { href: "/research", label: "Overview" },
  { href: "/families", label: "Families" },
  { href: "/methodology", label: "Methodology" },
  { href: "/examples", label: "Examples" },
  { href: "/research#contact", label: "Contact" },
] as const;

export function PublicNav() {
  const pathname = usePathname();
  return (
    <nav aria-label="Main" className="flex items-center gap-1 overflow-x-auto">
      {PUBLIC_NAV.map((item) => {
        const active =
          !item.href.includes("#") &&
          (pathname === item.href || pathname.startsWith(`${item.href}/`));
        return (
          <Link
            key={item.href}
            href={item.href}
            aria-current={active ? "page" : undefined}
            className={cn(
              "focus-visible:ring-ring/60 rounded-lg px-3 py-1.5 text-[13px] whitespace-nowrap outline-none focus-visible:ring-2",
              active ? "bg-brand-tint text-brand" : "text-ink-2 hover:bg-hover hover:text-ink",
            )}
          >
            {item.label}
          </Link>
        );
      })}
    </nav>
  );
}
