"use client";

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import type { Route } from "next";
import useSWR from "swr";
import { CollapsibleSection } from "@/components/CollapsibleSection";
import { GapDetailPanel } from "@/components/GapDetailPanel";
import { GapGeoSelectionBanner } from "@/components/GapGeoSelectionBanner";
import { TransitMap, type GapFeatureSelectPayload } from "@/components/MapClient";
import { TractDetailPanel } from "@/components/TractDetailPanel";
import { MapLayerControls, type MapLayerState } from "@/components/MapLayerControls";
import { GapRunContextCard } from "@/components/GapRunContextCard";

import {
  API_BASE_URL,
  swrFetcher,
  type AnalysisRun,
  type FeatureCollection,
  type GapAnalysisSummary,
} from "@/lib/api";
import { formatNearestStopDistance } from "@/lib/formatNearestStop";
import { underservedLabel, formatPopulation } from "@/lib/formatMetrics";
import {
  clearGeoSelection,
  readGeoSelection,
  writeGeoSelection,
} from "@/lib/geoSelection";
import { useStateScope } from "@/lib/useStateScope";
import { SaveFiltersToggle } from "@/components/SaveFiltersToggle";
import {
  pickDefaultRunId,
  readSavedFilter,
  useSaveFilters,
  writeSavedFilter,
} from "@/lib/savedFilters";

const PAGE = "gap-analysis";

const fetcher = swrFetcher;

type GeographyMode = "county" | "tract" | "block_group";

const SEVERITY_OPTIONS = ["high", "medium", "low"] as const;
type Severity = (typeof SEVERITY_OPTIONS)[number];

const SEVERITY_ORDER: Record<string, number> = {
  covered: -1,
  low: 0,
  medium: 1,
  high: 2,
};

const SEVERITY_BADGE: Record<string, string> = {
  high: "bg-rose-500/20 text-rose-700 dark:text-rose-300",
  medium: "bg-amber-500/20 text-amber-800 dark:text-amber-300",
  low: "bg-emerald-500/20 text-emerald-800 dark:text-emerald-300",
  covered: "bg-slate-500/20 text-slate-700 dark:text-slate-300",
};

function formatNumber(n: number | null | undefined): string {
  if (n == null) return "—";
  return n.toLocaleString(undefined, { maximumFractionDigits: 0 });
}

function formatScore(n: number | null | undefined): string {
  if (n == null) return "—";
  return n.toFixed(3);
}

function metricNumber(
  metrics: Record<string, unknown> | undefined,
  key: string,
): number | null {
  if (!metrics) return null;
  const v = metrics[key];
  return typeof v === "number" && !Number.isNaN(v) ? v : null;
}

function formatPctFraction(n: number | null | undefined): string {
  if (n == null) return "—";
  return `${(n * 100).toFixed(1)}%`;
}

const GAP_TABLE_COLS = [
  "severity",
  "underserved",
  "score",
  "geoid",
  "name",
  "population_total",
  "population",
  "priority_community",
  "nearest_stop",
  "nearest_stop_id",
] as const;

type GapTableCol = (typeof GAP_TABLE_COLS)[number];

const GAP_COL_LABELS: Record<GapTableCol, string> = {
  severity: "Severity",
  underserved: "Underserved",
  score: "Score",
  geoid: "GEOID",
  name: "Name",
  population_total: "Total Pop.",
  population: "Uncov. Pop.",
  priority_community: "Priority area",
  nearest_stop: "Nearest stop",
  nearest_stop_id: "Nearest stop ID",
};

function detectVisibleGapTableCols(
  rows: Array<{ properties?: Record<string, unknown> | null }>,
): Set<GapTableCol> {
  const visible = new Set<GapTableCol>(["severity", "underserved", "score", "geoid"]);
  for (const f of rows) {
    const p = f.properties ?? {};
    const metrics = p.metrics as Record<string, unknown> | undefined;
    if (typeof metrics?.name === "string" && metrics.name.trim()) {
      visible.add("name");
    }
    if (
      metrics?.population_count != null &&
      !Number.isNaN(Number(metrics.population_count))
    ) {
      visible.add("population_total");
    }
    if (
      p.population_uncovered != null &&
      p.population_uncovered !== "" &&
      !Number.isNaN(Number(p.population_uncovered))
    ) {
      visible.add("population");
    }
    if (
      metrics?.priority_community === true ||
      metrics?.priority_community === false
    ) {
      visible.add("priority_community");
    }
    if (
      String(p.severity ?? "") !== "covered" &&
      (metricNumber(metrics, "nearest_stop_km") != null ||
        metricNumber(metrics, "nearest_stop_m") != null)
    ) {
      visible.add("nearest_stop");
    }
    if (
      String(p.severity ?? "") !== "covered" &&
      typeof metrics?.nearest_stop_id === "string" &&
      metrics.nearest_stop_id.trim()
    ) {
      visible.add("nearest_stop_id");
    }
  }
  return visible;
}

function formatGapRunScope(run: AnalysisRun): string {
  const params = run.params as Record<string, unknown> | null;
  if (!params) return "Unknown scope";
  if (params.feed_import_id) return `Import ${String(params.feed_import_id).slice(0, 8)}`;
  const feeds = params.feed_ids;
  if (Array.isArray(feeds) && feeds.length)
    return `Feed ${String(feeds[0]).slice(0, 8)}`;
  return "Statewide";
}

function formatGapRunLabel(run: AnalysisRun): string {
  const when = new Date(run.created_at).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
  return `${formatGapRunScope(run)} · ${when} · ${run.status}`;
}

function gapPropsKey(props: Record<string, unknown> | null): string | null {
  if (!props) return null;
  if (props.id != null) return String(props.id);
  if (props.county_fips != null) return `county:${props.county_fips}`;
  if (props.geoid != null) return String(props.geoid);
  const metrics = props.metrics as Record<string, unknown> | undefined;
  if (metrics?.geoid != null) return String(metrics.geoid);
  return null;
}

function scopeFromGapFeature(
  props: Record<string, unknown> | null,
  mode: GeographyMode,
): { county_fips?: string; tract_geoid?: string; geoid?: string } | null {
  if (!props) return null;
  const metrics = props.metrics as Record<string, unknown> | undefined;
  const asStr = (v: unknown): string | null =>
    typeof v === "string" && v.trim() ? v.trim() : null;
  if (mode === "county") {
    const fips = asStr(props.county_fips) ?? asStr(metrics?.county_fips);
    return fips && fips.length === 5 ? { county_fips: fips } : null;
  }
  if (mode === "block_group") {
    const geoid = asStr(props.geoid) ?? asStr(metrics?.geoid);
    return geoid && geoid.length === 12 ? { geoid } : null;
  }
  const tract = asStr(metrics?.geoid) ?? asStr(props.geoid);
  return tract && tract.length === 11 ? { tract_geoid: tract } : null;
}

function sortFeaturesForMap(
  fc: FeatureCollection | null | undefined,
): FeatureCollection | null {
  if (!fc?.features.length) return fc ?? null;
  const features = [...fc.features].sort((a, b) => {
    const sa = String(a.properties?.severity ?? "");
    const sb = String(b.properties?.severity ?? "");
    return (SEVERITY_ORDER[sa] ?? 1) - (SEVERITY_ORDER[sb] ?? 1);
  });
  return { ...fc, features };
}

function gapFeatureScore(props: Record<string, unknown> | null | undefined): number {
  if (!props) return NaN;
  const raw = props.score ?? props.avg_score;
  const n = typeof raw === "number" ? raw : Number(raw);
  return Number.isFinite(n) ? n : NaN;
}

function filterGapFeatures(
  fc: FeatureCollection | null | undefined,
  severityFilter: Severity[],
  scoreMin: number,
  options?: { includeCovered?: boolean; applyScoreMin?: boolean },
): FeatureCollection | null {
  const includeCovered = options?.includeCovered ?? true;
  const applyScoreMin = options?.applyScoreMin ?? false;
  if (!fc) return null;
  return {
    ...fc,
    features: fc.features.filter((f) => {
      const props = (f.properties ?? {}) as Record<string, unknown>;
      const sev = String(props.severity ?? "");
      if (!includeCovered && sev === "covered") return false;
      if (severityFilter.length > 0 && sev === "covered") return false;
      if (
        severityFilter.length &&
        sev !== "covered" &&
        !severityFilter.includes(sev as Severity)
      ) {
        return false;
      }
      if (sev === "covered") return includeCovered;
      if (applyScoreMin && scoreMin > 0) {
        const score = gapFeatureScore(props);
        if ((Number.isNaN(score) ? 0 : score) < scoreMin) return false;
      }
      return true;
    }),
  };
}

const GAP_BLOCK_CLASS =
  "rounded-lg border border-surface-border bg-surface-raised";

const GAP_TABLE_HEAD_CLASS =
  "border-b border-surface-border bg-surface-base text-xs font-semibold uppercase tracking-wide text-fg-secondary dark:bg-surface-input dark:text-fg-default";

const GAP_TABLE_ROW_CLASS =
  "bg-surface-raised hover:bg-surface-input dark:bg-surface-raised dark:hover:bg-surface-input";

const GAP_TABLE_ROW_COVERED_CLASS =
  "bg-surface-base/60 hover:bg-surface-input dark:bg-surface-base dark:hover:bg-surface-input";

export function GapAnalysisView() {
  const { fips: stateFips, state } = useStateScope();
  const searchParams = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const urlCountyFips = searchParams.get("county_fips")?.trim() ?? "";
  const urlTractGeoid = searchParams.get("tract_geoid")?.trim() ?? "";
  const urlGeoid = searchParams.get("geoid")?.trim() ?? "";

  const listUrl = stateFips
    ? `${API_BASE_URL}/analyses?kind=gap&state_fips=${encodeURIComponent(stateFips)}`
    : `${API_BASE_URL}/analyses?kind=gap`;
  const { data: analyses, isLoading: analysesLoading, mutate: mutateAnalyses } = useSWR<AnalysisRun[]>(
    listUrl,
    fetcher,
  );
  const gapRuns = analyses ?? [];

  const [selectedId, setSelectedId] = useState<string | null>(null);
  const manualRunRef = useRef(false);
  const { saveFilters, setSaveFilters, ready: saveReady } = useSaveFilters(PAGE);
  const [geographyMode, setGeographyMode] = useState<GeographyMode>("tract");
  const [severityFilter, setSeverityFilter] = useState<Severity[]>([]);
  const countyFilter = urlCountyFips;
  const [scoreMinDraft, setScoreMinDraft] = useState<number>(0);
  const [scoreMinApplied, setScoreMinApplied] = useState<number>(0);
  const [scoreFilterActive, setScoreFilterActive] = useState(false);
  const [layers, setLayers] = useState<MapLayerState>({
    stops: true,
    routes: true,
    populationDensity: false,
    criticalDest: false,
    intercityHubs: false,
  });
  const [focusGeom, setFocusGeom] = useState<GeoJSON.Geometry | null>(null);
  const [selectedProps, setSelectedProps] = useState<Record<
    string,
    unknown
  > | null>(null);
  const geoInitRef = useRef<string | null>(null);
  const [countyTableOpen, setCountyTableOpen] = useState(false);
  const [tractTableOpen, setTractTableOpen] = useState(false);
  const [bgTableOpen, setBgTableOpen] = useState(false);
  const tableOpenedForScopeRef = useRef(false);
  const [scopeBannerHidden, setScopeBannerHidden] = useState(false);
  const [flyToHomeTrigger, setFlyToHomeTrigger] = useState<number | null>(null);
  const detailPanelRef = useRef<HTMLDivElement>(null);
  const mapSectionRef = useRef<HTMLElement>(null);
  const selectionSourceRef = useRef<"map" | "table">("map");
  const hadSelectionRef = useRef(false);
  const pendingInitZoomRef = useRef<{ geoid: string; mode: GeographyMode } | null>(null);

  useEffect(() => {
    manualRunRef.current = false;
  }, [pathname, stateFips]);

  useEffect(() => {
    if (!saveReady || saveFilters) return;
    void mutateAnalyses();
  }, [pathname, saveReady, saveFilters, mutateAnalyses]);

  useEffect(() => {
    if (!saveReady) return;
    if (!gapRuns.length) {
      setSelectedId(null);
      return;
    }
    if (saveFilters) {
      setSelectedId((prev) => {
        if (prev && gapRuns.some((r) => r.id === prev)) return prev;
        const stored = readSavedFilter(PAGE, `run:${stateFips}`);
        if (stored && gapRuns.some((r) => r.id === stored)) return stored;
        return pickDefaultRunId(gapRuns);
      });
      return;
    }
    if (manualRunRef.current) {
      setSelectedId((prev) =>
        prev && gapRuns.some((r) => r.id === prev) ? prev : pickDefaultRunId(gapRuns),
      );
      return;
    }
    setSelectedId(pickDefaultRunId(gapRuns));
  }, [gapRuns, saveFilters, saveReady, stateFips, pathname]);

  function handleSelectedIdChange(id: string | null) {
    manualRunRef.current = id != null;
    setSelectedId(id);
    if (saveFilters) writeSavedFilter(PAGE, `run:${stateFips}`, id);
  }

  function handleSaveFiltersChange(next: boolean) {
    setSaveFilters(next);
    writeSavedFilter(PAGE, `run:${stateFips}`, next ? selectedId : null);
  }

  useEffect(() => {
    setFocusGeom(null);
    setSelectedProps(null);
    setSeverityFilter([]);
    setScoreMinDraft(0);
    setScoreMinApplied(0);
    setScoreFilterActive(false);
  }, [selectedId, stateFips]);

  const selected = gapRuns.find((r) => r.id === selectedId) ?? null;
  const canShowGaps = selected?.status === "succeeded";

  const scopeQs = useMemo(() => {
    const qs = new URLSearchParams();
    if (urlGeoid) qs.set("geoid", urlGeoid);
    else if (urlTractGeoid) qs.set("tract_geoid", urlTractGeoid);
    else if (countyFilter.trim()) qs.set("county_fips", countyFilter.trim());
    return qs;
  }, [countyFilter, urlTractGeoid, urlGeoid]);
  const scopeActive = scopeQs.toString().length > 0;

  const summaryUrl = useMemo(() => {
    if (!selectedId || !canShowGaps) return null;
    const q = scopeQs.toString();
    return `${API_BASE_URL}/analyses/${selectedId}/summary${q ? `?${q}` : ""}`;
  }, [selectedId, canShowGaps, scopeQs]);
  const { data: summary } = useSWR<GapAnalysisSummary>(summaryUrl, fetcher);

  const fullSummaryUrl =
    selectedId && canShowGaps
      ? `${API_BASE_URL}/analyses/${selectedId}/summary`
      : null;
  const { data: fullSummary } = useSWR<GapAnalysisSummary>(
    fullSummaryUrl,
    fetcher,
  );

  const demographicsVintage =
    typeof selected?.params?.demographics_vintage === "number"
      ? selected.params.demographics_vintage
      : 2022;

  const gapsUrl = useMemo(() => {
    if (!selectedId || !canShowGaps) return null;
    const q = scopeQs.toString();
    return `${API_BASE_URL}/analyses/${selectedId}/gaps${q ? `?${q}` : ""}`;
  }, [selectedId, canShowGaps, scopeQs]);

  const countiesUrl = useMemo(() => {
    if (!selectedId || !canShowGaps) return null;
    const q = scopeQs.toString();
    return `${API_BASE_URL}/analyses/${selectedId}/gaps/counties${q ? `?${q}` : ""}`;
  }, [selectedId, canShowGaps, scopeQs]);

  const blockGroupsUrl = useMemo(() => {
    if (!selectedId || !canShowGaps) return null;
    const q = scopeQs.toString();
    return `${API_BASE_URL}/analyses/${selectedId}/gaps/block_groups${q ? `?${q}` : ""}`;
  }, [selectedId, canShowGaps, scopeQs]);

  const mapGapsUrl = useMemo(() => {
    if (!selectedId || !canShowGaps || geographyMode !== "tract") return null;
    return `${API_BASE_URL}/analyses/${selectedId}/gaps`;
  }, [selectedId, canShowGaps, geographyMode]);

  const mapCountiesUrl = useMemo(() => {
    if (!selectedId || !canShowGaps || geographyMode !== "county") return null;
    return `${API_BASE_URL}/analyses/${selectedId}/gaps/counties`;
  }, [selectedId, canShowGaps, geographyMode]);

  const mapBlockGroupsUrl = useMemo(() => {
    if (!selectedId || !canShowGaps || geographyMode !== "block_group") return null;
    return `${API_BASE_URL}/analyses/${selectedId}/gaps/block_groups`;
  }, [selectedId, canShowGaps, geographyMode]);

  const { data: gaps } = useSWR<FeatureCollection>(gapsUrl, fetcher);
  const { data: countiesFc } = useSWR<FeatureCollection>(countiesUrl, fetcher);
  const { data: blockGroups } = useSWR<FeatureCollection>(blockGroupsUrl, fetcher);

  const { data: mapGapsData } = useSWR<FeatureCollection>(mapGapsUrl, fetcher);
  const { data: mapCountiesData } = useSWR<FeatureCollection>(mapCountiesUrl, fetcher);
  const { data: mapBlockGroupsData } = useSWR<FeatureCollection>(mapBlockGroupsUrl, fetcher);

  const densityUrl =
    layers.populationDensity && stateFips
      ? `${API_BASE_URL}/census/choropleth?state_fips=${encodeURIComponent(stateFips)}&metric=population_density&vintage=${demographicsVintage}`
      : null;
  const { data: densityOverlay } = useSWR<FeatureCollection>(densityUrl, fetcher);

  const criticalDestUrl =
    layers.criticalDest && stateFips
      ? `${API_BASE_URL}/critical-infrastructure/geojson?state_fips=${encodeURIComponent(stateFips)}&limit=5000`
      : null;
  const { data: criticalDestinations } = useSWR<FeatureCollection>(
    criticalDestUrl,
    fetcher,
  );

  const filterOpts = useMemo(
    () => ({
      includeCovered: true,
      applyScoreMin: scoreFilterActive,
    }),
    [scoreFilterActive],
  );
  const scoreMinForFilter = scoreFilterActive ? scoreMinApplied : 0;

  const tableGaps = useMemo(
    () => filterGapFeatures(gaps ?? null, severityFilter, scoreMinForFilter, filterOpts),
    [gaps, severityFilter, scoreMinForFilter, filterOpts],
  );
  const tableBlockGroups = useMemo(
    () => filterGapFeatures(blockGroups ?? null, severityFilter, scoreMinForFilter, filterOpts),
    [blockGroups, severityFilter, scoreMinForFilter, filterOpts],
  );

  const filteredMapGaps = useMemo(
    () => filterGapFeatures(mapGapsData ?? null, severityFilter, scoreMinForFilter, filterOpts),
    [mapGapsData, severityFilter, scoreMinForFilter, filterOpts],
  );
  const filteredMapCounties = useMemo(
    () => filterGapFeatures(mapCountiesData ?? null, severityFilter, scoreMinForFilter, filterOpts),
    [mapCountiesData, severityFilter, scoreMinForFilter, filterOpts],
  );
  const filteredMapBlockGroups = useMemo(
    () => filterGapFeatures(mapBlockGroupsData ?? null, severityFilter, scoreMinForFilter, filterOpts),
    [mapBlockGroupsData, severityFilter, scoreMinForFilter, filterOpts],
  );

  const tractRows = tableGaps?.features ?? [];
  const bgRows = tableBlockGroups?.features ?? [];

  const visibleTractCols = useMemo(() => {
    const detected = detectVisibleGapTableCols(
      tractRows as Array<{ properties?: Record<string, unknown> | null }>,
    );
    return GAP_TABLE_COLS.filter((c) => detected.has(c));
  }, [tractRows]);

  const visibleBgCols = useMemo(() => {
    const detected = detectVisibleGapTableCols(
      bgRows as Array<{ properties?: Record<string, unknown> | null }>,
    );
    return GAP_TABLE_COLS.filter((c) => detected.has(c));
  }, [bgRows]);

  function toggleSeverity(s: Severity) {
    setSeverityFilter((prev) =>
      prev.includes(s) ? prev.filter((x) => x !== s) : [...prev, s],
    );
  }

  const counties = summary?.counties ?? [];
  const countyOptions = fullSummary?.counties ?? counties;

  const scopeBanner = useMemo<{
    geoLevel: "county" | "tract" | "block group";
    label: string;
    code: string | null;
  } | null>(() => {
    if (!scopeActive) return null;
    if (urlGeoid)
      return { geoLevel: "block group", label: urlGeoid, code: null };
    if (urlTractGeoid)
      return { geoLevel: "tract", label: urlTractGeoid, code: null };
    const fips = countyFilter.trim();
    const named = countyOptions.find((c) => c.county_fips === fips)?.county_name;
    return {
      geoLevel: "county",
      label: named ? `${named} County` : fips,
      code: named ? fips : null,
    };
  }, [scopeActive, urlGeoid, urlTractGeoid, countyFilter, countyOptions]);

  const applyScope = useCallback(
    (next: { county_fips?: string; tract_geoid?: string; geoid?: string }) => {
      const params = new URLSearchParams(searchParams.toString());
      params.delete("county_fips");
      params.delete("tract_geoid");
      params.delete("geoid");
      if (next.geoid) params.set("geoid", next.geoid);
      else if (next.tract_geoid) params.set("tract_geoid", next.tract_geoid);
      else if (next.county_fips) params.set("county_fips", next.county_fips);
      const q = params.toString();
      router.replace((q ? `${pathname}?${q}` : pathname) as Route, {
        scroll: false,
      });
      if (!stateFips) return;
      if (next.geoid) {
        writeGeoSelection(stateFips, {
          geoMode: "block_group",
          countyFips: next.geoid.slice(0, 5),
          tractGeoid: next.geoid.slice(0, 11),
          blockGroupGeoid: next.geoid,
          label: `Block group ${next.geoid}`,
        });
      } else if (next.tract_geoid) {
        writeGeoSelection(stateFips, {
          geoMode: "tract",
          countyFips: next.tract_geoid.slice(0, 5),
          tractGeoid: next.tract_geoid,
          label: `Tract ${next.tract_geoid}`,
        });
      } else if (next.county_fips) {
        const name =
          countyOptions.find((c) => c.county_fips === next.county_fips)
            ?.county_name ?? null;
        writeGeoSelection(stateFips, {
          geoMode: "county",
          countyFips: next.county_fips,
          tractGeoid: null,
          label: name,
        });
      } else {
        writeGeoSelection(stateFips, {
          geoMode: "county",
          countyFips: null,
          tractGeoid: null,
          label: null,
        });
      }
    },
    [router, pathname, searchParams, stateFips, countyOptions],
  );
  useEffect(() => {
    if (!scopeActive) setScopeBannerHidden(false);
  }, [scopeActive]);

  const clearScope = useCallback(() => {
    setScopeBannerHidden(true);
    applyScope({});
    setSelectedProps(null);
    setFocusGeom(null);
    setGeographyMode("tract");
    clearGeoSelection(stateFips);
  }, [applyScope, stateFips]);

  useEffect(() => {
    if (!stateFips || geoInitRef.current === stateFips) return;
    geoInitRef.current = stateFips;
    if (scopeActive) return;
    const stored = readGeoSelection(stateFips);
    if (!stored) return;
    if (stored.geoMode === "block_group" && stored.blockGroupGeoid) {
      setGeographyMode("block_group");
      applyScope({ geoid: stored.blockGroupGeoid });
      pendingInitZoomRef.current = { geoid: stored.blockGroupGeoid, mode: "block_group" };
    } else if (stored.tractGeoid) {
      setGeographyMode("tract");
      applyScope({ tract_geoid: stored.tractGeoid });
      pendingInitZoomRef.current = { geoid: stored.tractGeoid, mode: "tract" };
    } else if (stored.countyFips) {
      setGeographyMode("county");
      applyScope({ county_fips: stored.countyFips });
      pendingInitZoomRef.current = { geoid: stored.countyFips, mode: "county" };
    }
  }, [stateFips, scopeActive, applyScope]);

  useEffect(() => {
    const pending = pendingInitZoomRef.current;
    if (!pending) return;
    let geom: GeoJSON.Geometry | null = null;
    let props: Record<string, unknown> | null = null;
    if (pending.mode === "county") {
      const f = mapCountiesData?.features.find(
        (feat) => String(feat.properties?.county_fips) === pending.geoid,
      );
      geom = f?.geometry ?? null;
      props = (f?.properties as Record<string, unknown>) ?? null;
    } else if (pending.mode === "tract") {
      const f = mapGapsData?.features.find((feat) => {
        const metrics = feat.properties?.metrics as Record<string, unknown> | undefined;
        return String(metrics?.geoid ?? feat.properties?.geoid ?? "") === pending.geoid;
      });
      geom = f?.geometry ?? null;
      props = (f?.properties as Record<string, unknown>) ?? null;
    } else if (pending.mode === "block_group") {
      const f = mapBlockGroupsData?.features.find((feat) => {
        const metrics = feat.properties?.metrics as Record<string, unknown> | undefined;
        return String(metrics?.geoid ?? feat.properties?.geoid ?? "") === pending.geoid;
      });
      geom = f?.geometry ?? null;
      props = (f?.properties as Record<string, unknown>) ?? null;
    }
    if (!geom || !props) return;
    pendingInitZoomRef.current = null;
    setFocusGeom(geom);
    setSelectedProps(props);
  }, [mapGapsData, mapCountiesData, mapBlockGroupsData]);

  const summaryCountyIndex = useMemo(() => {
    const idx: Record<string, (typeof counties)[0]> = {};
    for (const c of counties) idx[c.county_fips] = c;
    return idx;
  }, [counties]);

  const filteredCountyRows = useMemo(() => {
    const features = countiesFc?.features ?? [];
    if (!features.length) return [];
    return features
      .map((f) => {
        const fips = String(f.properties?.county_fips ?? "");
        const enriched = summaryCountyIndex[fips];
        return {
          county_fips: fips,
          county_name: enriched?.county_name ?? null,
          gap_count: enriched?.gap_count ?? 0,
          population_uncovered: enriched?.population_uncovered ?? 0,
          avg_score: enriched?.avg_score ?? null,
          population: enriched?.population ?? null,
          average_health_burden: enriched?.average_health_burden ?? null,
          average_composite_need: enriched?.average_composite_need ?? null,
          average_jobs_reachable_share: enriched?.average_jobs_reachable_share ?? null,
          _feature: f,
        };
      })
      .filter((c) => {
        const filtered = filterGapFeatures(
          { type: "FeatureCollection", features: [c._feature] },
          severityFilter,
          scoreMinForFilter,
          filterOpts,
        );
        return (filtered?.features.length ?? 0) > 0;
      });
  }, [countiesFc, summaryCountyIndex, severityFilter, scoreMinForFilter, filterOpts]);
  const countyCount = summary?.county_count ?? countiesFc?.features.length ?? 0;
  const weights = summary?.weights ?? null;

  const countySev = useMemo(() => {
    const features = countiesFc?.features ?? [];
    if (!features.length) return undefined;
    const bySev: Record<string, number> = {};
    for (const f of features) {
      const sev = String(f.properties?.severity ?? "other");
      bySev[sev] = (bySev[sev] ?? 0) + 1;
    }
    return bySev;
  }, [countiesFc]);

  const mapOverlayRaw = useMemo(() => {
    if (!canShowGaps) return null;
    if (geographyMode === "tract") return filteredMapGaps ?? null;
    if (geographyMode === "county") return filteredMapCounties ?? null;
    return null;
  }, [canShowGaps, geographyMode, filteredMapGaps, filteredMapCounties]);

  const mapOverlay = useMemo(
    () => sortFeaturesForMap(mapOverlayRaw),
    [mapOverlayRaw],
  );

  const blockGroupOverlayRaw =
    geographyMode === "block_group" && canShowGaps
      ? filteredMapBlockGroups ?? null
      : null;
  const blockGroupOverlay = useMemo(
    () => sortFeaturesForMap(blockGroupOverlayRaw),
    [blockGroupOverlayRaw],
  );


  const selectedGapKey = gapPropsKey(selectedProps);

  const handleGapSelect = useCallback(
    (payload: GapFeatureSelectPayload) => {
      const key = gapPropsKey(payload.properties);
      if (key && key === selectedGapKey) {
        setSelectedProps(null);
        setFocusGeom(null);
        if (scopeActive) clearScope();
        return;
      }
      selectionSourceRef.current = "map";
      setSelectedProps(payload.properties);
      setFocusGeom(payload.geometry);
      const scope = scopeFromGapFeature(payload.properties, geographyMode);
      if (scope) applyScope(scope);
    },
    [selectedGapKey, geographyMode, applyScope, clearScope, scopeActive],
  );

  const clearGapSelection = useCallback(() => {
    setSelectedProps(null);
    setFocusGeom(null);
  }, []);

  const scrollToMap = useCallback(() => {
    mapSectionRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, []);

  const flyHome = useCallback(() => {
    setFlyToHomeTrigger((n) => (n ?? 0) + 1);
  }, []);

  useEffect(() => {
    if (!scopeActive) {
      tableOpenedForScopeRef.current = false;
      return;
    }
    if (tableOpenedForScopeRef.current) return;
    tableOpenedForScopeRef.current = true;
    setCountyTableOpen(true);
    setTractTableOpen(true);
    setBgTableOpen(true);
  }, [scopeActive]);

  useEffect(() => {
    if (selectedProps) {
      hadSelectionRef.current = true;
      setCountyTableOpen(true);
      setTractTableOpen(true);
      setBgTableOpen(true);
      if (selectionSourceRef.current === "map") {
        const t = setTimeout(() => {
          detailPanelRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
          setTimeout(() => {
            document
              .querySelector("[data-focused-row='true']")
              ?.scrollIntoView({ behavior: "smooth", block: "nearest" });
          }, 120);
        }, 180);
        return () => clearTimeout(t);
      }
    } else if (hadSelectionRef.current) {
      flyHome();
      setCountyTableOpen(false);
      setTractTableOpen(false);
      setBgTableOpen(false);
    }
  }, [selectedProps, flyHome]);

  function renderGapRows(
    rowList: typeof tractRows,
    visibleCols: typeof visibleTractCols,
    rowGeoType: "tract" | "block_group" = "tract",
  ) {
    if (rowList.length === 0) {
      return (
        <div className="text-sm text-fg-muted">
          <p>
            {scopeActive
              ? "No gap geometries in the selected geography."
              : "No gap geometries match the current filters."}
          </p>
        </div>
      );
    }
    return (
      <div className="overflow-x-auto rounded-lg border border-surface-border bg-white dark:bg-surface-raised">
        <table className="w-full min-w-[640px] text-left text-sm">
          <thead className={GAP_TABLE_HEAD_CLASS}>
            <tr>
              {visibleCols.map((col) => (
                <th
                  key={col}
                  className={`px-3 py-2 ${col === "population" || col === "population_total" ? "text-right" : ""}`}
                >
                  {GAP_COL_LABELS[col]}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-surface-border">
            {rowList.map((f) => {
              const p = f.properties ?? {};
              const metrics = (p.metrics as Record<string, unknown> | undefined) ?? undefined;
              const geoid =
                (typeof p.geoid === "string" ? p.geoid : null) ??
                (metrics && typeof metrics.geoid === "string" ? metrics.geoid : null);
              const tractName =
                metrics && typeof metrics.name === "string" ? metrics.name : null;
              const nearestKm =
                metrics && typeof metrics.nearest_stop_km === "number"
                  ? metrics.nearest_stop_km : null;
              const nearestM =
                metrics && typeof metrics.nearest_stop_m === "number"
                  ? metrics.nearest_stop_m : null;
              const nearestStopId =
                metrics && typeof metrics.nearest_stop_id === "string"
                  ? metrics.nearest_stop_id : null;
              const severity = String(p.severity ?? "—");
              const isCovered = severity === "covered";
              const priorityCommunity =
                metrics?.priority_community === true ? "Yes"
                  : metrics?.priority_community === false ? "No" : "—";
              const isFocused =
                (rowGeoType === "tract" && !!urlTractGeoid && geoid === urlTractGeoid) ||
                (rowGeoType === "block_group" && !!urlGeoid && geoid === urlGeoid) ||
                (focusGeom != null && f.geometry === focusGeom);
              return (
                <tr
                  key={String(p.id ?? geoid)}
                  data-focused-row={isFocused ? "true" : undefined}
                  className={`cursor-pointer ${
                    isFocused
                      ? "bg-emerald-50 dark:bg-emerald-900/20"
                      : isCovered ? GAP_TABLE_ROW_COVERED_CLASS : GAP_TABLE_ROW_CLASS
                  }`}
                  onClick={() => {
                    const deselecting = selectedProps === p;
                    if (deselecting) {
                      setFocusGeom(null);
                      setSelectedProps(null);
                      scrollToMap();
                    } else {
                      selectionSourceRef.current = "table";
                      setFocusGeom(f.geometry);
                      setSelectedProps(p as Record<string, unknown>);
                      scrollToMap();
                      if (rowGeoType === "tract" && geoid && geoid.length === 11) {
                        if (geographyMode !== "tract") setGeographyMode("tract");
                        applyScope({ tract_geoid: geoid });
                      } else if (rowGeoType === "block_group" && geoid && geoid.length === 12) {
                        if (geographyMode !== "block_group") setGeographyMode("block_group");
                        applyScope({ geoid });
                      }
                    }
                  }}
                >
                  {visibleCols.map((col) => {
                    const alignRight = col === "population" || col === "population_total";
                    const cellClass = `px-3 py-2${
                      alignRight ? " text-right font-mono tabular-nums text-fg-muted"
                        : col === "name" ? " max-w-[10rem] text-xs text-fg-secondary"
                        : col === "severity" ? "" : " font-mono text-fg-muted"
                    }`;
                    let content: ReactNode = "—";
                    if (col === "severity") {
                      content = (
                        <span className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${SEVERITY_BADGE[severity] ?? "bg-surface-border text-fg-muted"}`}>
                          {severity}
                        </span>
                      );
                    } else if (col === "underserved") {
                      content = underservedLabel(severity);
                    } else if (col === "score") {
                      content = isCovered ? "—" : p.score != null ? Number(p.score).toFixed(3) : "—";
                    } else if (col === "geoid") {
                      content = geoid ?? "—";
                    } else if (col === "name") {
                      content = tractName ?? "—";
                    } else if (col === "population_total") {
                      content = formatPopulation(
                        metrics?.population_count != null
                          ? Number(metrics.population_count)
                          : null,
                      );
                    } else if (col === "population") {
                      const uncovVal = p.population_uncovered != null ? Number(p.population_uncovered) : null;
                      const showUncov = !!uncovVal && uncovVal > 0 && (!isCovered || rowGeoType === "tract");
                      content = showUncov ? formatNumber(uncovVal) : "—";
                    } else if (col === "priority_community") {
                      content = priorityCommunity;
                    } else if (col === "nearest_stop") {
                      content = isCovered ? "—" : formatNearestStopDistance(nearestM, nearestKm);
                    } else if (col === "nearest_stop_id") {
                      content = isCovered ? "—" : nearestStopId ?? "—";
                    }
                    return <td key={col} className={cellClass}>{content}</td>;
                  })}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    );
  }

  return (
    <>
      <header className="mb-6 flex flex-wrap items-end justify-between gap-3">
        <h1 className="text-3xl font-semibold tracking-tight text-fg-display">
          Gap analysis
        </h1>
        <div className="text-xs text-fg-muted">
          {state?.name ?? "Selected state"} · {gapRuns.length} run
          {gapRuns.length === 1 ? "" : "s"}
        </div>
      </header>

      <div className="space-y-5">
        {/* MAP */}
        <section ref={mapSectionRef} className="relative">
          <TransitMap
            overlay={mapOverlay}
            blockGroupOverlay={blockGroupOverlay}
            focusGeom={focusGeom}
            onGapSelect={handleGapSelect}
            selectedGapKey={selectedGapKey}
            showRoutes={layers.routes}
            showStops={layers.stops}
            intercityRoutesOnly={layers.intercityHubs && !layers.routes}
            densityOverlay={layers.populationDensity ? densityOverlay ?? null : null}
            criticalInfrastructure={
              layers.criticalDest ? criticalDestinations ?? null : null
            }
            flyToHomeTrigger={flyToHomeTrigger}
            hideTransitToggles
          />
          <MapLayerControls layers={layers} onChange={setLayers} />
        </section>

        {/* GEO SELECTION BANNER — under map, above detail panel */}
        {!scopeBannerHidden && scopeBanner ? (
          <GapGeoSelectionBanner
            geoLevel={scopeBanner.geoLevel}
            label={scopeBanner.label}
            code={scopeBanner.code}
            onClear={clearScope}
          />
        ) : null}

        {/* SELECTED DETAIL PANEL — scroll target when a feature is selected */}
        <div ref={detailPanelRef}>
          {geographyMode === "tract" && selectedProps ? (
            <TractDetailPanel
              geoid={String(
                selectedProps.metrics &&
                  typeof selectedProps.metrics === "object" &&
                  (selectedProps.metrics as Record<string, unknown>).geoid
                  ? (selectedProps.metrics as Record<string, unknown>).geoid
                  : selectedProps.id ?? "",
              )}
              stateFips={stateFips}
              analysisRunId={selectedId ?? undefined}
              demographicsVintage={demographicsVintage}
              gapProperties={selectedProps}
              onClear={clearGapSelection}
            />
          ) : selectedProps ? (
            <GapDetailPanel
              properties={selectedProps}
              geographyLabel={
                geographyMode === "county"
                  ? "County"
                  : geographyMode === "block_group"
                    ? "Block group"
                    : "Tract"
              }
              demographicsVintage={demographicsVintage}
              censusGeoType={
                geographyMode === "block_group" ? "block group" : "tract"
              }
              stateFips={stateFips}
              onClear={clearGapSelection}
            />
          ) : null}
        </div>

        {/* FILTERS */}
        <CollapsibleSection
          title="Filters"
          defaultOpen={false}
          className="bg-white shadow-sm dark:bg-surface-raised"
        >
          <div className="space-y-4">
            <div className="flex justify-end">
              <SaveFiltersToggle
                checked={saveFilters}
                onChange={handleSaveFiltersChange}
              />
            </div>
            <div className={`${GAP_BLOCK_CLASS} p-4`}>
              <label className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
                Analysis run
              </label>
              {analysesLoading ? (
                <p className="mt-2 text-xs text-fg-muted">Loading runs…</p>
              ) : gapRuns.length === 0 ? (
                <p className="mt-2 text-xs text-fg-muted">No gap runs yet.</p>
              ) : (
                <select
                  value={selectedId ?? ""}
                  onChange={(e) => handleSelectedIdChange(e.target.value || null)}
                  className="mt-2 w-full rounded-md border border-surface-border bg-white px-2 py-1.5 text-sm text-fg dark:bg-surface-input"
                >
                  {gapRuns.map((r) => (
                    <option key={r.id} value={r.id}>
                      {formatGapRunLabel(r)}
                    </option>
                  ))}
                </select>
              )}
            </div>

            <div className={`${GAP_BLOCK_CLASS} space-y-4 p-4`}>
              <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
                <div>
                  <p className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">Gap severity</p>
                  <div className="mt-2 flex flex-wrap gap-1.5">
                    {SEVERITY_OPTIONS.map((s) => {
                      const active = severityFilter.includes(s);
                      return (
                        <button
                          key={s}
                          type="button"
                          onClick={() => toggleSeverity(s)}
                          className={`rounded-full border px-2.5 py-1 text-[11px] font-medium uppercase tracking-wide transition-colors ${
                            active
                              ? `${SEVERITY_BADGE[s]} border-transparent`
                              : "border-surface-border bg-white text-fg-muted hover:text-fg-soft dark:bg-surface-input"
                          }`}
                        >
                          {s}
                        </button>
                      );
                    })}
                  </div>
                </div>
                <div>
                  <p className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">Map geography</p>
                  <div className="mt-2 flex flex-wrap gap-1.5">
                    {(
                      [["county", "County"], ["tract", "Tract"], ["block_group", "Block group"]] as const
                    ).map(([mode, label]) => (
                      <button
                        key={mode}
                        type="button"
                        onClick={() => setGeographyMode(mode)}
                        className={`rounded-full border px-2.5 py-1 text-[11px] font-medium transition-colors ${
                          geographyMode === mode
                            ? "border-emerald-600 bg-emerald-600 text-white shadow-sm"
                            : "border-surface-border bg-white text-fg-muted hover:text-fg-soft dark:bg-surface-input"
                        }`}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                </div>
                <div>
                  <p className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
                    Min score{scoreFilterActive ? `: ≥ ${scoreMinApplied.toFixed(2)} (active)` : `: ${scoreMinDraft.toFixed(2)} (not applied)`}
                  </p>
                  <input
                    type="range" min={0} max={1} step={0.05} value={scoreMinDraft}
                    onChange={(e) => setScoreMinDraft(parseFloat(e.target.value))}
                    className="mt-2 w-full"
                  />
                  <div className="mt-2 flex flex-wrap gap-1.5">
                    <button
                      type="button"
                      onClick={() => { setScoreMinApplied(scoreMinDraft); setScoreFilterActive(true); }}
                      className="rounded-full border border-emerald-600 bg-emerald-600 px-2.5 py-1 text-[11px] font-medium text-white shadow-sm hover:bg-emerald-700"
                    >
                      Apply min score
                    </button>
                    {scoreFilterActive ? (
                      <button
                        type="button"
                        onClick={() => { setScoreFilterActive(false); setScoreMinApplied(0); setScoreMinDraft(0); }}
                        className="rounded-full border border-surface-border bg-white px-2.5 py-1 text-[11px] font-medium text-fg-muted hover:text-fg-soft dark:bg-surface-input"
                      >
                        Clear
                      </button>
                    ) : null}
                  </div>
                </div>
              </div>
            </div>
          </div>
        </CollapsibleSection>

        {/* INFO */}
        <CollapsibleSection
          title="Info"
          defaultOpen={true}
          className="bg-white shadow-sm dark:bg-surface-raised"
        >
          <div className="space-y-4">
            {selected ? (
              <GapRunContextCard
                run={selected}
                summary={summary}
                stateName={state?.name}
                weights={weights}
                countyCount={countyCount}
                countySev={countySev}
              />
            ) : null}
          </div>
        </CollapsibleSection>

        {/* COUNTY TABLE */}
        <CollapsibleSection
          title={`Counties (${filteredCountyRows.length})`}
          open={countyTableOpen}
          onOpenChange={setCountyTableOpen}
          className="bg-white shadow-sm dark:bg-surface-raised"
        >
          {!selectedId ? (
            <p className="text-sm text-fg-muted">Pick a gap run in Filters.</p>
          ) : !canShowGaps ? (
            <p className="text-sm text-fg-muted">
              Waiting for analysis run <strong className="text-fg-soft">succeeded</strong>.
            </p>
          ) : filteredCountyRows.length ? (
            <div className="overflow-x-auto rounded-lg border border-surface-border bg-white dark:bg-surface-raised">
              <table className="w-full min-w-[900px] text-left text-sm">
                <thead className={GAP_TABLE_HEAD_CLASS}>
                  <tr>
                    <th className="px-3 py-2">Severity</th>
                    <th className="px-3 py-2">Underserved</th>
                    <th className="px-3 py-2">County</th>
                    <th className="px-3 py-2">Gap count</th>
                    <th className="px-3 py-2">Uncovered Pop.</th>
                    <th className="px-3 py-2">Total Pop.</th>
                    <th className="px-3 py-2">Avg score</th>
                    <th className="px-3 py-2">Composite need</th>
                    <th className="px-3 py-2">Health burden</th>
                    <th className="px-3 py-2">Jobs reachable</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-surface-border">
                  {filteredCountyRows.map((c) => {
                    const countyFeature = c._feature;
                    const sevRaw = String(countyFeature?.properties?.severity ?? "");
                    const sev = sevRaw as Severity;
                    const isCoveredCounty = sevRaw === "covered";
                    const isFocused =
                      (!!urlCountyFips && c.county_fips === urlCountyFips) ||
                      (focusGeom != null && countyFeature?.geometry === focusGeom);
                    return (
                      <tr
                        key={c.county_fips}
                        data-focused-row={isFocused ? "true" : undefined}
                        className={`cursor-pointer ${
                          isFocused
                            ? "bg-emerald-50 dark:bg-emerald-900/20"
                            : isCoveredCounty
                              ? GAP_TABLE_ROW_COVERED_CLASS
                              : GAP_TABLE_ROW_CLASS
                        }`}
                        onClick={() => {
                          const deselecting = isFocused;
                          if (deselecting) {
                            clearScope();
                            scrollToMap();
                          } else {
                            selectionSourceRef.current = "table";
                            if (geographyMode !== "county") setGeographyMode("county");
                            applyScope({ county_fips: c.county_fips });
                            if (countyFeature?.geometry) {
                              setFocusGeom(countyFeature.geometry);
                              setSelectedProps({
                                ...(countyFeature.properties as Record<string, unknown>),
                                ...c,
                                county_fips: c.county_fips,
                              });
                            }
                            scrollToMap();
                          }
                        }}
                      >
                        <td className="px-3 py-2">
                          {sev && SEVERITY_BADGE[sev] ? (
                            <span className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${SEVERITY_BADGE[sev]}`}>
                              {sev}
                            </span>
                          ) : "—"}
                        </td>
                        <td className="px-3 py-2">{underservedLabel(sev)}</td>
                        <td className="px-3 py-2 font-mono">{c.county_name ?? c.county_fips}</td>
                        <td className="px-3 py-2 tabular-nums">{isCoveredCounty ? "—" : c.gap_count}</td>
                        <td className="px-3 py-2 tabular-nums">{(isCoveredCounty && !c.population_uncovered) ? "—" : formatNumber(c.population_uncovered)}</td>
                        <td className="px-3 py-2 tabular-nums text-fg-muted">
                          {formatPopulation((c as Record<string, unknown>).population as number | null | undefined)}
                        </td>
                        <td className="px-3 py-2 font-mono">{formatScore(c.avg_score)}</td>
                        <td className="px-3 py-2 font-mono">{formatScore(c.average_composite_need)}</td>
                        <td className="px-3 py-2 font-mono">{formatScore(c.average_health_burden)}</td>
                        <td className="px-3 py-2 font-mono">
                          {c.average_jobs_reachable_share != null
                            ? formatPctFraction(c.average_jobs_reachable_share)
                            : "—"}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="text-sm text-fg-muted">No county aggregates yet.</p>
          )}
        </CollapsibleSection>

        {/* TRACT GAPS TABLE */}
        <CollapsibleSection
          title={`Tracts (${tractRows.length})`}
          open={tractTableOpen}
          onOpenChange={setTractTableOpen}
          className="bg-white shadow-sm dark:bg-surface-raised"
        >
          {!selectedId ? (
            <p className="text-sm text-fg-muted">Pick a gap run in Filters.</p>
          ) : !canShowGaps ? (
            <p className="text-sm text-fg-muted">
              Waiting for analysis run <strong className="text-fg-soft">succeeded</strong>.
            </p>
          ) : renderGapRows(tractRows, visibleTractCols, "tract")}
        </CollapsibleSection>

        {/* BLOCK GROUPS TABLE */}
        <CollapsibleSection
          title={`Block groups (${bgRows.length})`}
          open={bgTableOpen}
          onOpenChange={setBgTableOpen}
          className="bg-white shadow-sm dark:bg-surface-raised"
        >
          {!selectedId ? (
            <p className="text-sm text-fg-muted">Pick a gap run in Filters.</p>
          ) : !canShowGaps ? (
            <p className="text-sm text-fg-muted">
              Waiting for analysis run <strong className="text-fg-soft">succeeded</strong>.
            </p>
          ) : renderGapRows(bgRows, visibleBgCols, "block_group")}
        </CollapsibleSection>
      </div>
    </>
  );
}
