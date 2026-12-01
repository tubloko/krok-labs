"use client";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { Toaster } from "@/components/ui/sonner";
import { TooltipProvider } from "@/components/ui/tooltip";

export function Providers({ children }: { children: ReactNode }) {
  const [queryClient] = useState(
    () =>
      new QueryClient({ defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: true } } }),
  );
  return (
    <QueryClientProvider client={queryClient}>
      <TooltipProvider delayDuration={200}>{children}</TooltipProvider>
      {/* The bottom offset lifts toasts above the mobile tab bar; on desktop it is sonner's 24px. */}
      <Toaster
        position="bottom-right"
        offset={{ bottom: "var(--kl-toast-offset-bottom)" }}
        mobileOffset={{ bottom: "var(--kl-toast-offset-bottom)" }}
      />
    </QueryClientProvider>
  );
}
