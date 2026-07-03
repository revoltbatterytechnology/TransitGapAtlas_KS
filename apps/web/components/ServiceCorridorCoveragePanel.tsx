"use client";

import { useMemo, useState } from "react";
import useSWR from "swr";
import {
  API_BASE_URL,
  fetchCriticalInfrastructureCoverage,
  fetchCriticalInfrastructureSummary,
  fetchDestinationsSummary,
  fetchInsightRunScores,
  insightRunsApiUrl,
  type InsightRunScores,
  type InsightRunSummary,
  type UnreachableDestination,
} from "@/lib/api";
import { CollapsibleSection } from "@/components/CollapsibleSection";
import { useStateScope } from "@/lib/useStateScope";

const PLANNING_LABELS: Record<string, string> = {
  university: "Universities",
  university_building: "University buildings",
  government: "Government",
  city: "Cities",
  health_social: "Health & Social"
};

const CRITICAL_LABELS: Record<string, string> = {
  hospital: "Hospitals",
  police: "Police",
  fire_station: "Fire station",
  ambulance_station: "Ambulance",
};

const CRITICAL_DISTANCE_TYPES = new Set(Object.keys(CRITICAL_LABELS));

function formatReachableCount(reachable: number, total: number) {
  return (
    <>
      <span className="text-sm">{reachable}</span>
      <span className="text-[11px] text-fg-muted">
        {" "}
        / {total}
      </span>{" "}
      <span className="text-[11px] text-fg-muted">reachable</span>
    </>
  );
}

function buildPlanningCategoryStats(
  planning: NonNullable<
    InsightRunScores["service_corridor_coverage"]
  >["planning"],
): {
  byCategory: Record<string, number>;
  totalByCategory: Record<string, number>;
} {
  const reachable = planning.reachable_destinations ?? [];
  const unreachable = planning.unreachable_destinations ?? [];
  const hasPinLists = reachable.length + unreachable.length > 0;

  const byCategory: Record<string, number> = {};
  const totalByCategory: Record<string, number> = {};

  for (const cat of Object.keys(PLANNING_LABELS)) {
    if (hasPinLists) {
      const reach = reachable.filter((d) => d.type === cat).length;
      const miss = unreachable.filter((d) => d.type === cat).length;
      byCategory[cat] = reach;
      totalByCategory[cat] = reach + miss;
    } else {
      const reach = planning.by_category?.[cat] ?? 0;
      const miss = unreachable.filter((d) => d.type === cat).length;
      byCategory[cat] = reach;
      totalByCategory[cat] = reach + miss;
    }
  }

  return { byCategory, totalByCategory };
}

function formatCriticalType(type: string): string {
  return CRITICAL_LABELS[type] ?? type.replace(/_/g, " ");
}

const fetcher = (url: string) => fetch(url).then((r) => r.json());

function PlanningBreakdownGrid({
  byCategory,
  totalByCategory,
  unreachable,
}: {
  byCategory: Record<string, number> | undefined;
  totalByCategory: Record<string, number>;
  unreachable: Array<{ id: string; type: string; name: string | null }>;
}) {
  const categories = Object.keys(PLANNING_LABELS);

  return (
    <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
      {categories.map((cat) => {
        const total = totalByCategory[cat] ?? 0;
        const reachable = Math.min(byCategory?.[cat] ?? 0, total);
        if (total === 0) {
          return (
            <div
              key={cat}
              className="rounded-md border border-dashed border-surface-border bg-surface-base/40 px-3 py-2 dark:bg-surface-base/20"
            >
              <p className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
                {PLANNING_LABELS[cat]}
              </p>
              <p className="mt-1 text-[11px] text-fg-muted">None in scope</p>
            </div>
          );
        }
        return (
          <div
            key={cat}
            className="rounded-md border border-surface-border bg-surface-base/60 px-3 py-2 dark:bg-surface-base/30"
          >
            <p className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
              {PLANNING_LABELS[cat]}
            </p>
            <p className="mt-1 font-mono text-sm tabular-nums text-fg">
              {formatReachableCount(reachable, total)}
            </p>
          </div>
        );
      })}
    </div>
  );
}

function CriticalBreakdownGrid({
  byType,
  unreachable,
  totalByType,
}: {
  byType: Record<string, number>;
  unreachable: Array<{ id: string; type: string; name: string | null }>;
  totalByType?: Record<string, number>;
}) {
  const unreachableByType = useMemo(() => {
    const grouped: Record<string, Array<{ id: string; name: string | null }>> =
      {};
    for (const item of unreachable) {
      if (!grouped[item.type]) grouped[item.type] = [];
      grouped[item.type].push({ id: item.id, name: item.name });
    }
    return grouped;
  }, [unreachable]);

  const categories = Object.keys(CRITICAL_LABELS);

  return (
    <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
      {categories.map((cat) => {
        const reachableRaw = byType[cat] ?? 0;
        const missedItems = unreachableByType[cat] || [];
        const total = totalByType?.[cat] ?? reachableRaw + missedItems.length;
        const reachable = Math.min(reachableRaw, total);

        if (total === 0) {
          return (
            <div
              key={cat}
              className="rounded-md border border-dashed border-surface-border bg-surface-base/40 px-3 py-2 dark:bg-surface-base/20"
            >
              <p className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
                {CRITICAL_LABELS[cat]}
              </p>
              <p className="mt-1 text-[11px] text-fg-muted">None in scope</p>
            </div>
          );
        }

        return (
          <div
            key={cat}
            className="rounded-md border border-surface-border bg-surface-base/60 px-3 py-2 dark:bg-surface-base/30"
          >
            <p className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
              {CRITICAL_LABELS[cat]}
            </p>
            <p className="mt-1 font-mono text-sm tabular-nums text-fg">
              {formatReachableCount(reachable, total)}
            </p>
          </div>
        );
      })}
    </div>
  );
}

function CriticalSubPanel({
  byType,
  totalByType,
  unreachable,
}: {
  byType: Record<string, number>;
  totalByType?: Record<string, number>;
  unreachable: UnreachableDestination[];
}) {
  return (
    <section className="space-y-3 border-t border-surface-border pt-4">
      <header>
        <h3 className="text-xs font-semibold uppercase tracking-wider text-fg-muted">
          Critical infrastructure
        </h3>
      </header>
      <CriticalBreakdownGrid
        byType={byType}
        unreachable={unreachable}
        totalByType={totalByType}
      />
    </section>
  );
}

function haversineKm(
  a: { lat: number; lon: number },
  b: { lat: number; lon: number },
): number {
  const R = 6371;
  const toRad = (d: number) => (d * Math.PI) / 180;
  const dLat = toRad(b.lat - a.lat);
  const dLon = toRad(b.lon - a.lon);
  const lat1 = toRad(a.lat);
  const lat2 = toRad(b.lat);
  const h =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(lat1) * Math.cos(lat2) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(h));
}

function CriticalDistanceTable({
  unreachable,
}: {
  unreachable: UnreachableDestination[];
}) {
  const [sortKey, setSortKey] = useState<"name" | "type" | "distance">("distance");
  const [sortDir, setSortDir] = useState<"asc" | "desc">("desc");

  const baseRows = useMemo(() => {
    const items = unreachable.filter(
      (d) =>
        CRITICAL_DISTANCE_TYPES.has(d.type) &&
        Number.isFinite(d.lat) &&
        Number.isFinite(d.lon),
    );
    if (items.length === 0) return [];
    const centroid = {
      lat: items.reduce((s, d) => s + d.lat, 0) / items.length,
      lon: items.reduce((s, d) => s + d.lon, 0) / items.length,
    };
    return items.map((d) => ({ ...d, distanceKm: haversineKm(centroid, d) }));
  }, [unreachable]);

  type Row = (typeof baseRows)[number];

  const rows = useMemo(() => {
    const factor = sortDir === "asc" ? 1 : -1;
    return [...baseRows].sort((a, b) => {
      if (sortKey === "distance") return (a.distanceKm - b.distanceKm) * factor;
      const av =
        sortKey === "name" ? a.name || "" : formatCriticalType(a.type);
      const bv =
        sortKey === "name" ? b.name || "" : formatCriticalType(b.type);
      return av.localeCompare(bv) * factor;
    });
  }, [baseRows, sortKey, sortDir]);

  if (baseRows.length === 0) return null;

  const handleSort = (key: "name" | "type" | "distance") => {
    if (key === sortKey) {
      setSortDir((dir) => (dir === "asc" ? "desc" : "asc"));
    } else {
      setSortKey(key);
      setSortDir(key === "distance" ? "desc" : "asc");
    }
  };

  const sortIndicator = (key: "name" | "type" | "distance") =>
    key === sortKey ? (sortDir === "asc" ? " ↑" : " ↓") : "";

  const headerClass = (extra = "") =>
    `cursor-pointer select-none px-3 py-2 hover:text-fg ${extra}`;

  const renderRows = (items: Row[]) =>
    items.map((d) => (
      <tr key={d.id} className="bg-surface-base/50">
        <td className="px-3 py-1.5 text-fg-secondary">{d.name || "(unnamed)"}</td>
        <td className="px-3 py-1.5 text-fg-muted">{formatCriticalType(d.type)}</td>
        <td className="px-3 py-1.5 text-right font-mono tabular-nums text-fg">
          {d.distanceKm.toFixed(1)}
        </td>
      </tr>
    ));

  return (
    <CollapsibleSection
      title={`Unreachable critical infrastructure by distance (${rows.length})`}
      defaultOpen={false}
      className="rounded-lg border border-surface-border bg-transparent"
      summaryClassName="px-0"
      contentClassName="px-0 pb-0 pt-3"
    >
      <div className="overflow-x-auto rounded-lg border border-surface-border">
        <table className="w-full min-w-[420px] text-left text-xs">
          <thead className="border-b border-surface-border bg-surface-base text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
            <tr>
              <th
                className={headerClass()}
                aria-sort={
                  sortKey === "name"
                    ? sortDir === "asc"
                      ? "ascending"
                      : "descending"
                    : "none"
                }
                onClick={() => handleSort("name")}
              >
                Name{sortIndicator("name")}
              </th>
              <th
                className={headerClass()}
                aria-sort={
                  sortKey === "type"
                    ? sortDir === "asc"
                      ? "ascending"
                      : "descending"
                    : "none"
                }
                onClick={() => handleSort("type")}
              >
                Type{sortIndicator("type")}
              </th>
              <th
                className={headerClass("text-right")}
                aria-sort={
                  sortKey === "distance"
                    ? sortDir === "asc"
                      ? "ascending"
                      : "descending"
                    : "none"
                }
                onClick={() => handleSort("distance")}
              >
                Distance (km){sortIndicator("distance")}
              </th>
            </tr>
          </thead>
          <tbody className="divide-y divide-surface-border">
            {renderRows(rows)}
          </tbody>
        </table>
      </div>
    </CollapsibleSection>
  );
}

export function ServiceCorridorCoveragePanel({
  runId,
  countyFips,
  tractGeoid,
}: {
  runId?: string | null;
  countyFips?: string | null;
  tractGeoid?: string | null;
}) {
  const { fips: stateFips } = useStateScope();
  const { data: runs } = useSWR<InsightRunSummary[]>(
    runId ? null : insightRunsApiUrl(10, stateFips),
    fetcher,
    { refreshInterval: 15_000 },
  );

  const fallbackRunId = useMemo(() => {
    if (!runs) return null;
    const succeeded = runs.find((r) => r.status === "succeeded");
    return succeeded?.id ?? runs[0]?.id ?? null;
  }, [runs]);

  const effectiveRunId = runId ?? fallbackRunId;

  const scopeQs = tractGeoid
    ? `?tract_geoid=${encodeURIComponent(tractGeoid)}`
    : countyFips
      ? `?county_fips=${encodeURIComponent(countyFips)}`
      : "";
  const scoresUrl = effectiveRunId
    ? `${API_BASE_URL}/insights/runs/${effectiveRunId}/scores${scopeQs}`
    : null;

  const { data: scores, error } = useSWR<InsightRunScores>(
    scoresUrl,
    () => fetchInsightRunScores(effectiveRunId as string, tractGeoid ? { tractGeoid } : countyFips ? { countyFips } : undefined),
    { refreshInterval: 15_000 },
  );

  const scopeCounty = countyFips ?? (tractGeoid ? tractGeoid.slice(0, 5) : undefined);
  const { data: planningSummary } = useSWR(
    stateFips ? ["dest-summary", stateFips, scopeCounty ?? ""] : null,
    () => fetchDestinationsSummary(stateFips, scopeCounty),
    { revalidateOnFocus: false },
  );
  const { data: criticalSummary } = useSWR(
    stateFips ? ["crit-summary", stateFips, scopeCounty ?? ""] : null,
    () => fetchCriticalInfrastructureSummary(stateFips, scopeCounty),
    { revalidateOnFocus: false },
  );
  const { data: criticalCoverage } = useSWR(
    stateFips ? ["crit-coverage", stateFips, scopeCounty ?? ""] : null,
    () => fetchCriticalInfrastructureCoverage(stateFips, scopeCounty),
    { revalidateOnFocus: false },
  );

  if (error) {
    return (
      <p className="text-sm text-rose-700 dark:text-rose-400 p-5">
        Failed to load corridor coverage.
      </p>
    );
  }
  if (!effectiveRunId) {
    return null;
  }
  if (!scores) {
    return (
      <p className="text-sm text-fg-muted p-5">
        Loading service corridor coverage…
      </p>
    );
  }

  const planning = scores.service_corridor_coverage?.planning;
  const critical = scores.service_corridor_coverage?.critical_infrastructure;
  const corridorMeta = scores.service_corridor_coverage?.corridor_meta;

  const planningTotalByType = planningSummary?.by_type ?? {};
  const criticalTotalByType = criticalSummary?.by_type ?? {};
  const planningTotal =
    planningSummary?.total ?? planning?.total_count ?? 0;
  const criticalTotal =
    criticalSummary?.total ?? critical?.total_count ?? 0;
  const criticalReachableByType =
    criticalCoverage?.by_type ?? critical?.by_type ?? {};
  const criticalReachableCount =
    criticalCoverage?.reachable_count ?? critical?.reachable_count ?? 0;
  const totalDestinations = planningTotal + criticalTotal;
  const totalReachable = Math.min(
    (planning?.reachable_count ?? 0) + criticalReachableCount,
    totalDestinations,
  );

  if (totalDestinations === 0) {
    return (
      <div className="space-y-2 rounded-lg border border-dashed border-surface-border bg-surface-raised p-5">
        <h2 className="text-xs font-semibold uppercase tracking-wider text-fg-muted">
          Service corridor coverage
        </h2>
        <p className="text-xs text-fg-muted">
          No destinations are loaded for this scope yet. Trigger{" "}
          <code className="rounded bg-surface-border px-1 font-mono text-[10px]">
            POST /destinations/ingest
          </code>{" "}
          to populate the secondary planning KPI.
        </p>
      </div>
    );
  }

  const unreachable = planning?.unreachable_destinations ?? [];
  const planningStats = planning
    ? buildPlanningCategoryStats(planning)
    : { byCategory: {}, totalByCategory: {} };
  const planningTotalsForGrid: Record<string, number> = {
    ...planningStats.totalByCategory,
    ...planningTotalByType,
  };
  const criticalUnreachable =
    criticalCoverage?.unreachable ??
    critical?.unreachable ??
    [];

  return (
    <div className="space-y-4 rounded-lg border border-surface-border bg-surface-raised p-5">
      <header className="flex items-center gap-3">
        <span className="text-xs font-semibold uppercase tracking-wider text-fg-muted">
          Reachable destinations:
        </span>
        <span className="rounded-full bg-emerald-100 px-3 py-0.5 font-mono text-base font-bold text-emerald-700 dark:bg-emerald-900/30 dark:text-emerald-300">
          {totalReachable}
          <span className="text-[11px] font-normal text-emerald-700/70 dark:text-emerald-300/70">
            {" "}
            / {totalDestinations}
          </span>
        </span>
      </header>

      {planningTotal > 0 ? (
        <PlanningBreakdownGrid
          byCategory={planningStats.byCategory}
          totalByCategory={planningTotalsForGrid}
          unreachable={unreachable}
        />
      ) : null}

      {criticalTotal > 0 ? (
        <CriticalSubPanel
          byType={criticalReachableByType}
          totalByType={criticalTotalByType}
          unreachable={criticalUnreachable}
        />
      ) : null}

      {criticalTotal > 0 && criticalUnreachable.length > 0 ? (
        <>
          <hr className="border-surface-border py-1" />
          <CriticalDistanceTable unreachable={criticalUnreachable} />
        </>
      ) : null}

      {corridorMeta ? (
        <p className="text-[11px] text-fg-muted">
          Stop buffer: {corridorMeta.buffer_m ?? 1600} m.
          {corridorMeta.corridor_area_km2 != null ? (
            <>
              {" "}
              Corridor area: {corridorMeta.corridor_area_km2.toFixed(1)} km².
            </>
          ) : null}
        </p>
      ) : null}
    </div>
  );
}
