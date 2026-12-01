import Link from "next/link";
import type { ReactNode } from "react";
import { PublicNav } from "@/components/public/public-nav";
import { SocialLinks } from "@/components/public/social-links";

/**
 * The public analytics shell: a normally scrolling page (unlike the full-bleed operator
 * cockpit) with a top bar, the content column and a disclaimer footer.
 */
export default function PublicLayout({ children }: { children: ReactNode }) {
  return (
    <div className="flex min-h-dvh flex-col text-sm">
      <header className="border-line bg-background/85 sticky top-0 z-20 border-b backdrop-blur">
        <div className="mx-auto flex h-14 max-w-6xl items-center gap-4 px-4 md:px-6">
          <Link href="/research" className="flex shrink-0 items-center gap-2.5">
            <span className="bg-brand text-brand-ink font-display flex size-7 items-center justify-center rounded-lg text-sm font-semibold">
              K
            </span>
            <span className="font-display text-ink font-semibold max-sm:hidden">Krok Labs</span>
          </Link>
          <div className="ml-auto min-w-0">
            <PublicNav />
          </div>
        </div>
      </header>
      <main className="mx-auto w-full max-w-6xl flex-1 space-y-14 px-4 py-10 md:px-6 md:py-14">
        {children}
      </main>
      <footer className="border-line border-t">
        <div className="text-ink-3 mx-auto max-w-6xl space-y-2 px-4 py-8 text-xs leading-relaxed md:px-6">
          <p>
            Krok Labs is research software published for educational purposes. Nothing here is
            financial advice or a performance claim. The family data comes from the project&apos;s
            public research ledger; the example backtests are illustrative and synthetic.
          </p>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <p>
              Open source under the MIT license.{" "}
              <Link href="/research#contact" className="hover:text-ink underline">
                Contact
              </Link>
            </p>
            <SocialLinks />
          </div>
        </div>
      </footer>
    </div>
  );
}
