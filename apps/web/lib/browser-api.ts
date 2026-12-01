import type { z } from "zod";
import { errorEnvelopeSchema } from "@/lib/schemas";

/** Calls our own /api routes from the browser; never the engine. */
export async function callWebApi<Schema extends z.ZodType>(
  path: string,
  schema: Schema,
  init: { method?: "GET" | "POST"; body?: unknown } = {},
): Promise<z.infer<Schema>> {
  const response = await fetch(path, {
    method: init.method ?? "GET",
    headers: init.body === undefined ? undefined : { "content-type": "application/json" },
    body: init.body === undefined ? undefined : JSON.stringify(init.body),
    cache: "no-store",
  });
  const payload: unknown = await response.json().catch(() => undefined);
  if (!response.ok) {
    const envelope = errorEnvelopeSchema.safeParse(payload);
    if (envelope.success && envelope.data.error.type === "unauthorized") {
      window.location.assign("/login");
    }
    throw new Error(
      envelope.success ? envelope.data.error.message : `request failed (${response.status})`,
    );
  }
  return schema.parse(payload);
}
