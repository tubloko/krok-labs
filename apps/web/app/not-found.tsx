import Link from "next/link";
import { isDemoMode } from "@/lib/demo-mode";

export default function NotFound() {
  const home = isDemoMode() ? "/research" : "/";
  return (
    <main className="flex min-h-dvh items-center justify-center px-4">
      <div className="max-w-sm space-y-3 text-center">
        <p className="num text-brand text-sm">404</p>
        <h1 className="font-display text-ink text-2xl font-semibold">Page not found</h1>
        <p className="text-ink-2 text-sm">There is nothing at this address.</p>
        <Link href={home} className="text-brand inline-block text-sm hover:underline">
          {isDemoMode() ? "Back to the research overview" : "Back to the dashboard"}
        </Link>
      </div>
    </main>
  );
}
