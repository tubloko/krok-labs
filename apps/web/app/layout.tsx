import type { Metadata, Viewport } from "next";
import { Inter, JetBrains_Mono, Space_Grotesk } from "next/font/google";
import type { ReactNode } from "react";
import { Providers } from "@/app/providers";
import { isDemoMode } from "@/lib/demo-mode";
import { SITE_DESCRIPTION, SITE_NAME, SITE_URL } from "@/lib/site";
import { cn } from "@/lib/utils";
import "./globals.css";

// next/font downloads the files at build time and serves them from this app, so the browser
// never reaches Google; the CSS variables are read by styles/tokens.css.
const inter = Inter({ subsets: ["latin"], variable: "--font-inter", display: "swap" });
const spaceGrotesk = Space_Grotesk({
  subsets: ["latin"],
  weight: ["500", "600"],
  variable: "--font-space-grotesk",
  display: "swap",
});
const jetBrainsMono = JetBrains_Mono({
  subsets: ["latin"],
  weight: ["400", "500"],
  variable: "--font-jetbrains-mono",
  display: "swap",
});

// The operator cockpit must never be indexed; the public analytics build is a website.
export const metadata: Metadata = isDemoMode()
  ? {
      metadataBase: new URL(SITE_URL),
      title: { default: `${SITE_NAME}: crypto strategy research`, template: `%s · ${SITE_NAME}` },
      description: SITE_DESCRIPTION,
      applicationName: SITE_NAME,
      robots: { index: true, follow: true },
      openGraph: {
        type: "website",
        siteName: SITE_NAME,
        title: `${SITE_NAME}: crypto strategy research`,
        description: SITE_DESCRIPTION,
        url: "/research",
        images: [{ url: "/og.png", width: 1200, height: 630, alt: "Krok Labs research overview" }],
      },
      twitter: {
        card: "summary_large_image",
        title: `${SITE_NAME}: crypto strategy research`,
        description: SITE_DESCRIPTION,
        images: ["/og.png"],
      },
    }
  : {
      title: "Krok Labs",
      description: "Signals, paper positions and strategies",
      robots: { index: false, follow: false },
    };

// Next would emit width=device-width, initial-scale=1 on its own; viewport-fit=cover is what lets
// the mobile tab bar read env(safe-area-inset-bottom) and sit above the home indicator.
export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
  themeColor: "#101113",
};

export default function RootLayout({ children }: Readonly<{ children: ReactNode }>) {
  return (
    <html
      lang="en"
      className={cn("dark", inter.variable, spaceGrotesk.variable, jetBrainsMono.variable)}
    >
      <body className="min-h-screen font-sans text-[13px]">
        <Providers>{children}</Providers>
      </body>
    </html>
  );
}
