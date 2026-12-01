import { TableSkeleton } from "@/components/table-skeleton";
import { Skeleton } from "@/components/ui/skeleton";

export default function DashboardLoading() {
  return (
    <>
      <Skeleton className="rounded-card h-24 w-full shrink-0" />
      <div className="bg-panel border-line rounded-panel min-h-0 flex-1 overflow-hidden border p-4">
        <TableSkeleton />
      </div>
    </>
  );
}
