import { TriangleAlertIcon } from "lucide-react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";

export function EngineUnavailable({ problem }: { problem: string }) {
  return (
    <Alert variant="destructive">
      <TriangleAlertIcon />
      <AlertTitle>The engine API is not answering</AlertTitle>
      <AlertDescription>
        <p>
          Nothing on this screen can be trusted until it is back. Start it with{" "}
          <code className="font-mono">uv run --project apps/engine engine api serve</code>.
        </p>
        <p className="font-mono text-xs opacity-80">{problem}</p>
      </AlertDescription>
    </Alert>
  );
}
