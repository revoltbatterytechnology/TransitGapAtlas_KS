"use client";

import { useEffect, useMemo, useState } from "react";
import useSWR from "swr";
import {
  OverviewRouteDemoMap,
  type SelectedRouteSummary,
} from "@/components/MapClient";
import { MapControlsBar } from "@/components/MapControlsBar";
import { RouteDetailsPanel } from "@/components/RouteDetailsPanel";
import {
  API_BASE_URL,
  type AgencyCatalogEntry,
  type EnergyRun,
  type FeedImportListItem,
  type PaginatedEnergyResults,
} from "@/lib/api";
import { useStateScope } from "@/lib/useStateScope";
import { formatFeedImportOptionLabel } from "@/lib/formatFeedImportLabel";

const fetcher = (url: string) => fetch(url).then((r) => r.json());

export function OverviewContent() {
  const { fips: stateFips } = useStateScope();
  const energyRunsUrl = stateFips
    ? `${API_BASE_URL}/energy/runs?state_fips=${encodeURIComponent(stateFips)}`
    : `${API_BASE_URL}/energy/runs`;
  const { data: energyRuns } = useSWR<EnergyRun[]>(energyRunsUrl, fetcher);
  const { data: mapImports } = useSWR<FeedImportListItem[]>(
    `${API_BASE_URL}/feeds/imports?limit=200`,
    fetcher,
  );

  const hasSucceededRun = useMemo(
    () => energyRuns?.some((r) => r.status === "succeeded") ?? false,
    [energyRuns],
  );

  const [selected, setSelected] = useState<SelectedRouteSummary | null>(null);

  const perRouteEnergyUrl = useMemo(() => {
    if (!hasSucceededRun || !selected) return null;
    const p = new URLSearchParams({ all_runs: "true", limit: "1" });
    p.set("route_id", selected.route_id);
    if (stateFips) p.set("state_fips", stateFips);
    return `${API_BASE_URL}/energy/results?${p}`;
  }, [hasSucceededRun, selected, stateFips]);

  const { data: perRouteEnergy, isLoading: energyLoading } = useSWR<PaginatedEnergyResults>(
    perRouteEnergyUrl,
    fetcher,
  );

  const selectedEnergy = useMemo(
    () => perRouteEnergy?.items?.[0] ?? null,
    [perRouteEnergy],
  );
  const energyLoaded = !energyLoading && (perRouteEnergyUrl === null || perRouteEnergy !== undefined);

  const { data: catalogEntries } = useSWR<AgencyCatalogEntry[]>(
    `${API_BASE_URL}/agencies?limit=500`,
    fetcher,
  );

  const catalogAgencyNameForSelected = useMemo(() => {
    if (!selected?.feed_id || !catalogEntries?.length) return null;
    const linked = catalogEntries.find(
      (e) => e.feed_id === selected.feed_id,
    );
    return linked?.name?.trim() || null;
  }, [selected, catalogEntries]);
  const [mapImportFilter, setMapImportFilter] = useState<string>("");

  useEffect(() => {
    setSelected(null);
  }, [mapImportFilter]);

  function handleMapImportChange(value: string) {
    setMapImportFilter(value);
  }

  const feedImportIdForMap = mapImportFilter.trim() || null;
  const selectedImport = (mapImports ?? []).find(
    (im) => im.id === mapImportFilter,
  );

  return (
    <>
      <header className="mb-8">
        <div className="flex flex-col gap-1.5">
          <h1 className="text-3xl font-semibold tracking-tight text-fg-display">
            Overview
          </h1>
          <p className="text-xs font-semibold uppercase tracking-[0.2em] text-accent-muted">
            Kansas Transit Intelligence Platform
          </p>
        </div>
      </header>

      <section className="mb-6 min-w-0">
        <MapControlsBar>
          <label className="block min-w-0 w-full max-w-md text-xs font-medium text-fg-secondary">
            Routes on map
            <select
              value={mapImportFilter}
              onChange={(e) => handleMapImportChange(e.target.value)}
              className="mt-1 block w-full max-w-full truncate rounded-md border border-surface-border bg-surface-input px-3 py-2 text-sm font-medium text-fg-default shadow-sm"
              title={
                selectedImport
                  ? formatFeedImportOptionLabel(selectedImport).title
                  : "All imports (combined)"
              }
            >
              <option value="">All imports (combined)</option>
              {(mapImports ?? []).map((im) => {
                const { label, title } = formatFeedImportOptionLabel(im);
                return (
                  <option key={im.id} value={im.id} title={title}>
                    {label}
                  </option>
                );
              })}
            </select>
          </label>
          {feedImportIdForMap ? (
            <p className="min-w-0 max-w-md text-[11px] font-medium leading-snug text-fg-muted">
              Stops layer matches this import snapshot.
            </p>
          ) : null}
        </MapControlsBar>
        <div className="relative z-0 min-w-0 overflow-hidden">
          <OverviewRouteDemoMap
            selectedKey={selected?.key ?? null}
            onSelectRoute={setSelected}
            feedImportId={feedImportIdForMap}
          />
        </div>
        <ul className="mt-3 flex flex-wrap items-center gap-x-5 gap-y-2 text-xs text-fg-subtle">
          <li className="flex items-center gap-2">
            <span className="inline-block h-2.5 w-2.5 rounded-full bg-emerald-500" />
            Local stop
          </li>
          <li className="flex items-center gap-2">
            <span className="inline-block h-2.5 w-2.5 rounded-full bg-blue-500" />
            Major stop · 2 routes
          </li>
          <li className="flex items-center gap-2">
            <span className="inline-block h-2.5 w-2.5 rounded-full bg-rose-500" />
            Hub · 3+ routes or high traffic
          </li>
        </ul>
      </section>

      <section className="mb-10">
        <div className="mb-3 flex items-center justify-between gap-3">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-fg-muted">
            Route details
          </h2>
          {selected ? (
            <button
              type="button"
              onClick={() => setSelected(null)}
              className="rounded-md border border-surface-border bg-surface-raised px-2.5 py-1 text-[11px] font-semibold text-fg-secondary shadow-sm hover:border-rose-300 hover:text-rose-600 dark:hover:border-rose-700 dark:hover:text-rose-400"
            >
              Clear
            </button>
          ) : null}
        </div>
        <RouteDetailsPanel
          catalogAgencyName={catalogAgencyNameForSelected}
          route={selected}
          energy={selectedEnergy}
          energyLoaded={energyLoaded}
          hasSucceededRun={hasSucceededRun}
        />
      </section>
    </>
  );
}
