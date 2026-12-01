import type { Metadata } from "next";
import { FamiliesExplorer } from "@/components/public/families-explorer";
import { PageHeader } from "@/components/public/page-header";
import { families, ledger } from "@/lib/public-data";

export const metadata: Metadata = {
  title: "Hypothesis families",
  description:
    "All 40 mechanism families tested by Krok Labs: what each claimed, how many hypotheses it held, the deepest validation gate it reached and why it died.",
  alternates: { canonical: "/families" },
};

export default function FamiliesPage() {
  return (
    <>
      <PageHeader eyebrow="Families explorer" title="40 mechanism families, and how far each got">
        <p>
          Every tested hypothesis belongs to the family whose mechanism claim is closest to it. A
          family&apos;s depth is the furthest its best member got through the funnel. Member counts
          are approximate. Data: the public research ledger, snapshot {ledger.snapshot_date}.
        </p>
      </PageHeader>
      <FamiliesExplorer families={families} />
    </>
  );
}
