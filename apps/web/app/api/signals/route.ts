import { respondFromEngine } from "@/lib/api-route";
import { fetchSignals } from "@/lib/engine-api";

export async function GET() {
  return respondFromEngine(fetchSignals);
}
