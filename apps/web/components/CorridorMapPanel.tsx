"use client";

import { useMemo, useState } from "react";
import useSWR from "swr";
import { TransitMap, type DestinationPointSelectPayload } from "@/components/MapClient";
import {
  API_BASE_URL,
  fetchInsightRunScores,
  insightRunsApiUrl,
  type FeatureCollection,
  type InsightRunScores,
  type InsightRunSummary,
} from "@/lib/api";
import {
  buildCorridorReachability,
  lookupDestinationReachability,
} from "@/lib/corridorReachability";
import { useStateScope } from "@/lib/useStateScope";

const PLANNING_TYPES = [
  "university",
  "government",
  "city",
  "health_social",
] as const;
const CRITICAL_TYPES = [
  "hospital",
  "police",
  "fire_station",
  "ambulance_station",
] as const;

type PlanningType = (typeof PLANNING_TYPES)[number];
type CriticalType = (typeof CRITICAL_TYPES)[number];

const fetcher = (url: string) => fetch(url).then((r) => r.json());

function filterByType(
  fc: FeatureCollection | null | undefined,
  enabled: Set<string>,
): FeatureCollection | null {
  if (!fc) return null;
  return {
    type: "FeatureCollection",
    features: fc.features.filter((f) => {
      const type = String(
        (f.properties as Record<string, unknown> | undefined)?.type ?? "",
      );
      return enabled.has(type);
    }),
  } as FeatureCollection;
}

export function CorridorMapPanel({ runId }: { runId?: string | null }) {
  const { fips } = useStateScope();

  const { data: runs } = useSWR<InsightRunSummary[]>(
    runId ? null : insightRunsApiUrl(10, fips),
    fetcher,
    { refreshInterval: 15_000 },
  );
  const fallbackRunId = useMemo(() => {
    if (!runs) return null;
    const succeeded = runs.find((r) => r.status === "succeeded");
    return succeeded?.id ?? runs[0]?.id ?? null;
  }, [runs]);
  const effectiveRunId = runId ?? fallbackRunId;

  const { data: planning } = useSWR<FeatureCollection>(
    fips
      ? `${API_BASE_URL}/destinations/geojson?state_fips=${fips}&limit=5000`
      : null,
    fetcher,
  );
  const { data: critical } = useSWR<FeatureCollection>(
    fips
      ? `${API_BASE_URL}/critical-infrastructure/geojson?state_fips=${fips}&limit=5000`
      : null,
    fetcher,
  );
  const { data: scores } = useSWR<InsightRunScores>(
    effectiveRunId
      ? `${API_BASE_URL}/insights/runs/${effectiveRunId}/scores`
      : null,
    () => fetchInsightRunScores(effectiveRunId as string),
    { revalidateOnFocus: false, dedupingInterval: 60_000 },
  );

  const corridorBufferM =
    scores?.service_corridor_coverage?.corridor_meta?.buffer_m ?? 1600;

  const destinationReachability = useMemo(
    () =>
      effectiveRunId
        ? buildCorridorReachability(scores, planning, critical)
        : null,
    [effectiveRunId, scores, planning, critical],
  );

  const [planningEnabled, setPlanningEnabled] = useState<Set<string>>(
    () => new Set(PLANNING_TYPES),
  );
  const [criticalEnabled, setCriticalEnabled] = useState<Set<string>>(
    () => new Set(CRITICAL_TYPES),
  );
  const [selected, setSelected] = useState<DestinationPointSelectPayload | null>(
    null,
  );
  const [focusGeom, setFocusGeom] = useState<GeoJSON.Geometry | null>(null);

  const filteredPlanning = useMemo(
    () => filterByType(planning ?? null, planningEnabled),
    [planning, planningEnabled],
  );
  const filteredCritical = useMemo(
    () => filterByType(critical ?? null, criticalEnabled),
    [critical, criticalEnabled],
  );

  function togglePlanning(type: PlanningType) {
    setPlanningEnabled((prev) => {
      const next = new Set(prev);
      if (next.has(type)) next.delete(type);
      else next.add(type);
      return next;
    });
  }
  function toggleCritical(type: CriticalType) {
    setCriticalEnabled((prev) => {
      const next = new Set(prev);
      if (next.has(type)) next.delete(type);
      else next.add(type);
      return next;
    });
  }

  function handleSelect(payload: DestinationPointSelectPayload) {
    setSelected(payload);
    setFocusGeom({ type: "Point", coordinates: [payload.lon, payload.lat] });
  }

  const reachabilityEntries = Object.values(destinationReachability ?? {});
  const reachableCount = reachabilityEntries.filter(Boolean).length;
  const unreachableCount = reachabilityEntries.filter((v) => v === false).length;

  return (
    <div className="space-y-3 rounded-lg border border-surface-border bg-surface-raised p-5">
      <header className="flex flex-wrap items-baseline justify-between gap-3 border-b border-surface-border pb-3">
        <div>
          <h2 className="text-xs font-semibold uppercase tracking-wider text-fg-muted">
            Destination + critical infrastructure map
          </h2>
        </div>
        <div className="text-right text-[11px] text-fg-muted">
          <p>
            Reachable:{" "}
            <span className="font-mono text-emerald-700 dark:text-emerald-400">
              {destinationReachability ? reachableCount : "—"}
            </span>
          </p>
          <p>
            Unreachable:{" "}
            <span className="font-mono text-rose-700 dark:text-rose-400">
              {destinationReachability ? unreachableCount : "—"}
            </span>
          </p>
        </div>
      </header>

      <p className="text-[10px] text-fg-muted">
        POI fill = destination type · ring = corridor reachable (green) / not reachable
        (red) · routes violet · stops blue
      </p>

      <div className="flex flex-wrap items-center gap-4 text-[11px]">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-fg-muted">Planning:</span>
          {PLANNING_TYPES.map((type) => (
            <label key={type} className="inline-flex items-center gap-1">
              <input
                type="checkbox"
                checked={planningEnabled.has(type)}
                onChange={() => togglePlanning(type)}
                className="h-3 w-3"
              />
              <span className="capitalize">{type.replace("_", " ")}</span>
            </label>
          ))}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-fg-muted">Critical:</span>
          {CRITICAL_TYPES.map((type) => (
            <label key={type} className="inline-flex items-center gap-1">
              <input
                type="checkbox"
                checked={criticalEnabled.has(type)}
                onChange={() => toggleCritical(type)}
                className="h-3 w-3"
              />
              <span className="capitalize">{type.replace("_", " ")}</span>
            </label>
          ))}
        </div>
      </div>

      <TransitMap
        planningDestinations={filteredPlanning}
        criticalInfrastructure={filteredCritical}
        destinationReachability={destinationReachability}
        onDestinationSelect={handleSelect}
        focusGeom={focusGeom}
        showTransitLayers
        preferCanvas
      />

      {selected ? (
        <div className="rounded-md border border-surface-border bg-surface-base/60 p-3 text-xs dark:bg-surface-base/30">
          <p className="font-semibold text-fg-secondary">
            {String(selected.properties.name || "(unnamed)")}{" "}
            <span className="text-fg-muted">({selected.layer})</span>
          </p>
          <p className="text-fg-muted">
            Type: {String(selected.properties.type ?? "?")} · ({selected.lat.toFixed(4)},{" "}
            {selected.lon.toFixed(4)})
          </p>
          {(() => {
            const selectedId = String(
              selected.properties.id ?? "",
            );
            const status = lookupDestinationReachability(
              destinationReachability,
              selectedId,
            );
            if (status === false) {
              return (
                <p className="mt-1 text-rose-700 dark:text-rose-400">
                  Not reachable within the service corridor
                </p>
              );
            }
            if (status === true) {
              return (
                <p className="mt-1 text-emerald-700 dark:text-emerald-400">
                  Within {corridorBufferM} m of a corridor-served route stop.
                </p>
              );
            }
            return (
              <p className="mt-1 text-fg-muted">
                Select a succeeded insight run to see corridor reachability.
              </p>
            );
          })()}
        </div>
      ) : null}
    </div>
  );
}
