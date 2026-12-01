"use client";

import Link from "next/link";
import { useMemo, useState } from "react";
import { StagePill, StatusPill } from "@/components/public/stage-pill";
import {
  GROUP_LABELS,
  STAGES,
  STAGE_SHORT_LABELS,
  stageIndex,
  statusKind,
  STATUS_KIND_LABELS,
  type Family,
  type StatusKind,
} from "@/lib/public-data";
import { cn } from "@/lib/utils";

type SortKey = "number" | "name" | "members" | "stage";
type SortState = { key: SortKey; descending: boolean };

const SORTERS: Record<SortKey, (a: Family, b: Family) => number> = {
  number: (a, b) => a.number - b.number,
  name: (a, b) => a.name.localeCompare(b.name),
  members: (a, b) => a.members_approx - b.members_approx,
  stage: (a, b) => stageIndex(a.deepest_stage) - stageIndex(b.deepest_stage) || a.number - b.number,
};

/** Filters, then sorts; exported for tests. */
export function filterFamilies(
  list: Family[],
  filters: { query: string; group: string; stage: string; status: string },
  sort: SortState,
): Family[] {
  const query = filters.query.trim().toLowerCase();
  const filtered = list.filter(
    (family) =>
      (filters.group === "all" || family.group === filters.group) &&
      (filters.stage === "all" || family.deepest_stage === filters.stage) &&
      (filters.status === "all" || statusKind(family.status) === filters.status) &&
      (query === "" ||
        `${family.name} ${family.mechanism} ${family.lesson}`.toLowerCase().includes(query)),
  );
  const sorted = [...filtered].sort(SORTERS[sort.key]);
  return sort.descending ? sorted.reverse() : sorted;
}

function Select({
  label,
  value,
  onChange,
  options,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  options: [string, string][];
}) {
  return (
    <label className="flex min-w-0 flex-col gap-1">
      <span className="text-ink-3 text-[11px] tracking-[.04em] uppercase">{label}</span>
      <select
        value={value}
        onChange={(event) => onChange(event.target.value)}
        className="bg-panel-2 border-line-strong text-ink focus-visible:ring-ring/60 h-9 rounded-lg border px-2.5 text-[13px] outline-none focus-visible:ring-2"
      >
        {options.map(([optionValue, optionLabel]) => (
          <option key={optionValue} value={optionValue}>
            {optionLabel}
          </option>
        ))}
      </select>
    </label>
  );
}

function SortHeader({
  label,
  sortKey,
  sort,
  onSort,
  className,
}: {
  label: string;
  sortKey: SortKey;
  sort: SortState;
  onSort: (key: SortKey) => void;
  className?: string;
}) {
  const active = sort.key === sortKey;
  return (
    <th
      scope="col"
      aria-sort={active ? (sort.descending ? "descending" : "ascending") : "none"}
      className={cn("px-3 py-2.5 font-normal", className)}
    >
      <button
        type="button"
        onClick={() => onSort(sortKey)}
        className={cn("hover:text-ink inline-flex items-center gap-1", active && "text-ink")}
      >
        {label}
        <span aria-hidden className="text-[10px]">
          {active ? (sort.descending ? "▼" : "▲") : "↕"}
        </span>
      </button>
    </th>
  );
}

export function FamiliesExplorer({ families }: { families: Family[] }) {
  const [query, setQuery] = useState("");
  const [group, setGroup] = useState("all");
  const [stage, setStage] = useState("all");
  const [status, setStatus] = useState("all");
  const [sort, setSort] = useState<SortState>({ key: "number", descending: false });

  const visible = useMemo(
    () => filterFamilies(families, { query, group, stage, status }, sort),
    [families, query, group, stage, status, sort],
  );

  const onSort = (key: SortKey) =>
    setSort((current) =>
      current.key === key
        ? { key, descending: !current.descending }
        : { key, descending: key === "members" || key === "stage" },
    );

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-[minmax(0,2fr)_repeat(3,minmax(0,1fr))]">
        <label className="col-span-2 flex flex-col gap-1 md:col-span-1">
          <span className="text-ink-3 text-[11px] tracking-[.04em] uppercase">Search</span>
          <input
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="funding, breakout, weekend…"
            className="bg-panel-2 border-line-strong text-ink placeholder:text-ink-3 focus-visible:ring-ring/60 h-9 rounded-lg border px-3 text-[13px] outline-none focus-visible:ring-2"
          />
        </label>
        <Select
          label="Data plane"
          value={group}
          onChange={setGroup}
          options={[["all", "All groups"], ...Object.entries(GROUP_LABELS)]}
        />
        <Select
          label="Deepest stage"
          value={stage}
          onChange={setStage}
          options={[
            ["all", "All stages"],
            ...STAGES.map((s): [string, string] => [s, STAGE_SHORT_LABELS[s]]),
          ]}
        />
        <Select
          label="Status"
          value={status}
          onChange={setStatus}
          options={[
            ["all", "All statuses"],
            ...(Object.entries(STATUS_KIND_LABELS) as [StatusKind, string][]),
          ]}
        />
      </div>

      <p className="text-ink-3 text-xs" aria-live="polite">
        {visible.length} of {families.length} families
      </p>

      <div className="bg-panel border-line rounded-panel overflow-x-auto border">
        <table className="w-full min-w-[46rem] text-[13px]">
          <thead className="text-ink-3 border-line border-b text-left text-[11px]">
            <tr>
              <SortHeader label="#" sortKey="number" sort={sort} onSort={onSort} className="w-12" />
              <SortHeader label="Family" sortKey="name" sort={sort} onSort={onSort} />
              <SortHeader
                label="Members"
                sortKey="members"
                sort={sort}
                onSort={onSort}
                className="text-right"
              />
              <SortHeader label="Deepest stage" sortKey="stage" sort={sort} onSort={onSort} />
              <th scope="col" className="px-3 py-2.5 font-normal">
                Status
              </th>
            </tr>
          </thead>
          <tbody>
            {visible.map((family) => (
              <tr
                key={family.number}
                className="border-line-soft hover:bg-row-hover border-t first:border-t-0"
              >
                <td className="num text-ink-3 px-3 py-3 align-top">{family.number}</td>
                <td className="px-3 py-3 align-top">
                  <Link
                    href={`/families/${family.number}`}
                    className="text-ink hover:text-brand font-medium"
                  >
                    {family.name}
                  </Link>
                  <p className="text-ink-3 mt-0.5 line-clamp-2 max-w-xl text-xs">{family.lesson}</p>
                </td>
                <td className="num text-ink px-3 py-3 text-right align-top">
                  ~{family.members_approx}
                </td>
                <td className="px-3 py-3 align-top">
                  <StagePill stage={family.deepest_stage} />
                  <p className="text-ink-3 num mt-1 text-[11px]">
                    {family.best_depth.split(" (")[0]}
                  </p>
                </td>
                <td className="px-3 py-3 align-top">
                  <StatusPill status={family.status} />
                </td>
              </tr>
            ))}
            {visible.length === 0 && (
              <tr>
                <td colSpan={5} className="text-ink-3 px-3 py-10 text-center">
                  No family matches these filters.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
