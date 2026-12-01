import { fileURLToPath } from "node:url";
import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  poweredByHeader: false,
  // Public demo mode is a build-time switch: DEMO_MODE=1 pnpm build (see lib/demo-mode.ts).
  env: { NEXT_PUBLIC_DEMO_MODE: process.env.DEMO_MODE === "1" ? "1" : "0" },
  // Self-contained server bundle for the production image (deploy/Dockerfile.web).
  output: "standalone",
  // Pinned so a stray lockfile higher up the filesystem is not mistaken for the workspace root.
  outputFileTracingRoot: fileURLToPath(new URL(".", import.meta.url)),
};

export default nextConfig;
