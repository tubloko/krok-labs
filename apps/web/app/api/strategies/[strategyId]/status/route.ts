import {
  errorResponse,
  malformedIdResponse,
  parseEngineId,
  respondFromEngine,
} from "@/lib/api-route";
import { changeStrategyStatus } from "@/lib/engine-api";
import { strategyStatusChangeSchema } from "@/lib/schemas";

export async function POST(
  request: Request,
  { params }: { params: Promise<{ strategyId: string }> },
) {
  const strategyId = parseEngineId((await params).strategyId);
  if (strategyId === null) {
    return malformedIdResponse();
  }
  const change = strategyStatusChangeSchema.safeParse(await request.json().catch(() => undefined));
  if (!change.success) {
    return errorResponse(400, "validation_error", "only pausing and resuming are allowed here");
  }
  return respondFromEngine(() => changeStrategyStatus(strategyId, change.data));
}
