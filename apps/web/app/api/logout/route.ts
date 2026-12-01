import { NextResponse } from "next/server";
import { publicBuildNotFound, readSession } from "@/lib/api-route";
import { isDemoMode } from "@/lib/demo-mode";

export async function POST() {
  if (isDemoMode()) {
    return publicBuildNotFound();
  }
  const session = await readSession();
  session.destroy();
  return NextResponse.json({ ok: true });
}
