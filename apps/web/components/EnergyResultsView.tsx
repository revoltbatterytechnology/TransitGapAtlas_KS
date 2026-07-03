"use client";

import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { usePathname } from "next/navigation";
import useSWR from "swr";
import {
  API_BASE_URL,
  compareBevVsDieselRoute,
  fetchCensusInfo,
  readEnergySpec,
  type CensusDbInfo,
  type EnergyRun,
  type FeedImportListItem,
  type PaginatedEnergyResults,
  type RouteEnergyResultRow,
  type FeatureCollection,
} from "@/lib/api";
import { EnergyResultRowDetails } from "@/components/EnergyResultRowDetails";
import { EnergyGeoMapPanel, type GeoMode } from "@/components/EnergyGeoMapPanel";
import { EnergyAgencyCards } from "@/components/EnergyAgencyCards";
import { EnergyContextBar } from "@/components/EnergyContextBar";
import { EnergyGeoSelectionBanner } from "@/components/EnergyGeoSelectionBanner";
import { EnergyAgencyPrompt } from "@/components/EnergyAgencyPrompt";
import { SettingsCollapsibleBlock } from "@/components/SettingsCollapsibleBlock";
import { formatEnergyRunOptionLabel } from "@/lib/formatEnergyRunLabel";
import { formatFeedImportOptionLabel } from "@/lib/formatFeedImportLabel";
import {
  clearGeoSelection as clearStoredGeoSelection,
  readGeoSelection,
  writeGeoSelection,
} from "@/lib/geoSelection";
import { routeSelectionKey, routeSelectionKeyFromProps } from "@/lib/routeSelectionKey";
import { useStateScope } from "@/lib/useStateScope";

const GEO_MODE_OPTIONS: { mode: GeoMode; label: string }[] = [
  { mode: "county", label: "County" },
  { mode: "tract", label: "Tract" },
];

const ENERGY_BLOCKS = ["filters", "agencies", "results"] as const;
type EnergyBlockId = (typeof ENERGY_BLOCKS)[number];

const DEFAULT_OPEN: Record<EnergyBlockId, boolean> = {
  filters: false,
  agencies: false,
  results: true,
};

const HEADER_BTN_CLASS =
  "rounded-md border border-surface-border bg-white px-3 py-1.5 text-xs font-semibold uppercase tracking-wider text-fg-secondary shadow-sm hover:border-accent/40 hover:text-fg-default dark:bg-surface-raised dark:shadow-none";

const fetcher = (url: string) => fetch(url).then((r) => r.json());

function corridorLine(longName: string | null | undefined): string | null {
  const t = longName?.trim();
  return t || null;
}

export function EnergyResultsView() {
  const pathname = usePathname();
  const { fips: stateFips, state } = useStateScope();
  const pageSize = 25;
  const [routeFilter, setRouteFilter] = useState("");
  const [debouncedFilter, setDebouncedFilter] = useState("");
  const [runFilter, setRunFilter] = useState("");
  const [importFilter, setImportFilter] = useState("");
  const manualRunRef = useRef(false);
  const [page, setPage] = useState(0);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [blockOpen, setBlockOpen] =
    useState<Record<EnergyBlockId, boolean>>(DEFAULT_OPEN);

  const setBlock = useCallback((id: EnergyBlockId, open: boolean) => {
    setBlockOpen((prev) => ({ ...prev, [id]: open }));
  }, []);

  const openAll = useCallback(() => {
    setBlockOpen(
      Object.fromEntries(ENERGY_BLOCKS.map((id) => [id, true])) as Record<
        EnergyBlockId,
        boolean
      >,
    );
  }, []);

  const closeAll = useCallback(() => {
    setBlockOpen(
      Object.fromEntries(ENERGY_BLOCKS.map((id) => [id, false])) as Record<
        EnergyBlockId,
        boolean
      >,
    );
  }, []);

  const [geoMode, setGeoMode] = useState<GeoMode>("county");
  const [selectedCounty, setSelectedCounty] = useState<string | null>(null);
  const [selectedTract, setSelectedTract] = useState<string | null>(null);
  const [selectedGeoLabel, setSelectedGeoLabel] = useState<string | null>(null);
  const [selectedAgencyId, setSelectedAgencyId] = useState<string | null>(null);
  const [selectedAgencyName, setSelectedAgencyName] = useState<string | null>(
    null,
  );
  const [geoOverlayHidden, setGeoOverlayHidden] = useState(false);
  const [mapRouteKey, setMapRouteKey] = useState<string | null>(null);
  const [mapRouteProps, setMapRouteProps] = useState<Record<
    string,
    unknown
  > | null>(null);
  const [selectedRouteRow, setSelectedRouteRow] =
    useState<RouteEnergyResultRow | null>(null);
  const [agencyFlyTrigger, setAgencyFlyTrigger] = useState(0);
  const [homeFlyTrigger, setHomeFlyTrigger] = useState(0);
  const [routeFocusTrigger, setRouteFocusTrigger] = useState(0);
  const resultsBlockRef = useRef<HTMLDivElement>(null);
  const agenciesBlockRef = useRef<HTMLDivElement>(null);
  const mapSectionRef = useRef<HTMLElement>(null);
  const prevGeoModeRef = useRef<GeoMode | null>(null);
  const selectionSourceRef = useRef<"map" | "table" | null>(null);
  const pendingMapRouteKeyRef = useRef<string | null>(null);

  const importsUrl = stateFips
    ? `${API_BASE_URL}/feeds/imports?limit=200&state_fips=${encodeURIComponent(stateFips)}`
    : `${API_BASE_URL}/feeds/imports?limit=200`;
  const { data: mapImports } = useSWR<FeedImportListItem[]>(
    importsUrl,
    fetcher,
  );

  const energyRunsUrl = stateFips
    ? `${API_BASE_URL}/energy/runs?state_fips=${encodeURIComponent(stateFips)}`
    : `${API_BASE_URL}/energy/runs`;
  const { data: energyRuns, mutate: mutateEnergyRuns } = useSWR<EnergyRun[]>(energyRunsUrl, fetcher);

  const { data: censusInfo } = useSWR<CensusDbInfo>(
    stateFips ? ["census-info", stateFips] : null,
    () => fetchCensusInfo(stateFips as string),
  );

  const censusYear = useMemo(() => {
    if (!censusInfo) return null;
    const vintages = censusInfo.available_vintages ?? [];
    if (vintages.length > 0) return Math.max(...vintages);
    return censusInfo.latest_acs_vintage ?? censusInfo.configured_acs_vintage;
  }, [censusInfo]);

  const importById = useMemo(() => {
    const map = new Map<string, FeedImportListItem>();
    for (const im of mapImports ?? []) map.set(im.id, im);
    return map;
  }, [mapImports]);

  const filteredRuns = useMemo(() => {
    const runs = energyRuns ?? [];
    const importId = importFilter.trim();
    if (!importId) return runs;
    return runs.filter((r) => r.feed_import_id === importId);
  }, [energyRuns, importFilter]);

  const selectedRun = useMemo(
    () => filteredRuns.find((r) => r.id === runFilter) ?? null,
    [filteredRuns, runFilter],
  );

  useEffect(() => {
    manualRunRef.current = false;
  }, [pathname, stateFips]);

  useEffect(() => {
    void mutateEnergyRuns();
  }, [pathname, mutateEnergyRuns]);

  useEffect(() => {
    prevGeoModeRef.current = null;
    setGeoOverlayHidden(false);
    setRunFilter("");
    setImportFilter("");
    manualRunRef.current = false;
    setSelectedRouteRow(null);
    setMapRouteKey(null);
    setMapRouteProps(null);
    selectionSourceRef.current = null;
    pendingMapRouteKeyRef.current = null;
    setSelectedAgencyId(null);
    setSelectedAgencyName(null);
    const stored = readGeoSelection(stateFips);
    if (stored) {
      setGeoMode(stored.geoMode === "county" ? "county" : "tract");
      setSelectedCounty(stored.countyFips);
      setSelectedTract(stored.tractGeoid);
      setSelectedGeoLabel(stored.label);
    } else {
      setGeoMode("county");
      setSelectedCounty(null);
      setSelectedTract(null);
      setSelectedGeoLabel(null);
    }
  }, [stateFips]);

  useEffect(() => {
    if (!selectedCounty && !selectedTract) return;
    writeGeoSelection(stateFips, {
      geoMode,
      countyFips: selectedCounty,
      tractGeoid: selectedTract,
      label: selectedGeoLabel,
    });
  }, [
    stateFips,
    geoMode,
    selectedCounty,
    selectedTract,
    selectedGeoLabel,
  ]);

  useEffect(() => {
    if (!runFilter) return;
    const stillValid = filteredRuns.some((r) => r.id === runFilter);
    if (!stillValid) setRunFilter("");
  }, [filteredRuns, runFilter]);

  useEffect(() => {
    const t = setTimeout(() => setDebouncedFilter(routeFilter.trim()), 350);
    return () => clearTimeout(t);
  }, [routeFilter]);

  useEffect(() => {
    setPage(0);
  }, [
    debouncedFilter,
    runFilter,
    importFilter,
    selectedCounty,
    selectedTract,
    selectedAgencyId,
  ]);

  useEffect(() => {
    if (selectionSourceRef.current === "map") return;
    setExpandedId(null);
    setSelectedRouteRow(null);
    setMapRouteKey(null);
    setMapRouteProps(null);
  }, [page, debouncedFilter, runFilter]);

  useEffect(() => {
    if (selectionSourceRef.current === "map") return;
    selectionSourceRef.current = null;
    pendingMapRouteKeyRef.current = null;
    setSelectedRouteRow(null);
    setMapRouteKey(null);
    setMapRouteProps(null);
  }, [importFilter, selectedCounty, selectedTract]);

  useEffect(() => {
    setSelectedAgencyId(null);
    setSelectedAgencyName(null);
  }, [importFilter, runFilter, selectedCounty, selectedTract, geoMode]);

  useEffect(() => {
    if (prevGeoModeRef.current === null) {
      prevGeoModeRef.current = geoMode;
      return;
    }
    if (prevGeoModeRef.current === geoMode) return;
    prevGeoModeRef.current = geoMode;
    if (geoMode === "county") setSelectedTract(null);
    else setSelectedCounty(null);
    setSelectedGeoLabel(null);
  }, [geoMode]);

  const clearGeoSelection = useCallback(() => {
    setSelectedCounty(null);
    setSelectedTract(null);
    setSelectedGeoLabel(null);
    setSelectedAgencyId(null);
    setSelectedAgencyName(null);
    setHomeFlyTrigger((t) => t + 1);
    clearStoredGeoSelection(stateFips);
  }, [stateFips]);

  const clearAgency = useCallback(() => {
    setSelectedAgencyId(null);
    setSelectedAgencyName(null);
  }, []);

  const handleSelectAgency = useCallback(
    (agencyId: string, name: string) => {
      const isSame = selectedAgencyId === agencyId;
      setSelectedAgencyId(isSame ? null : agencyId);
      setSelectedAgencyName(isSame ? null : name);
      if (isSame) {
        setHomeFlyTrigger((t) => t + 1);
      } else {
        setBlock("results", true);
        setAgencyFlyTrigger((t) => t + 1);
        requestAnimationFrame(() => {
          mapSectionRef.current?.scrollIntoView({
            behavior: "smooth",
            block: "start",
          });
        });
      }
    },
    [selectedAgencyId, setBlock],
  );

  const navigateToAgencies = useCallback(() => {
    setBlock("agencies", true);
    requestAnimationFrame(() => {
      agenciesBlockRef.current?.scrollIntoView({
        behavior: "smooth",
        block: "start",
      });
    });
  }, [setBlock]);

  const agencyFeedImportIds = useMemo(() => {
    if (selectedRun?.feed_import_id) return [selectedRun.feed_import_id];
    const ids = new Set<string>();
    for (const run of filteredRuns) {
      if (run.status === "succeeded" && run.feed_import_id) {
        ids.add(run.feed_import_id);
      }
    }
    return [...ids];
  }, [filteredRuns, selectedRun]);

  const mapFeedImportId = null; // always show all routes/stops regardless of run selection
  const activeCounty = geoMode === "county" ? selectedCounty : null;
  const activeTract = geoMode === "tract" ? selectedTract : null;
  const geoScoped = Boolean(activeCounty || activeTract);
  const activeGeoValue = geoMode === "tract" ? activeTract : activeCounty;

  const selectedRouteKey =
    selectedRouteRow != null
      ? routeSelectionKey(selectedRouteRow)
      : mapRouteKey;

  const routeShapeScope = useMemo(() => {
    if (selectedRouteRow) {
      return {
        feed_id: selectedRouteRow.feed_id,
        feed_import_id: selectedRouteRow.feed_import_id,
        route_id: selectedRouteRow.route_id,
      };
    }
    if (!mapRouteProps) return null;
    const feedId = mapRouteProps.feed_id;
    const routeId = mapRouteProps.route_id;
    if (feedId == null || routeId == null) return null;
    return {
      feed_id: String(feedId),
      feed_import_id:
        typeof mapRouteProps.feed_import_id === "string"
          ? mapRouteProps.feed_import_id
          : null,
      route_id: String(routeId),
    };
  }, [selectedRouteRow, mapRouteProps]);

  const routeShapesUrl = useMemo(() => {
    if (!routeShapeScope) return null;
    const p = new URLSearchParams({
      limit: "20000",
      feed_id: routeShapeScope.feed_id,
    });
    if (routeShapeScope.feed_import_id) {
      p.set("feed_import_id", routeShapeScope.feed_import_id);
    }
    if (stateFips) p.set("state_fips", stateFips);
    return `${API_BASE_URL}/routes?${p}`;
  }, [routeShapeScope, stateFips]);

  const { data: routeShapes } = useSWR<FeatureCollection>(
    routeShapesUrl,
    fetcher,
  );

  const routeFocusGeom = useMemo((): FeatureCollection | null => {
    if (!selectedRouteKey || !routeShapes?.features.length) return null;
    const features = routeShapes.features.filter((feature) => {
      return (
        routeSelectionKeyFromProps(
          feature.properties as Record<string, unknown>,
        ) === selectedRouteKey
      );
    });
    return features.length
      ? { type: "FeatureCollection", features }
      : null;
  }, [selectedRouteKey, routeShapes]);

  const selectedRouteAgencyId = useMemo<string | null>(() => {
    if (mapRouteProps?.agency_id) return String(mapRouteProps.agency_id);
    if (selectedRouteKey && routeShapes?.features.length) {
      const f = routeShapes.features.find(
        (feat) => routeSelectionKeyFromProps(feat.properties as Record<string, unknown>) === selectedRouteKey,
      );
      const aid = (f?.properties as Record<string, unknown> | undefined)?.agency_id;
      if (aid) return String(aid);
    }
    return null;
  }, [mapRouteProps, selectedRouteKey, routeShapes]);

  const qs = useMemo(() => {
    const p = new URLSearchParams();
    p.set("limit", String(pageSize));
    p.set("offset", String(page * pageSize));
    if (debouncedFilter) p.set("route_id", debouncedFilter);
    if (runFilter) {
      p.set("fastsim_run_id", runFilter);
    } else {
      p.set("all_runs", "true");
      if (importFilter) p.set("feed_import_id", importFilter);
      if (stateFips) p.set("state_fips", stateFips);
    }
    if (selectedAgencyId) p.set("agency_id", selectedAgencyId);
    if (censusYear != null && (activeTract || activeCounty)) {
      p.set("census_year", String(censusYear));
      if (activeTract) p.set("tract_geoid", activeTract);
      else if (activeCounty) p.set("county_fips", activeCounty);
    }
    return p.toString();
  }, [
    page,
    pageSize,
    debouncedFilter,
    runFilter,
    importFilter,
    stateFips,
    selectedAgencyId,
    censusYear,
    activeCounty,
    activeTract,
  ]);

  const { data, error, isLoading } = useSWR<PaginatedEnergyResults>(
    `${API_BASE_URL}/energy/results?${qs}`,
    fetcher,
  );

  const scrollToMap = useCallback(() => {
    requestAnimationFrame(() => {
      mapSectionRef.current?.scrollIntoView({
        behavior: "smooth",
        block: "start",
      });
    });
  }, []);

  const scrollToRouteRow = useCallback((rowId: string) => {
    requestAnimationFrame(() => {
      resultsBlockRef.current?.scrollIntoView({
        behavior: "smooth",
        block: "start",
      });
      setTimeout(() => {
        document
          .getElementById(`energy-route-row-${rowId}`)
          ?.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }, 120);
    });
  }, []);

  const handleMapRouteSelect = useCallback(
    (props: Record<string, unknown>) => {
      const key = routeSelectionKeyFromProps(props);
      if (!key) return;
      const routeId = props.route_id;
      selectionSourceRef.current = "map";
      pendingMapRouteKeyRef.current = key;
      setMapRouteKey(key);
      setMapRouteProps(props);
      setSelectedRouteRow(null);
      setExpandedId(null);
      if (routeId != null) setRouteFilter(String(routeId));
      setPage(0);
      setRouteFocusTrigger((t) => t + 1);
      setBlock("results", true);
      setSelectedCounty(null);
      setSelectedTract(null);
      setSelectedGeoLabel(null);
      clearStoredGeoSelection(stateFips);
    },
    [setBlock, stateFips],
  );

  const selectTableRoute = useCallback(
    (row: RouteEnergyResultRow) => {
      const rowRouteKey = routeSelectionKey(row);
      selectionSourceRef.current = "table";
      pendingMapRouteKeyRef.current = null;
      setSelectedRouteRow(row);
      setMapRouteKey(rowRouteKey);
      setMapRouteProps(null);
      setExpandedId(row.id);
      setRouteFocusTrigger((t) => t + 1);
      scrollToMap();
      setSelectedCounty(null);
      setSelectedTract(null);
      setSelectedGeoLabel(null);
      clearStoredGeoSelection(stateFips);
    },
    [scrollToMap, stateFips],
  );

  const clearTableRoute = useCallback(() => {
    selectionSourceRef.current = null;
    pendingMapRouteKeyRef.current = null;
    setSelectedRouteRow(null);
    setMapRouteKey(null);
    setMapRouteProps(null);
    setExpandedId(null);
    setHomeFlyTrigger((t) => t + 1);
  }, []);

  useEffect(() => {
    const pending = pendingMapRouteKeyRef.current;
    if (!pending || !data?.items.length) return;
    const row = data.items.find((r) => routeSelectionKey(r) === pending);
    if (!row) return;
    pendingMapRouteKeyRef.current = null;
    selectionSourceRef.current = null;
    setSelectedRouteRow(row);
    setExpandedId(row.id);
    setRouteFocusTrigger((t) => t + 1);
    scrollToRouteRow(row.id);
  }, [data, debouncedFilter, scrollToRouteRow]);

  const totalPages =
    data && data.total > 0 ? Math.ceil(data.total / pageSize) : 0;

  const contextCrumbs = useMemo(() => {
    const crumbs: {
      key: string;
      label: string;
      value: string;
      onClear?: () => void;
    }[] = [];
    if (state) {
      crumbs.push({ key: "state", label: "State", value: state.code });
    }
    if (geoScoped) {
      crumbs.push({
        key: "geo",
        label: geoMode === "tract" ? "Tract" : "County",
        value: selectedGeoLabel || activeGeoValue || "",
        onClear: clearGeoSelection,
      });
    }
    if (selectedAgencyId) {
      crumbs.push({
        key: "agency",
        label: "Agency",
        value: selectedAgencyName || selectedAgencyId,
        onClear: clearAgency,
      });
    }
    return crumbs;
  }, [
    state,
    geoScoped,
    geoMode,
    selectedGeoLabel,
    activeGeoValue,
    clearGeoSelection,
    selectedAgencyId,
    selectedAgencyName,
    clearAgency,
  ]);

  const resultsScopeLabel = useMemo(() => {
    const parts: string[] = [];
    if (geoScoped) parts.push(selectedGeoLabel || activeGeoValue || "");
    if (selectedAgencyName) parts.push(selectedAgencyName);
    return parts.filter(Boolean).join(" · ");
  }, [geoScoped, selectedGeoLabel, activeGeoValue, selectedAgencyName]);

  return (
    <>
      <header className="mb-6 flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-3xl font-semibold tracking-tight text-fg-display">
            Energy results
          </h1>
          {state ? (
            <p className="mt-1 text-sm text-fg-muted">
              {state.code} — {state.name}
            </p>
          ) : null}
        </div>
        <div className="flex items-center gap-2">
          <button type="button" onClick={openAll} className={HEADER_BTN_CLASS}>
            Open ALL
          </button>
          <button type="button" onClick={closeAll} className={HEADER_BTN_CLASS}>
            Close ALL
          </button>
        </div>
      </header>

      <section ref={mapSectionRef} className="mb-6 scroll-mt-4">
        <EnergyGeoMapPanel
          stateFips={stateFips ?? undefined}
          censusYear={censusYear ?? 0}
          mode={geoMode}
          selectedRouteKey={selectedRouteKey}
          routeFocusGeom={routeFocusGeom}
          selectedCounty={selectedCounty}
          selectedTract={selectedTract}
          feedImportId={mapFeedImportId}
          selectedAgencyId={selectedAgencyId}
          flyToRoutesTrigger={agencyFlyTrigger}
          flyToHomeTrigger={homeFlyTrigger}
          routeFocusTrigger={routeFocusTrigger}
          showGeoOverlay={!geoOverlayHidden}
          onClearGeo={clearGeoSelection}
          onRouteSelect={handleMapRouteSelect}
          onSelectCounty={(fips, name) => {
            setGeoOverlayHidden(false);
            setSelectedCounty(fips);
            setSelectedGeoLabel(
              name?.trim() ? `${name.trim()} (${fips})` : fips,
            );
            setRouteFilter("");
            setBlock("agencies", true);
          }}
          onSelectTract={(geoid) => {
            setGeoOverlayHidden(false);
            setSelectedTract(geoid);
            setSelectedGeoLabel(geoid);
            setRouteFilter("");
            setBlock("agencies", true);
          }}
        />
        <div className="mt-4">
          <EnergyGeoSelectionBanner
            geoMode={geoMode}
            label={selectedGeoLabel}
            fipsOrGeoid={activeGeoValue}
            onClear={clearGeoSelection}
          />
        </div>
        {(geoScoped || selectedAgencyName) ? (
          <div className="mt-3">
            <EnergyAgencyPrompt
              agencyName={selectedAgencyName}
              onNavigateToAgencies={navigateToAgencies}
              onClear={clearAgency}
            />
          </div>
        ) : null}
        <div className="mt-3">
          <EnergyContextBar crumbs={contextCrumbs} />
        </div>
      </section>

      <div key={stateFips} className="space-y-4">
      <SettingsCollapsibleBlock
        title="Filters"
        blockId="filters"
        open={blockOpen.filters}
        onOpenChange={(open) => setBlock("filters", open)}
      >
        <div className="grid gap-4 p-4 sm:grid-cols-2">
          <label className="block">
            <span className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
              Energy run
            </span>
            <select
              value={runFilter}
              onChange={(e) => {
                manualRunRef.current = true;
                setRunFilter(e.target.value);
              }}
              className="mt-2 block w-full rounded-md border border-surface-border bg-white px-2 py-1.5 text-sm text-fg dark:bg-surface-input"
            >
              <option value="">All runs</option>
              {filteredRuns.map((run) => {
                const { label, title } = formatEnergyRunOptionLabel(
                  run,
                  importById,
                );
                return (
                  <option key={run.id} value={run.id} title={title}>
                    {label}
                  </option>
                );
              })}
            </select>
          </label>

          <label className="block">
            <span className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
              Feed import (optional)
            </span>
            <select
              value={importFilter}
              onChange={(e) => setImportFilter(e.target.value)}
              className="mt-2 block w-full rounded-md border border-surface-border bg-white px-2 py-1.5 text-sm text-fg dark:bg-surface-input"
            >
              <option value="">All imports</option>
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

          <div>
            <p className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
              Geography
            </p>
            <div className="mt-2 flex flex-wrap items-center gap-1.5">
              {GEO_MODE_OPTIONS.map(({ mode, label }) => (
                <button
                  key={mode}
                  type="button"
                  onClick={() => {
                    setGeoOverlayHidden(false);
                    setGeoMode(mode);
                  }}
                  className={`rounded-full border px-2.5 py-1 text-[11px] font-medium transition-colors ${
                    !geoOverlayHidden && geoMode === mode
                      ? "border-emerald-600 bg-emerald-600 text-white shadow-sm"
                      : "border-surface-border bg-white text-fg-muted hover:text-fg-soft dark:bg-surface-input"
                  }`}
                >
                  {label}
                </button>
              ))}
              <button
                type="button"
                onClick={() => setGeoOverlayHidden(true)}
                className={`rounded-full border px-2.5 py-1 text-[11px] font-medium transition-colors ${
                  geoOverlayHidden
                    ? "border-slate-500 bg-slate-500 text-white shadow-sm"
                    : "border-surface-border bg-white text-fg-muted hover:text-fg-soft dark:bg-surface-input"
                }`}
              >
                Hide
              </button>
            </div>
          </div>

          <label className="block">
            <span className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
              Search route ID
            </span>
            <input
              value={routeFilter}
              onChange={(e) => {
                selectionSourceRef.current = null;
                pendingMapRouteKeyRef.current = null;
                setRouteFilter(e.target.value);
              }}
              placeholder="Substring match"
              className="mt-2 block w-full rounded-md border border-surface-border bg-white px-2 py-1.5 text-sm text-fg placeholder:text-fg-muted dark:bg-surface-input"
            />
          </label>
        </div>
      </SettingsCollapsibleBlock>

      <div ref={agenciesBlockRef} className="scroll-mt-4">
      <SettingsCollapsibleBlock
        title="Agencies"
        blockId="agencies"
        open={blockOpen.agencies}
        onOpenChange={(open) => setBlock("agencies", open)}
      >
        <div className="p-4">
          <EnergyAgencyCards
            feedImportIds={agencyFeedImportIds}
            censusYear={censusYear ?? 0}
            stateFips={stateFips ?? undefined}
            countyFips={activeCounty}
            tractGeoid={activeTract}
            selectedAgencyId={selectedAgencyId}
            agencyFilterId={selectedRouteAgencyId}
            onSelectAgency={handleSelectAgency}
          />
        </div>
      </SettingsCollapsibleBlock>
      </div>

      <div ref={resultsBlockRef}>
      <SettingsCollapsibleBlock
        title="Route results"
        blockId="results"
        open={blockOpen.results}
        onOpenChange={(open) => setBlock("results", open)}
      >
        <div className="p-4">
      {resultsScopeLabel ? (
        <p className="mb-3 text-xs font-semibold text-fg-secondary">
          {resultsScopeLabel}
          {data ? ` · ${data.total} route${data.total === 1 ? "" : "s"}` : ""}
        </p>
      ) : null}
      {error ? (
        <p className="text-sm text-rose-700 dark:text-rose-400">
          {(error as Error).message}
        </p>
      ) : null}
      {isLoading ? (
        <p className="text-sm text-fg-muted">Loading…</p>
      ) : !data?.items.length ? (
        <p className="text-sm text-fg-muted">
          {selectedAgencyId
            ? "No simulated routes for this agency in the selected scope — clear the agency or widen the geography."
            : geoScoped
              ? "No simulated routes in the selected geography — widen or clear the county/tract filter."
              : "No results yet — queue a FASTSim run under Settings · Energy runs."}
        </p>
      ) : (
        <>
          <div className="overflow-hidden rounded-2xl border border-surface-border bg-surface-raised shadow-md shadow-black/[0.06] dark:shadow-black/25">
            <div className="overflow-x-auto">
              <table className="w-full min-w-[700px] border-collapse text-left text-sm">
                <thead>
                  <tr className="border-b border-surface-border bg-surface-base/80">
                    <th className="w-10 px-2 py-3" aria-label="Expand row">
                      <span className="sr-only">Expand</span>
                    </th>
                    <th className="w-[5.25rem] whitespace-nowrap px-3 py-3 text-[10px] font-bold uppercase tracking-wider text-fg-muted">
                      ID
                    </th>
                    <th className="min-w-[12rem] px-3 py-3 text-[10px] font-bold uppercase tracking-wider text-fg-muted">
                      Route
                    </th>
                    <th className="whitespace-nowrap px-3 py-3 text-[10px] font-bold uppercase tracking-wider text-fg-muted">
                      Distance
                    </th>
                    <th className="whitespace-nowrap px-3 py-3 text-[10px] font-bold uppercase tracking-wider text-fg-muted">
                      BEV kWh/km
                    </th>
                    <th className="whitespace-nowrap px-3 py-3 text-[10px] font-bold uppercase tracking-wider text-fg-muted">
                      Diesel kWh/km
                    </th>
                    <th className="min-w-[8rem] px-3 py-3 text-[10px] font-bold uppercase tracking-wider text-fg-muted">
                      BEV vs diesel
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {data.items.map((row, i) => {
                    const raw = row.raw_result ?? {};
                    const diesel = readEnergySpec(raw, "diesel");
                    const bev = readEnergySpec(raw, "bev");
                    const rowDieselKwh =
                      diesel?.energy_kwh ?? row.energy_kwh ?? null;
                    const rowBevKwh = bev?.energy_kwh ?? null;
                    const cmp = compareBevVsDieselRoute(rowDieselKwh, rowBevKwh);
                    const shortName =
                      row.route_short_name?.trim() || null;
                    const corridor = corridorLine(row.route_long_name);
                    const rowRouteKey = routeSelectionKey(row);
                    const routeSelected = selectedRouteKey === rowRouteKey;

                    return (
                      <Fragment key={row.id}>
                        <tr
                          key={row.id}
                          id={`energy-route-row-${row.id}`}
                          role="button"
                          tabIndex={0}
                          aria-pressed={routeSelected}
                          onClick={() => {
                            if (routeSelected) clearTableRoute();
                            else selectTableRoute(row);
                          }}
                          onKeyDown={(e) => {
                            if (e.key === "Enter" || e.key === " ") {
                              e.preventDefault();
                              if (routeSelected) clearTableRoute();
                              else selectTableRoute(row);
                            }
                          }}
                          className={`cursor-pointer border-b border-surface-border/80 transition-colors ${
                            routeSelected
                              ? "bg-emerald-100/70 hover:bg-emerald-100/90 dark:bg-emerald-950/50 dark:hover:bg-emerald-950/70"
                              : i % 2 === 0
                                ? "bg-surface-raised hover:bg-surface-base/70"
                                : "bg-surface-base/35 hover:bg-surface-base/60"
                          }`}
                        >
                          <td className="align-middle px-1 py-2">
                            <button
                              type="button"
                              aria-expanded={expandedId === row.id}
                              aria-label={
                                expandedId === row.id
                                  ? "Collapse simulation details"
                                  : "Expand simulation details"
                              }
                              onClick={(e) => {
                                e.stopPropagation();
                                setExpandedId((cur) =>
                                  cur === row.id ? null : row.id,
                                );
                              }}
                              className="flex h-9 w-9 items-center justify-center rounded-lg border border-transparent text-fg-muted hover:border-surface-border hover:bg-surface-base/80 hover:text-fg-default"
                            >
                              <span className="text-xs font-bold leading-none">
                                {expandedId === row.id ? "▼" : "▶"}
                              </span>
                            </button>
                          </td>
                          <td className="align-middle px-3 py-3">
                            <code className="block max-w-[5rem] truncate font-mono text-[10px] font-semibold leading-tight text-fg-secondary">
                              {row.route_id}
                            </code>
                          </td>
                          <td className="max-w-[16rem] align-middle px-3 py-3">
                            <div className="font-semibold leading-snug text-fg-default">
                              {shortName ?? "—"}
                            </div>
                            {corridor ? (
                              <div className="mt-1 line-clamp-2 text-xs leading-snug text-fg-muted">
                                {corridor}
                              </div>
                            ) : (
                              <div className="mt-1 text-xs text-fg-dim">—</div>
                            )}
                          </td>
                          <td className="whitespace-nowrap px-3 py-3 align-middle tabular-nums text-sm font-semibold text-fg-default">
                            {row.distance_km != null
                              ? `${row.distance_km.toFixed(1)} km`
                              : "—"}
                          </td>
                          <td className="whitespace-nowrap px-3 py-3 align-middle tabular-nums text-sm font-semibold text-fg-default">
                            {bev?.energy_per_km_kwh != null
                              ? bev.energy_per_km_kwh.toFixed(2)
                              : "—"}
                          </td>
                          <td className="whitespace-nowrap px-3 py-3 align-middle tabular-nums text-sm font-semibold text-fg-default">
                            {diesel?.energy_per_km_kwh != null
                              ? diesel.energy_per_km_kwh.toFixed(2)
                              : row.energy_per_km_kwh != null
                                ? row.energy_per_km_kwh.toFixed(2)
                                : "—"}
                          </td>
                          <td className="px-3 py-3 align-middle text-sm tabular-nums">
                            {cmp == null ? (
                              <span className="text-fg-muted">—</span>
                            ) : Math.abs(cmp.pct_less_vs_diesel) <= 0.05 ? (
                              <span className="font-medium text-fg-secondary">~tie</span>
                            ) : (
                              <span
                                className={`font-bold ${
                                  cmp.pct_less_vs_diesel > 0
                                    ? "text-emerald-600 dark:text-emerald-300"
                                    : "text-rose-600 dark:text-rose-300"
                                }`}
                              >
                                Δ{" "}
                                {cmp.delta_kwh.toLocaleString(undefined, {
                                  maximumFractionDigits: 1,
                                  minimumFractionDigits: 1,
                                })}{" "}
                                kWh
                              </span>
                            )}
                          </td>
                        </tr>
                        {expandedId === row.id ? (
                          <tr
                            key={`${row.id}-detail`}
                            className="border-b border-surface-border bg-surface-base/40"
                          >
                            <td colSpan={7} className="p-0 align-top">
                              <EnergyResultRowDetails row={row} />
                            </td>
                          </tr>
                        ) : null}
                      </Fragment>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>

          <div className="mt-4 flex flex-wrap items-center justify-between gap-3 text-xs font-semibold text-fg-secondary">
            <span>
              {data.total} row{data.total === 1 ? "" : "s"}
              {totalPages > 1
                ? ` · Page ${page + 1} of ${totalPages}`
                : null}
            </span>
            <div className="flex gap-2">
              <button
                type="button"
                disabled={page <= 0}
                onClick={() => {
                  selectionSourceRef.current = null;
                  setPage((p) => Math.max(0, p - 1));
                }}
                className="rounded-lg border border-surface-border bg-surface-raised px-3 py-1.5 font-medium text-fg-default shadow-sm hover:border-accent/40 disabled:opacity-40"
              >
                Previous
              </button>
              <button
                type="button"
                disabled={totalPages === 0 || page >= totalPages - 1}
                onClick={() => {
                  selectionSourceRef.current = null;
                  setPage((p) => p + 1);
                }}
                className="rounded-lg border border-surface-border bg-surface-raised px-3 py-1.5 font-medium text-fg-default shadow-sm hover:border-accent/40 disabled:opacity-40"
              >
                Next
              </button>
            </div>
          </div>
        </>
      )}
        </div>
      </SettingsCollapsibleBlock>
      </div>
      </div>
    </>
  );
}
