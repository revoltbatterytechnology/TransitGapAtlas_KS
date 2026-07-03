"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import useSWR from "swr";
import type L from "leaflet";
import { AccessibilityFindingDetailPanel } from "@/components/AccessibilityFindingDetailPanel";
import { GapGeoSelectionBanner } from "@/components/GapGeoSelectionBanner";
import {
  TransitMap,
  type DestinationPointSelectPayload,
  type GapFeatureSelectPayload,
} from "@/components/MapClient";
import {
  API_BASE_URL,
  fetchAccessibilityGeojson,
  fetchAccessibilityRuns,
  fetchInsightRunScores,
  fetchRankingsGeojson,
  insightRunsApiUrl,
  swrFetcher,
  type FeatureCollection,
  type InsightRunSummary,
} from "@/lib/api";
import {
  buildCorridorReachability,
  lookupDestinationReachability,
} from "@/lib/corridorReachability";
import { useStateScope } from "@/lib/useStateScope";
import { MapLayerControls, type MapLayerState } from "@/components/MapLayerControls";

type MapLayer = "mobility" | "jobs" | "accessibility" | "corridor";
export type AccessibilityMetric =
  | "jobs_reachable"
  | "jobs_reachable_share"
  | "transit_connectivity_score"
  | "connectivity_score"
  | "median_travel_time_min"
  | "transit_travel_time_min"
  | "walking_travel_time_min";

export const ACCESSIBILITY_METRIC_OPTIONS: { id: AccessibilityMetric; label: string }[] = [
  { id: "transit_connectivity_score", label: "Accessibility score" },
  { id: "connectivity_score", label: "Category connectivity" },
];

export const PLANNING_TYPES_EXPORT = [
  "university",
  "government",
  "city",
  "health_social",
] as const;

const PLANNING_TYPE_LABELS: Record<string, string> = {
  university: "Universities",
  government: "Government",
  city: "Cities",
  health_social: "Health & social",
};
export const CRITICAL_TYPES_EXPORT = [
  "hospital",
  "police",
  "fire_station",
  "ambulance_station",
] as const;


const LAYER_OPTIONS: { id: MapLayer; label: string }[] = [
  { id: "accessibility", label: "Accessibility" },
  { id: "corridor", label: "Corridor & POIs" },
];

function gapPropsKey(props: Record<string, unknown> | null): string | null {
  if (!props) return null;
  if (props.id != null) return String(props.id);
  if (props.geoid != null) return String(props.geoid);
  const metrics = props.metrics as Record<string, unknown> | undefined;
  if (metrics?.geoid != null) return String(metrics.geoid);
  if (props.county_fips != null) return `county:${props.county_fips}`;
  return null;
}

function metricValue(props: Record<string, unknown> | undefined): number | null {
  if (!props) return null;
  const raw =
    props.score ??
    props.average_health_burden ??
    props.average_composite_need ??
    props.average_jobs_reachable_share ??
    props.metric_value;
  const n = typeof raw === "number" ? raw : Number(raw);
  return Number.isFinite(n) ? n : null;
}

function choroplethStyle(feature: GeoJSON.Feature): L.PathOptions {
  const value = metricValue(feature.properties as Record<string, unknown>);
  const normalized =
    value == null ? 0 : Math.min(1, Math.max(0, value <= 1 ? value : value / 100));
  return {
    color: "#c2410c",
    weight: 0.8,
    opacity: 0.85,
    fillColor: normalized > 0.65 ? "#b91c1c" : normalized > 0.35 ? "#ea580c" : "#fdba74",
    fillOpacity: 0.18 + normalized * 0.55,
  };
}

function accessibilityMetricFromProps(
  props: Record<string, unknown> | undefined,
  metric: AccessibilityMetric,
): number | null {
  if (!props) return null;
  const raw = props[metric];
  if (
    raw == null
    && (metric === "transit_connectivity_score" || metric === "connectivity_score")
  ) {
    return 0;
  }
  const n = typeof raw === "number" ? raw : Number(raw);
  return Number.isFinite(n) ? n : null;
}

function countyRankingsMetric(metric: AccessibilityMetric): string {
  if (metric === "transit_connectivity_score") return "transit_connectivity_score";
  if (metric === "connectivity_score") return "connectivity_score";
  return "jobs_reachable_share";
}

function maxMetricFromFeatures(
  features: FeatureCollection["features"] | undefined,
  metric: AccessibilityMetric,
): number | null {
  if (!features?.length) return null;
  let max = 0;
  let any = false;
  for (const feature of features) {
    const value = accessibilityMetricFromProps(
      feature.properties as Record<string, unknown>,
      metric,
    );
    if (value != null && value > max) {
      max = value;
      any = true;
    }
  }
  return any && max > 0 ? max : null;
}

function accessibilityFindingsStyle(
  metric: AccessibilityMetric,
  scale?: { jobsShareMax?: number | null; jobsCountMax?: number | null },
) {
  return (feature: GeoJSON.Feature): L.PathOptions => {
    const value = accessibilityMetricFromProps(
      feature.properties as Record<string, unknown>,
      metric,
    );
    let normalized = 0;
    if (value != null) {
      if (metric === "jobs_reachable_share") {
        const denom = scale?.jobsShareMax ?? 1;
        normalized = Math.min(1, Math.max(0, value / denom));
      } else if (metric === "jobs_reachable") {
        const denom = scale?.jobsCountMax ?? 1;
        normalized = Math.min(1, Math.max(0, value / denom));
      } else if (
        metric === "connectivity_score" ||
        metric === "transit_connectivity_score"
      ) {
        normalized = Math.min(1, Math.max(0, value / 100));
      } else if (metric === "transit_travel_time_min") {
        normalized = value === 0 ? 1 : Math.min(1, Math.max(0, 1 - value / 90));
      } else {
        normalized = Math.min(1, Math.max(0, 1 - value / 60));
      }
    }
   const isJobsMetric =
      metric === "jobs_reachable_share" || metric === "jobs_reachable";
    const shaped = isJobsMetric ? Math.sqrt(normalized) : normalized;
    return {
      color: "#1d4ed8",
      weight: 0.6,
      opacity: 0.9,
      fillColor:
        shaped > 0.8
          ? "#1e3a8a"
          : shaped > 0.6
            ? "#1d4ed8"
            : shaped > 0.4
              ? "#3b82f6"
              : shaped > 0.2
                ? "#60a5fa"
                : "#bfdbfe",
      fillOpacity: 0.2 + shaped * 0.7,
    };
  };
}

function formatAccessibilityMetricValue(
  metric: AccessibilityMetric,
  value: number | null,
): string {
  if (value == null) return "—";
  if (metric === "jobs_reachable") {
    return value.toLocaleString(undefined, { maximumFractionDigits: 0 });
  }
  if (metric === "jobs_reachable_share") {
    const pct = (value <= 1 ? value * 100 : value) * 10;
    return `${pct.toFixed(pct > 0 && pct < 10 ? 2 : 1)}%`;
  }
  if (metric === "connectivity_score") {
    return (value).toFixed(2);
  }
  if (metric === "transit_connectivity_score") {
    return `${value.toFixed(1)}%`;
  }
  if (metric === "transit_travel_time_min") {
    return value === 0 ? "no transit" : `${value.toFixed(1)} min`;
  }
  return `${value.toFixed(1)} min`;
}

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

function computeGeomBbox(geom: GeoJSON.Geometry | null): [number, number, number, number] | null {
  if (!geom) return null;
  const coords: number[][] = [];
  function collect(g: GeoJSON.Geometry) {
    if (g.type === "Point") { coords.push(g.coordinates as number[]); return; }
    if (g.type === "Polygon") g.coordinates.flat().forEach(c => coords.push(c as number[]));
    else if (g.type === "MultiPolygon") (g.coordinates as number[][][][]).flat(2).forEach(c => coords.push(c));
  }
  collect(geom);
  if (!coords.length) return null;
  const lons = coords.map(c => c[0]);
  const lats = coords.map(c => c[1]);
  return [Math.min(...lons), Math.min(...lats), Math.max(...lons), Math.max(...lats)];
}

function filterPoisByBbox(
  fc: FeatureCollection | null | undefined,
  bbox: [number, number, number, number] | null,
  pad = 0.15,
): FeatureCollection | null {
  if (!fc) return null;
  if (!bbox) return fc;
  const [minLon, minLat, maxLon, maxLat] = bbox;
  return {
    type: "FeatureCollection",
    features: fc.features.filter(f => {
      const g = f.geometry;
      if (!g || g.type !== "Point") return true;
      const [lon, lat] = g.coordinates as number[];
      return lon >= minLon - pad && lon <= maxLon + pad && lat >= minLat - pad && lat <= maxLat + pad;
    }),
  } as FeatureCollection;
}

function layerSwitcherClass(active: boolean): string {
  return `rounded-full border px-2.5 py-1 text-[10px] font-medium transition-colors ${
    active
      ? "border-emerald-600 bg-emerald-600 text-white"
      : "border-surface-border bg-white text-fg-muted hover:text-fg-soft dark:bg-surface-input"
  }`;
}

function featureGeoidString(
  props: Record<string, unknown> | undefined | null,
): string {
  if (!props) return "";
  const g = props.geoid;
  return typeof g === "string" ? g : g == null ? "" : String(g);
}

export function AiInsightsMapPanel({
  insightRunId,
  analysisRunId,
  accessibilityRunId,
  selectedCountyFips,
  selectedTractGeoid,
  onTractGeoidChange,
  onClearGeoSelection,
  onCountyFipsChange,
  accessibilityMetric,
  onAccessibilityMetricChange,
  planningEnabled,
  onPlanningEnabledChange,
  criticalEnabled,
  onCriticalEnabledChange,
  showReachablePois,
  onShowReachablePoisChange,
  showUnreachablePois,
  onShowUnreachablePoisChange,
}: {
  insightRunId?: string | null;
  analysisRunId?: string | null;
  accessibilityRunId?: string | null;
  selectedCountyFips?: string | null;
  selectedTractGeoid?: string | null;
  onTractGeoidChange?: (geoid: string | null) => void;
  onClearGeoSelection?: () => void;
  onCountyFipsChange?: (fips: string | null) => void;
  accessibilityMetric: AccessibilityMetric;
  onAccessibilityMetricChange: (m: AccessibilityMetric) => void;
  planningEnabled: Set<string>;
  onPlanningEnabledChange: (s: Set<string>) => void;
  criticalEnabled: Set<string>;
  onCriticalEnabledChange: (s: Set<string>) => void;
  showReachablePois: boolean;
  onShowReachablePoisChange: (v: boolean) => void;
  showUnreachablePois: boolean;
  onShowUnreachablePoisChange: (v: boolean) => void;
}) {
  const { fips: stateFips } = useStateScope();
  const [layer, setLayer] = useState<MapLayer>("accessibility");
  const [selectedDest, setSelectedDest] =
    useState<DestinationPointSelectPayload | null>(null);
  const [selectedFinding, setSelectedFinding] =
    useState<GapFeatureSelectPayload | null>(null);
  const [focusGeom, setFocusGeom] = useState<GeoJSON.Geometry | null>(null);
  const [geoScope, setGeoScope] = useState<"state" | "county" | "tract">("tract");
  const [flyToHomeTrigger, setFlyToHomeTrigger] = useState(0);
  const [selectedCorridorGeoid, setSelectedCorridorGeoid] = useState<string | null>(null);
  const hasAutoInitScope = useRef(false);
  const hadGeoSelection = useRef(false);
  const [layers, setLayers] = useState<MapLayerState>({
    routes: true, stops: true, populationDensity: false, criticalDest: false, intercityHubs: false,
  });

  const effectiveGapId = analysisRunId ?? null;
  const selectedGapKey = gapPropsKey(selectedFinding?.properties ?? null);

  const { data: insightRuns } = useSWR<InsightRunSummary[]>(
    stateFips ? insightRunsApiUrl(25, stateFips) : null,
    swrFetcher,
    { refreshInterval: 15_000 },
  );
  const insightRunList = useMemo(() => insightRuns ?? [], [insightRuns]);

  const effectiveInsightRunId = useMemo(() => {
    if (insightRunId && insightRunList.some((r) => r.id === insightRunId)) {
      return insightRunId;
    }
    const succeeded = insightRunList.find((r) => r.status === "succeeded");
    const running = insightRunList.find((r) => r.status === "running");
    return (succeeded ?? running ?? insightRunList[0])?.id ?? null;
  }, [insightRunId, insightRunList]);

  const selectedInsightRun = useMemo(
    () => insightRunList.find((r) => r.id === effectiveInsightRunId) ?? null,
    [insightRunList, effectiveInsightRunId],
  );

  const mobilityMapUrl = stateFips
    ? `${API_BASE_URL}/census/choropleth?state_fips=${encodeURIComponent(stateFips)}&metric=mobility_need`
    : null;
  const { data: mobilityMap } = useSWR<FeatureCollection>(
    mobilityMapUrl,
    swrFetcher,
    { revalidateOnFocus: false },
  );

  const { data: countyMap } = useSWR<FeatureCollection>(
    effectiveGapId && stateFips
      ? `rankings-geojson-${effectiveGapId}-jobs_reachable_share-${stateFips}`
      : null,
    () =>
      fetchRankingsGeojson({
        analysisRunId: effectiveGapId!,
        stateFips: stateFips!,
        metric: "jobs_reachable_share",
      }),
    { revalidateOnFocus: false },
  );

  const { data: accessibilityRuns } = useSWR(
    stateFips ? `accessibility-runs-map-${stateFips}` : null,
    () => fetchAccessibilityRuns(stateFips),
    { refreshInterval: 20_000 },
  );
  const accessibilityRunList = useMemo(
    () => accessibilityRuns ?? [],
    [accessibilityRuns],
  );

  const effectiveAccessibilityRunId = useMemo(() => {
    const chosen = accessibilityRunId
      ? accessibilityRunList.find((r) => r.id === accessibilityRunId) ?? null
      : null;
    if (chosen?.status === "succeeded") return chosen.id;
    const succeeded = accessibilityRunList.find((r) => r.status === "succeeded");
    if (succeeded) return succeeded.id;
    return chosen?.id ?? accessibilityRunList[0]?.id ?? null;
  }, [accessibilityRunId, accessibilityRunList]);

  const selectedAccessibilityRun = useMemo(
    () =>
      accessibilityRunList.find((r) => r.id === effectiveAccessibilityRunId) ??
      null,
    [accessibilityRunList, effectiveAccessibilityRunId],
  );

  const { data: findingsMap } = useSWR<FeatureCollection>(
    selectedAccessibilityRun?.status === "succeeded" && effectiveAccessibilityRunId
      ? `accessibility-geojson-map-${effectiveAccessibilityRunId}-${accessibilityMetric}`
      : null,
    () =>
      fetchAccessibilityGeojson(effectiveAccessibilityRunId!, {
        layer: "findings",
        metric: accessibilityMetric,
      }),
    { revalidateOnFocus: false },
  );

  const accessibilityChoroplethScale = useMemo(
    () => ({
      jobsShareMax: maxMetricFromFeatures(
        findingsMap?.features,
        "jobs_reachable_share",
      ),
      jobsCountMax: maxMetricFromFeatures(findingsMap?.features, "jobs_reachable"),
    }),
    [findingsMap],
  );

  const { data: countyAccessibilityMap } = useSWR<FeatureCollection>(
    geoScope === "county" && effectiveAccessibilityRunId && stateFips
      ? `rankings-county-acc-${effectiveAccessibilityRunId}-${stateFips}-${accessibilityMetric}`
      : null,
    () =>
      fetchRankingsGeojson({
        accessibilityRunId: effectiveAccessibilityRunId!,
        stateFips: stateFips!,
        metric: countyRankingsMetric(accessibilityMetric),
      }),
    { revalidateOnFocus: false },
  );

  const scopeActive = geoScope === "tract" && Boolean(selectedTractGeoid || selectedCountyFips);
  const featureInScope = useCallback(
    (props: Record<string, unknown> | undefined | null): boolean => {
      const geoid = featureGeoidString(props);
      if (!geoid) return false;
      if (selectedTractGeoid) return geoid === selectedTractGeoid;
      if (selectedCountyFips) return geoid.slice(0, 5) === selectedCountyFips;
      return false;
    },
    [selectedTractGeoid, selectedCountyFips],
  );

  const accessibilityOverlayStyle = useMemo(() => {
    const base = accessibilityFindingsStyle(
      accessibilityMetric,
      accessibilityChoroplethScale,
    );
    if (!scopeActive) return base;
    return (feature: GeoJSON.Feature): L.PathOptions => {
      const style = base(feature);
      if (featureInScope(feature.properties as Record<string, unknown>)) {
        return { ...style, color: "#0f766e", weight: 2.2, opacity: 1 };
      }
      return {
        ...style,
        opacity: 0.2,
        fillOpacity: (style.fillOpacity ?? 0.3) * 0.3,
      };
    };
  }, [accessibilityMetric, accessibilityChoroplethScale, scopeActive, featureInScope]);

  const scopeFocusGeom = useMemo((): FeatureCollection | null => {
    if (!scopeActive || !findingsMap?.features?.length) return null;
    const feats = findingsMap.features.filter((f) =>
      featureInScope(f.properties as Record<string, unknown>),
    );
    return feats.length
      ? ({ type: "FeatureCollection", features: feats } as FeatureCollection)
      : null;
  }, [scopeActive, findingsMap, featureInScope]);

  const scopedTractCount = scopeFocusGeom?.features.length ?? 0;

  const countyScopeFocusGeom = useMemo((): FeatureCollection | null => {
    if (selectedTractGeoid || !selectedCountyFips || !countyAccessibilityMap?.features?.length) return null;
    const feats = countyAccessibilityMap.features.filter((f) => {
      const fips = String(
        (f.properties as Record<string, unknown> | undefined)?.county_fips ?? "",
      );
      return fips === selectedCountyFips;
    });
    return feats.length
      ? ({ type: "FeatureCollection", features: feats } as FeatureCollection)
      : null;
  }, [selectedTractGeoid, selectedCountyFips, countyAccessibilityMap]);

  const countyTooltip = useCallback(
    (feature: GeoJSON.Feature): string | null => {
      const props = feature.properties as Record<string, unknown> | undefined;
      const fips = String(props?.county_fips ?? "—");
      const score = metricValue(props);
      return `<strong>County ${fips}</strong>${score != null ? `<br/>Score: ${(score * 100).toFixed(1)}` : ""}`;
    },
    [],
  );

  const corridorCountyTooltip = useCallback(
    (feature: GeoJSON.Feature): string | null => {
      const props = feature.properties as Record<string, unknown> | undefined;
      const fips = String(props?.county_fips ?? "—");
      return `<strong>County ${fips}</strong><br/>Click to filter corridor`;
    },
    [],
  );

  const countyAccessibilityScale = useMemo(
    () => ({
      jobsShareMax: maxMetricFromFeatures(
        countyAccessibilityMap?.features,
        "jobs_reachable_share",
      ),
      jobsCountMax: maxMetricFromFeatures(
        countyAccessibilityMap?.features,
        "jobs_reachable",
      ),
    }),
    [countyAccessibilityMap],
  );

  const countyAccessibilityStyle = useMemo(() => {
    const base = accessibilityFindingsStyle(
      accessibilityMetric,
      countyAccessibilityScale,
    );
    return (feature: GeoJSON.Feature): L.PathOptions => {
      const style = base(feature);
      const props = feature.properties as Record<string, unknown> | undefined;
      const fips = String(props?.county_fips ?? "");
      const isSelected = !selectedTractGeoid && fips === selectedCountyFips;
      if (isSelected) {
        return {
          ...style,
          color: "#0f766e",
          weight: 2.5,
          opacity: 1,
          fillOpacity: Math.max(0.4, (style.fillOpacity as number) ?? 0.4),
        };
      }
      return style;
    };
  }, [accessibilityMetric, countyAccessibilityScale, selectedTractGeoid, selectedCountyFips]);

  const countyAccessibilityTooltip = useCallback(
    (feature: GeoJSON.Feature): string | null => {
      const props = feature.properties as Record<string, unknown> | undefined;
      const fips = String(props?.county_fips ?? "—");
      const value = accessibilityMetricFromProps(props, accessibilityMetric);
      const labels: Record<AccessibilityMetric, string> = {
        jobs_reachable: "Jobs reachable",
        jobs_reachable_share: "Jobs reachable share",
        transit_connectivity_score: "Transit connectivity",
        connectivity_score: "Accessibility score",
        median_travel_time_min: "Median travel time",
        transit_travel_time_min: "Transit travel time",
        walking_travel_time_min: "Walking travel time",
      };
      return `<strong>County ${fips}</strong><br/>${labels[accessibilityMetric]}: ${formatAccessibilityMetricValue(accessibilityMetric, value)}`;
    },
    [accessibilityMetric],
  );

  const handleCountySelect = useCallback(
    (payload: GapFeatureSelectPayload) => {
      const props = payload.properties as Record<string, unknown>;
      const fips = String(props.county_fips ?? "");
      if (!fips) return;
      const isSame = fips === selectedCountyFips;
      setFocusGeom(isSame ? null : payload.geometry);
      if (isSame) setFlyToHomeTrigger((v) => v + 1);
      onCountyFipsChange?.(isSame ? null : fips);
    },
    [selectedCountyFips, onCountyFipsChange],
  );

  const { data: planning } = useSWR<FeatureCollection>(
    stateFips
      ? `${API_BASE_URL}/destinations/geojson?state_fips=${stateFips}&limit=5000`
      : null,
    swrFetcher,
    { revalidateOnFocus: false },
  );
  const { data: critical } = useSWR<FeatureCollection>(
    stateFips
      ? `${API_BASE_URL}/critical-infrastructure/geojson?state_fips=${stateFips}&limit=5000`
      : null,
    swrFetcher,
    { revalidateOnFocus: false },
  );
  const { data: corridorScores } = useSWR(
    effectiveInsightRunId
      ? `insight-scores-map-${effectiveInsightRunId}`
      : null,
    () => fetchInsightRunScores(effectiveInsightRunId!),
    { revalidateOnFocus: false, dedupingInterval: 60_000 },
  );

  const destinationReachability = useMemo(
    () =>
      effectiveInsightRunId
        ? buildCorridorReachability(corridorScores, planning, critical)
        : null,
    [effectiveInsightRunId, corridorScores, planning, critical],
  );

  const { data: corridorTractOverlay } = useSWR<FeatureCollection>(
    layer === "corridor" &&
    geoScope === "tract" &&
    selectedAccessibilityRun?.status === "succeeded" &&
    effectiveAccessibilityRunId
      ? `accessibility-geojson-corridor-tracts-${effectiveAccessibilityRunId}`
      : null,
    () =>
      fetchAccessibilityGeojson(effectiveAccessibilityRunId!, {
        layer: "findings",
        metric: "jobs_reachable_share",
      }),
    { revalidateOnFocus: false },
  );

  const corridorBufferM =
    corridorScores?.service_corridor_coverage?.corridor_meta?.buffer_m ?? 1600;

  const tractAccessibilityProps = useMemo(() => {
    const effGeoid = selectedCorridorGeoid ?? selectedTractGeoid ?? null;
    if (!effGeoid || !corridorTractOverlay) return null;
    const feature = corridorTractOverlay.features.find(
      f => String((f.properties as Record<string, unknown> | undefined)?.geoid ?? "") === effGeoid
    );
    return (feature?.properties as Record<string, unknown> | null) ?? null;
  }, [selectedCorridorGeoid, selectedTractGeoid, corridorTractOverlay]);

  const preSelectedProperties = useMemo(() => {
    if (!selectedTractGeoid || !findingsMap) return null;
    const feature = findingsMap.features.find(
      f => String((f.properties as Record<string, unknown> | undefined)?.geoid ?? "") === selectedTractGeoid
    );
    return (feature?.properties as Record<string, unknown>) ?? null;
  }, [selectedTractGeoid, findingsMap]);

  const selectedCountyDetailProps = useMemo((): Record<string, unknown> | null => {
    if (selectedTractGeoid || !selectedCountyFips || !countyAccessibilityMap?.features?.length) return null;
    const feat = countyAccessibilityMap.features.find(
      f => String((f.properties as Record<string, unknown> | undefined)?.county_fips ?? "") === selectedCountyFips
    );
    if (!feat?.properties) return null;
    const p = feat.properties as Record<string, unknown>;
    return { ...p, geoid: String(p.county_fips ?? selectedCountyFips), geo_type: "county" };
  }, [selectedTractGeoid, selectedCountyFips, countyAccessibilityMap]);

  const selectedTractBbox = useMemo(
    () => (geoScope === "tract" && selectedCorridorGeoid ? computeGeomBbox(focusGeom) : null),
    [geoScope, selectedCorridorGeoid, focusGeom],
  );

  const filteredPlanning = useMemo(() => {
    const byType = filterByType(planning ?? null, planningEnabled);
    if (!byType || !destinationReachability || (showReachablePois && showUnreachablePois)) return byType;
    return {
      ...byType,
      features: byType.features.filter(f => {
        const id = String((f.properties as Record<string, unknown> | undefined)?.id ?? "");
        const status = destinationReachability[id];
        if (status === true) return showReachablePois;
        if (status === false) return showUnreachablePois;
        return true;
      }),
    } as FeatureCollection;
  }, [planning, planningEnabled, destinationReachability, showReachablePois, showUnreachablePois]);

  const filteredCritical = useMemo(() => {
    const byType = filterByType(critical ?? null, criticalEnabled);
    if (!byType || !destinationReachability || (showReachablePois && showUnreachablePois)) return byType;
    return {
      ...byType,
      features: byType.features.filter(f => {
        const id = String((f.properties as Record<string, unknown> | undefined)?.id ?? "");
        const status = destinationReachability[id];
        if (status === true) return showReachablePois;
        if (status === false) return showUnreachablePois;
        return true;
      }),
    } as FeatureCollection;
  }, [critical, criticalEnabled, destinationReachability, showReachablePois, showUnreachablePois]);

  const reachabilityEntries = Object.values(destinationReachability ?? {});
  const reachableCount = reachabilityEntries.filter(Boolean).length;
  const unreachableCount = reachabilityEntries.filter((v) => v === false).length;

  const accessibilityTooltip = useCallback(
    (feature: GeoJSON.Feature): string | null => {
      const props = feature.properties as Record<string, unknown> | undefined;
      if (!props) return null;
      const geoid = String(props.geoid ?? "—");
      const hasTransitFlag =
        typeof props.has_transit_service === "boolean"
          ? (props.has_transit_service as boolean)
          : undefined;
      const transitVal = accessibilityMetricFromProps(props, "transit_travel_time_min");
      const noTransit =
        hasTransitFlag === false || (hasTransitFlag === undefined && transitVal === 0);
      const metricLabels: Record<AccessibilityMetric, string> = {
        jobs_reachable: "Jobs reachable (count)",
        jobs_reachable_share: "Jobs reachable (share of regional pool)",
        transit_connectivity_score: "Accessibility score",
        connectivity_score: "Category connectivity",
        median_travel_time_min: "Median travel time",
        transit_travel_time_min: "Transit travel time",
        walking_travel_time_min: "Walking travel time",
      };
      const transitDependent =
        accessibilityMetric === "jobs_reachable" ||
        accessibilityMetric === "jobs_reachable_share" ||
        accessibilityMetric === "median_travel_time_min" ||
        accessibilityMetric === "transit_travel_time_min";
      if (noTransit && transitDependent) {
        return `<strong>${geoid}</strong><br/>${metricLabels[accessibilityMetric]}: no transit time`;
      }
      if (accessibilityMetric === "jobs_reachable_share") {
        const count = accessibilityMetricFromProps(props, "jobs_reachable");
        const share = accessibilityMetricFromProps(props, "jobs_reachable_share");
        return (
          `<strong>${geoid}</strong><br/>Jobs reachable: ` +
          `${formatAccessibilityMetricValue("jobs_reachable", count)} ` +
          `(${formatAccessibilityMetricValue("jobs_reachable_share", share)} of regional pool)`
        );
      }
      const value = accessibilityMetricFromProps(props, accessibilityMetric);
      return `<strong>${geoid}</strong><br/>${metricLabels[accessibilityMetric]}: ${formatAccessibilityMetricValue(accessibilityMetric, value)}`;
    },
    [accessibilityMetric],
  );

  const handleAccessibilitySelect = useCallback(
    (payload: GapFeatureSelectPayload) => {
      const key = gapPropsKey(payload.properties);
      if (key && key === selectedGapKey) {
        setSelectedFinding(null);
        setFocusGeom(null);
        onTractGeoidChange?.(null);
        setFlyToHomeTrigger((v) => v + 1);
        return;
      }
      setSelectedFinding(payload);
      setFocusGeom(payload.geometry);
      const props = payload.properties as Record<string, unknown>;
      const geoid = String(props.geoid ?? "");
      if (geoid.length === 11) {
        onTractGeoidChange?.(geoid);
      }
    },
    [selectedGapKey, onTractGeoidChange],
  );

  const clearAccessibilitySelection = useCallback(() => {
    setSelectedFinding(null);
    setFocusGeom(null);
    setFlyToHomeTrigger((v) => v + 1);
    onClearGeoSelection?.();
  }, [onClearGeoSelection]);

  const lightTractStyle = useMemo(
    () =>
      (feature: GeoJSON.Feature): L.PathOptions => {
        const geoid = String(
          (feature.properties as Record<string, unknown> | undefined)?.geoid ?? "",
        );
        const effGeoid = selectedCorridorGeoid ?? selectedTractGeoid ?? null;
        const isSelected = geoid === effGeoid;
        return {
          color: isSelected ? "#0f766e" : "#94a3b8",
          weight: isSelected ? 2.5 : 0.5,
          opacity: 0.9,
          fillColor: isSelected ? "#0d9488" : "#94a3b8",
          fillOpacity: isSelected ? 0.35 : 0.04,
        };
      },
    [selectedCorridorGeoid, selectedTractGeoid],
  );

  const lightCountyStyle = useMemo(
    () =>
      (feature: GeoJSON.Feature): L.PathOptions => {
        const fips = String(
          (feature.properties as Record<string, unknown> | undefined)?.county_fips ?? "",
        );
        const isSelected = !selectedTractGeoid && fips === selectedCountyFips;
        return {
          color: isSelected ? "#0f766e" : "#94a3b8",
          weight: isSelected ? 2.5 : 0.5,
          opacity: 0.9,
          fillColor: isSelected ? "#0d9488" : "#94a3b8",
          fillOpacity: isSelected ? 0.35 : 0.04,
        };
      },
    [selectedTractGeoid, selectedCountyFips],
  );

  const corridorTractTooltip = useCallback(
    (feature: GeoJSON.Feature): string | null => {
      const geoid = String(
        (feature.properties as Record<string, unknown> | undefined)?.geoid ?? "—",
      );
      return `<strong>Tract ${geoid}</strong><br/>Click to view POI connectivity`;
    },
    [],
  );

  const handleCorridorGapSelect = useCallback(
    (payload: GapFeatureSelectPayload) => {
      const geoid = String(
        (payload.properties as Record<string, unknown> | undefined)?.geoid ?? "",
      );
      if (!geoid) return;
      setSelectedCorridorGeoid((prev) => {
        const next = prev === geoid ? null : geoid;
        setFocusGeom(next ? payload.geometry : null);
        if (!next) setFlyToHomeTrigger((v) => v + 1);
        onTractGeoidChange?.(next);
        return next;
      });
    },
    [onTractGeoidChange],
  );

  const handleGeoScopeChange = useCallback((scope: "state" | "county" | "tract") => {
    setGeoScope(scope);
    if (scope !== "tract") {
      setSelectedCorridorGeoid(null);
      setFocusGeom(null);
    }
  }, []);

  useEffect(() => {
    hasAutoInitScope.current = false;
  }, [stateFips]);

  useEffect(() => {
    if (hasAutoInitScope.current) return;
    if (selectedTractGeoid != null) {
      hasAutoInitScope.current = true;
      setGeoScope("tract");
    } else if (selectedCountyFips != null) {
      hasAutoInitScope.current = true;
      setGeoScope("county");
    }
  }, [selectedTractGeoid, selectedCountyFips]);

  useEffect(() => {
    const hasSelection = selectedTractGeoid != null || selectedCountyFips != null;
    if (hasSelection) {
      hadGeoSelection.current = true;
      return;
    }
    if (!hadGeoSelection.current) return;
    hadGeoSelection.current = false;
    setSelectedCorridorGeoid(null);
    setSelectedFinding(null);
    setFocusGeom(null);
    setFlyToHomeTrigger((n) => n + 1);
  }, [selectedTractGeoid, selectedCountyFips]);

  useEffect(() => {
    if (layer === "accessibility" && geoScope === "state") {
      setGeoScope("tract");
    }
  }, [layer, geoScope]);

  const emptyMessage = useMemo(() => {
    if (layer === "mobility") {
      return mobilityMap?.features?.length
        ? null
        : "Run Census / PLACES ingest for mobility need choropleth.";
    }
    if (layer === "jobs") {
      return effectiveGapId
        ? countyMap?.features?.length
          ? null
          : "No county jobs-reachable layer for this gap run yet."
        : "Link the insight run to a gap analysis run for county jobs reachable.";
    }
    if (layer === "accessibility") {
      if (!accessibilityRunList.length) {
        return "Queue an accessibility run in Settings.";
      }
      if (selectedAccessibilityRun?.status !== "succeeded") {
        return `Run is ${selectedAccessibilityRun?.status ?? "pending"} — map shows when succeeded.`;
      }
      if (findingsMap !== undefined && !findingsMap.features?.length) {
        return "No findings geometry for this accessibility run.";
      }
      return null;
    }
    if (!insightRunList.length) {
      return "Queue an insight run in Settings → AI Insights.";
    }
    const status = selectedInsightRun?.status;
    if (status && status !== "succeeded" && status !== "running") {
      return `Run is ${status} — corridor reachability shows when succeeded.`;
    }
    return null;
  }, [
    layer,
    mobilityMap,
    countyMap,
    effectiveGapId,
    accessibilityRunList.length,
    selectedAccessibilityRun,
    findingsMap,
    insightRunList.length,
    selectedInsightRun,
  ]);

  function handleDestinationSelect(payload: DestinationPointSelectPayload) {
    setSelectedDest(payload);
    setFocusGeom({ type: "Point", coordinates: [payload.lon, payload.lat] });
  }

  const effectiveCorridorGeoid = selectedCorridorGeoid ?? selectedTractGeoid ?? null;
  const countyGapKey = !selectedTractGeoid && selectedCountyFips ? `county:${selectedCountyFips}` : null;

  return (
    <div className="space-y-3">
      {/* Layer switcher + geo scope on one row */}
      <div className="flex flex-wrap items-center gap-1.5">
        {LAYER_OPTIONS.map(({ id, label }) => (
          <button
            key={id}
            type="button"
            onClick={() => setLayer(id)}
            className={layerSwitcherClass(layer === id)}
          >
            {label}
          </button>
        ))}
        <span className="mx-1 text-surface-border">|</span>
        {(["state", "county", "tract"] as const).map((id) => {
          const disabledForAccessibility = id === "state" && layer === "accessibility";
          return (
            <button
              key={id}
              type="button"
              onClick={() => !disabledForAccessibility && handleGeoScopeChange(id)}
              disabled={disabledForAccessibility}
              className={
                disabledForAccessibility
                  ? "rounded-full border border-surface-border px-2.5 py-1 text-[10px] font-medium cursor-not-allowed bg-surface-base/40 text-fg-dim"
                  : layerSwitcherClass(geoScope === id)
              }
            >
              {id === "state" ? "State" : id === "county" ? "Counties" : "Tracts"}
            </button>
          );
        })}
      </div>


      {layer === "accessibility" && selectedAccessibilityRun?.summary ? (
        <p className="text-[11px] text-fg-muted">
          {accessibilityMetric === "jobs_reachable_share" ? (
            <>
              {Number(
                selectedAccessibilityRun.summary.jobs_total_region ?? 0,
              ).toLocaleString()}{" "}
              Jobs in regional pool
            </>
          ) : null}
        </p>
      ) : null}

      {layer === "corridor" && destinationReachability ? (
        <div className="flex flex-wrap gap-3 text-[11px]">
          <label className="inline-flex cursor-pointer items-center gap-1.5">
            <input
              type="checkbox"
              checked={showReachablePois}
              onChange={() => onShowReachablePoisChange(!showReachablePois)}
              className="h-3 w-3 accent-emerald-600"
            />
            <span className="text-emerald-700 dark:text-emerald-400">
              Reachable <span className="font-mono font-semibold">{reachableCount}</span>
            </span>
          </label>
          <label className="inline-flex cursor-pointer items-center gap-1.5">
            <input
              type="checkbox"
              checked={showUnreachablePois}
              onChange={() => onShowUnreachablePoisChange(!showUnreachablePois)}
              className="h-3 w-3 accent-rose-600"
            />
            <span className="text-rose-700 dark:text-rose-400">
              Unreachable <span className="font-mono font-semibold">{unreachableCount}</span>
            </span>
          </label>
        </div>
      ) : null}

      {layer === "corridor" ? (
        <div className="grid gap-2 sm:grid-cols-2">
          <div className="relative rounded-md border border-surface-border px-3 pb-2 pt-3">
            <span className="absolute -top-2 left-2 bg-surface-base px-1 text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
              Planning
            </span>
            <div className="flex flex-wrap gap-x-3 gap-y-1 text-[11px]">
              {PLANNING_TYPES_EXPORT.map((type) => (
                <label key={type} className="inline-flex items-center gap-1 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={planningEnabled.has(type)}
                    onChange={() =>
                      onPlanningEnabledChange(
                        (prev => { const n = new Set(prev); n.has(type) ? n.delete(type) : n.add(type); return n; })(planningEnabled)
                      )
                    }
                    className="h-3 w-3"
                  />
                  <span className="text-fg-secondary">
                    {PLANNING_TYPE_LABELS[type] ?? type.replace(/_/g, " ")}
                  </span>
                </label>
              ))}
            </div>
          </div>
          <div className="relative rounded-md border border-surface-border px-3 pb-2 pt-3">
            <span className="absolute -top-2 left-2 bg-surface-base px-1 text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
              Critical
            </span>
            <div className="flex flex-wrap gap-x-3 gap-y-1 text-[11px]">
              {CRITICAL_TYPES_EXPORT.map((type) => (
                <label key={type} className="inline-flex items-center gap-1 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={criticalEnabled.has(type)}
                    onChange={() =>
                      onCriticalEnabledChange(
                        (prev => { const n = new Set(prev); n.has(type) ? n.delete(type) : n.add(type); return n; })(criticalEnabled)
                      )
                    }
                    className="h-3 w-3"
                  />
                  <span className="capitalize text-fg-secondary">{type.replace(/_/g, " ")}</span>
                </label>
              ))}
            </div>
          </div>
        </div>
      ) : null}

      <div className="relative h-[min(520px,62vh)] overflow-hidden rounded-lg border border-surface-border">
        {/* Routes / stops overlay — same style as other map pages */}
        {layer === "corridor" ? (
          <MapLayerControls layers={layers} onChange={setLayers} />
        ) : null}

        {emptyMessage ? (
          <div className="flex h-full items-center justify-center px-4 text-center text-sm text-fg-muted">
            {emptyMessage}
          </div>
        ) : layer === "mobility" ? (
          <TransitMap
            fill
            densityOverlay={mobilityMap ?? null}
            showTransitLayers={false}
            hideTransitToggles
            flyToHomeTrigger={flyToHomeTrigger}
          />
        ) : layer === "jobs" ? (
          <TransitMap
            fill
            overlay={countyMap ?? null}
            overlayStyle={choroplethStyle}
            showTransitLayers={false}
            hideTransitToggles
            flyToHomeTrigger={flyToHomeTrigger}
          />
        ) : layer === "accessibility" ? (
          geoScope === "county" ? (
            <TransitMap
              fill
              overlay={countyAccessibilityMap ?? null}
              overlayStyle={countyAccessibilityStyle}
              overlayTooltip={countyAccessibilityTooltip}
              overlayKeySuffix={accessibilityMetric}
              onGapSelect={handleCountySelect}
              selectedGapKey={countyGapKey}
              focusGeom={focusGeom ?? countyScopeFocusGeom}
              focusMaxZoom={10}
              showTransitLayers={false}
              hideTransitToggles
              flyToHomeTrigger={flyToHomeTrigger}
            />
          ) : (
            <TransitMap
              fill
              overlay={findingsMap ?? null}
              overlayStyle={accessibilityOverlayStyle}
              overlayTooltip={accessibilityTooltip}
              overlayKeySuffix={accessibilityMetric}
              onGapSelect={handleAccessibilitySelect}
              selectedGapKey={selectedGapKey}
              focusGeom={
                geoScope === "tract"
                  ? focusGeom ?? scopeFocusGeom
                  : focusGeom
              }
              focusMaxZoom={selectedTractGeoid ? 12 : selectedCountyFips ? 10 : 11}
              showTransitLayers={false}
              hideTransitToggles
              flyToHomeTrigger={flyToHomeTrigger}
            />
          )
        ) : (
          <TransitMap
            fill
            planningDestinations={filteredPlanning}
            criticalInfrastructure={filteredCritical}
            destinationReachability={destinationReachability}
            onDestinationSelect={handleDestinationSelect}
            overlay={
              geoScope === "tract"
                ? corridorTractOverlay ?? null
                : geoScope === "county"
                  ? countyAccessibilityMap ?? null
                  : null
            }
            overlayStyle={
              geoScope === "tract"
                ? lightTractStyle
                : geoScope === "county"
                  ? lightCountyStyle
                  : undefined
            }
            overlayTooltip={
              geoScope === "tract"
                ? corridorTractTooltip
                : geoScope === "county"
                  ? corridorCountyTooltip
                  : undefined
            }
            onGapSelect={
              geoScope === "tract"
                ? handleCorridorGapSelect
                : geoScope === "county"
                  ? handleCountySelect
                  : undefined
            }
            selectedGapKey={
              geoScope === "tract"
                ? effectiveCorridorGeoid
                : geoScope === "county"
                  ? countyGapKey
                  : null
            }
            focusGeom={
              geoScope === "county"
                ? focusGeom ?? countyScopeFocusGeom
                : focusGeom ?? scopeFocusGeom
            }
            focusMaxZoom={11}
            showTransitLayers
            showRoutes={layers.routes}
            showStops={layers.stops}
            preferCanvas
            hideTransitToggles
            flyToHomeTrigger={flyToHomeTrigger}
          />
        )}
      </div>

      {(selectedCountyFips || selectedTractGeoid) && onClearGeoSelection ? (
        <GapGeoSelectionBanner
          geoLevel={selectedTractGeoid ? "tract" : "county"}
          label={
            selectedTractGeoid
              ? `Tract ${selectedTractGeoid}`
              : `County ${selectedCountyFips}`
          }
          code={selectedTractGeoid ?? selectedCountyFips ?? null}
          onClear={onClearGeoSelection}
        />
      ) : null}

      {layer === "accessibility" ? (
        geoScope === "county" ? (
          <AccessibilityFindingDetailPanel
            properties={selectedCountyDetailProps}
            countyFips={!selectedTractGeoid ? selectedCountyFips ?? undefined : undefined}
            onClear={selectedCountyDetailProps ? clearAccessibilitySelection : undefined}
          />
        ) : (
          <AccessibilityFindingDetailPanel
            properties={selectedFinding?.properties ?? preSelectedProperties ?? null}
            countyFips={selectedCountyFips ?? undefined}
            onClear={clearAccessibilitySelection}
          />
        )
      ) : null}

      {layer === "corridor" && selectedDest ? (
        <div className="rounded-md border border-surface-border bg-surface-base/60 p-3 text-xs dark:bg-surface-base/30">
          <p className="font-semibold text-fg-secondary">
            {String(selectedDest.properties.name || "(unnamed)")}{" "}
            <span className="text-fg-muted">({selectedDest.layer})</span>
          </p>
          <p className="text-fg-muted">
            Type: {String(selectedDest.properties.type ?? "?")} · (
            {selectedDest.lat.toFixed(4)}, {selectedDest.lon.toFixed(4)})
          </p>
          {(() => {
            const selectedId = String(selectedDest.properties.id ?? "");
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
            return null;
          })()}
        </div>
      ) : null}

      {layer === "corridor" && geoScope === "tract" && effectiveCorridorGeoid ? (
        <div className="space-y-2">
          {/* Accessibility KPI panel — jobs, travel times, connectivity */}
          {tractAccessibilityProps ? (
            <AccessibilityFindingDetailPanel
              properties={tractAccessibilityProps}
              onClear={() => {
                setSelectedCorridorGeoid(null);
                setFocusGeom(null);
                onTractGeoidChange?.(null);
              }}
            />
          ) : (
            <div className="rounded-md border border-dashed border-surface-border bg-surface-base/40 px-4 py-3 text-center">
              <p className="text-xs text-fg-muted">
                Loading accessibility data for tract{" "}
                <span className="font-mono">{effectiveCorridorGeoid}</span>…
              </p>
            </div>
          )}

        </div>
      ) : null}
    </div>
  );
}
