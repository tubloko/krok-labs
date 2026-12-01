import type { MetadataRoute } from "next";
import { isDemoMode } from "@/lib/demo-mode";
import { families, illustrativeExamples, ledger } from "@/lib/public-data";
import { SITE_URL } from "@/lib/site";

export default function sitemap(): MetadataRoute.Sitemap {
  if (!isDemoMode()) {
    return [];
  }
  const lastModified = new Date(`${ledger.snapshot_date}T00:00:00Z`);
  const page = (path: string, priority: number) => ({
    url: new URL(path, SITE_URL).toString(),
    lastModified,
    priority,
  });
  return [
    page("/research", 1),
    page("/families", 0.9),
    page("/methodology", 0.8),
    page("/examples", 0.6),
    ...families.map((family) => page(`/families/${family.number}`, 0.5)),
    ...illustrativeExamples.map((example) => page(`/examples/${example.slug}`, 0.4)),
  ];
}
