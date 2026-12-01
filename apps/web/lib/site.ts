/** Public site identity, used for metadata, the sitemap and Open Graph tags. */
export const SITE_NAME = "Krok Labs";
// Placeholder until the public demo is deployed; override with PUBLIC_SITE_URL at build time.
export const SITE_URL = process.env.PUBLIC_SITE_URL || "https://krok-labs-demo.vercel.app";
export const SITE_DESCRIPTION =
  "An honest research log of ~680 crypto strategy hypotheses in 40 mechanism families, run through a pre-registered validation funnel: null baseline, walk-forward, parameter robustness and a one-shot final test.";
