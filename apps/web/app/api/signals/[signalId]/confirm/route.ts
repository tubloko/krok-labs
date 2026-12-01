import { malformedIdResponse, parseEngineId, respondFromEngine } from "@/lib/api-route";
import { confirmSignal } from "@/lib/engine-api";

export async function POST(
  _request: Request,
  { params }: { params: Promise<{ signalId: string }> },
) {
  const signalId = parseEngineId((await params).signalId);
  if (signalId === null) {
    return malformedIdResponse();
  }
  return respondFromEngine(() => confirmSignal(signalId));
}
