"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { GeoJSON, MapContainer, Pane, TileLayer, useMap } from "react-leaflet";
import L, { type LatLngBoundsExpression } from "leaflet";
import { apiFetch, type FeatureCollection } from "@/lib/api";
import { MAP_TILE_DARK, MAP_TILE_LIGHT } from "@/lib/mapTiles";
import {
  bboxToLeafletBounds,
  bboxToQueryParam,
} from "@/lib/regions";
import { useRegion } from "@/lib/useRegion";
import { useStateScope } from "@/lib/useStateScope";
import { useDarkModeClass } from "@/components/useDarkModeClass";
import {
  severityFillColor,
  severityStrokeColor,
} from "@/components/LegendCard";
import { MapTransitLayerToggles } from "@/components/MapTransitLayerToggles";
import {
  lookupDestinationReachability,
  reachabilityLayerKey,
} from "@/lib/corridorReachability";
import { routeSelectionKeyFromProps } from "@/lib/routeSelectionKey";

export type GapFeatureSelectPayload = {
  properties: Record<string, unknown>;
  geometry: GeoJSON.Geometry | null;
};

export type DestinationPointSelectPayload = {
  layer: "planning" | "critical";
  properties: Record<string, unknown>;
  lat: number;
  lon: number;
};

type Props = {
  overlay?: FeatureCollection | null;
  overlayStyle?: (feature: GeoJSON.Feature) => L.PathOptions;
  overlayTooltip?: (feature: GeoJSON.Feature) => string | null;
  overlayKeySuffix?: string;
  hexOverlay?: FeatureCollection | null;
  blockGroupOverlay?: FeatureCollection | null;
  focusGeom?: GeoJSON.Geometry | GeoJSON.Feature | FeatureCollection | null;
  /** Max zoom level when flying to focusGeom. Lower = keeps more context. Default 13. */
  focusMaxZoom?: number;
  /** Increment to re-run fly-to even when focusGeom is unchanged. */
  focusGeomTrigger?: number | null;
  /** When true, the map fills its parent height instead of its own fixed height. */
  fill?: boolean;
  onGapSelect?: (payload: GapFeatureSelectPayload) => void;
  selectedGapKey?: string | null;
  /** Planning destinations layer (universities, government, cities, grocery). */
  planningDestinations?: FeatureCollection | null;
  /** Critical infrastructure layer (hospitals, emergency services). */
  criticalInfrastructure?: FeatureCollection | null;
  /**
   * Map of destination/critical id -> reachable boolean. Missing ids render
   * as muted (unknown). Drives green vs red pin coloring.
   */
  destinationReachability?: Record<string, boolean> | null;
  /** Optional polygon outlining the active service corridor (state ∩ buffers). */
  serviceCorridor?: FeatureCollection | null;
  /** When set, route shapes are scoped to this GTFS import snapshot. */
  feedImportId?: string | null;
  /** Restrict route shapes to one agency (agencies.id). */
  routeAgencyId?: string | null;
  /** Restrict route shapes to agencies serving this county (needs feedImportId + routeCensusYear). */
  routeCountyFips?: string | null;
  /** Restrict route shapes to agencies serving this tract (needs feedImportId + routeCensusYear). */
  routeTractGeoid?: string | null;
  /** Census vintage used to resolve routeCountyFips/routeTractGeoid. */
  routeCensusYear?: number | null;
  /** Highlight and de-emphasize routes on the map (`feed_id:feed_import_id:route_id`). */
  selectedRouteKey?: string | null;
  /** Fired when the user clicks a transit route line on the map. */
  onRouteSelect?: (properties: Record<string, unknown>) => void;
  onDestinationSelect?: (payload: DestinationPointSelectPayload) => void;
  /** When false, skips GTFS routes/stops fetch (faster POI-only maps). Default true. */
  showTransitLayers?: boolean;
  /** Controlled route layer visibility (hides built-in toggles when set). */
  showRoutes?: boolean;
  /** Controlled stop layer visibility (hides built-in toggles when set). */
  showStops?: boolean;
  /** When false, stop markers are visible but do not capture pointer events. */
  interactiveStops?: boolean;
  /** When true, only intercity route shapes are drawn (requires route fetch). */
  intercityRoutesOnly?: boolean;
  /** Population density choropleth overlay. */
  densityOverlay?: FeatureCollection | null;
  /** Hide the built-in route/stop toggles (use external MapLayerControls). */
  hideTransitToggles?: boolean;
  /** Canvas renderer improves performance with many circle markers. */
  preferCanvas?: boolean;
  /** Increment to fly-to current agency routes once loaded. */
  flyToRoutesTrigger?: number | null;
  /** Increment to fly back to the state home bounds. */
  flyToHomeTrigger?: number | null;
};

const MAP_LAYER_Z = {
  routes: 390,
  density: 510,
  hex: 520,
  blockGroups: 530,
  gapOverlay: 540,
  corridor: 550,
  planningDestinations: 620,
  criticalInfrastructure: 630,
  stops: 680,
} as const;

function gapFeatureKey(props: Record<string, unknown> | null | undefined): string {
  if (!props) return "";
  if (props.id != null) return String(props.id);
  // Prefer the most specific identifier: a tract geoid keys a single tract,
  // while county_fips is shared by every tract in the county (which would
  // collapse a tract selection into a whole-county highlight). County-only
  // features carry no geoid, so they still fall back to county_fips.
  if (props.geoid != null) return String(props.geoid);
  const metrics = props.metrics as Record<string, unknown> | undefined;
  if (metrics?.geoid != null) return String(metrics.geoid);
  if (props.county_fips != null) return `county:${props.county_fips}`;
  return "";
}

function attachGapClick(
  layer: L.Layer,
  feature: GeoJSON.Feature,
  onGapSelect?: (payload: GapFeatureSelectPayload) => void,
) {
  if (!onGapSelect) return;
  layer.on({
    click: (e) => {
      L.DomEvent.stopPropagation(e);
      const props = (feature.properties ?? {}) as Record<string, unknown>;
      onGapSelect({
        properties: props,
        geometry: feature.geometry ?? null,
      });
    },
  });
}

function attachOverlayInteractions(
  layer: L.Layer,
  feature: GeoJSON.Feature,
  options: {
    onGapSelect?: (payload: GapFeatureSelectPayload) => void;
    overlayTooltip?: (feature: GeoJSON.Feature) => string | null;
  },
) {
  attachGapClick(layer, feature, options.onGapSelect);
  const tip = options.overlayTooltip?.(feature);
  if (tip && "bindTooltip" in layer && typeof layer.bindTooltip === "function") {
    layer.bindTooltip(tip, {
      sticky: true,
      opacity: 0.92,
      className: "gap-map-tooltip",
    });
  }
}

function FlyToGeom({
  geom,
  maxZoom = 13,
  trigger = null,
}: {
  geom: GeoJSON.Geometry | GeoJSON.Feature | FeatureCollection | null | undefined;
  maxZoom?: number;
  trigger?: number | null;
}) {
  const map = useMap();
  useEffect(() => {
    if (!geom) return;
    try {
      const layer = L.geoJSON(geom as GeoJSON.GeoJsonObject);
      const bounds = layer.getBounds();
      if (bounds.isValid()) {
        map.flyToBounds(bounds, {
          padding: [40, 40],
          maxZoom,
          duration: 0.65,
        });
      }
    } catch {
      /* ignore malformed geometry */
    }
  }, [map, geom, maxZoom, trigger]);
  return null;
}

function FlyToRoutes({
  trigger,
  routes,
}: {
  trigger: number | null | undefined;
  routes: FeatureCollection | null;
}) {
  const map = useMap();
  const firedRef = useRef<number | null>(null);
  useEffect(() => {
    if (!trigger || trigger === firedRef.current) return;
    if (!routes?.features.length) return;
    firedRef.current = trigger;
    try {
      const layer = L.geoJSON(routes as unknown as GeoJSON.GeoJsonObject);
      const bounds = layer.getBounds();
      if (bounds.isValid()) {
        map.flyToBounds(bounds, { padding: [40, 40], maxZoom: 12, duration: 0.65 });
      }
    } catch { /* ignore malformed geometry */ }
  }, [map, trigger, routes]);
  return null;
}

function FlyToHome({
  trigger,
  bounds,
}: {
  trigger: number | null | undefined;
  bounds: LatLngBoundsExpression;
}) {
  const map = useMap();
  const firedRef = useRef<number | null>(null);
  useEffect(() => {
    if (!trigger || trigger === firedRef.current) return;
    firedRef.current = trigger;
    try {
      map.flyToBounds(bounds as L.LatLngBoundsExpression, {
        padding: [20, 20],
        maxZoom: 9,
        duration: 0.65,
      });
    } catch { /* ignore */ }
  }, [map, trigger, bounds]);
  return null;
}

function severityGapStyle(feature: GeoJSON.Feature): L.PathOptions {
  const sev = String(
    (feature.properties as Record<string, unknown> | undefined)?.severity ?? "",
  );
  const fill = severityFillColor(sev);
  const stroke = severityStrokeColor(sev);
  const fillOpacity =
    sev === "high"
      ? 0.5
      : sev === "medium"
        ? 0.42
        : sev === "low"
          ? 0.34
          : sev === "covered"
            ? 0.28
            : 0.3;
  return {
    color: stroke,
    weight: sev === "high" ? 1.5 : sev === "covered" ? 1 : 1.25,
    opacity: 0.95,
    fillColor: fill,
    fillOpacity,
  };
}

function overlayLayerKey(
  prefix: string,
  collection: FeatureCollection | null | undefined,
): string {
  if (!collection?.features.length) return `${prefix}-empty`;
  const sevCounts = { high: 0, medium: 0, low: 0, other: 0 };
  for (const f of collection.features) {
    const sev = String(
      (f.properties as Record<string, unknown> | undefined)?.severity ?? "",
    );
    if (sev === "high" || sev === "medium" || sev === "low") {
      sevCounts[sev] += 1;
    } else {
      sevCounts.other += 1;
    }
  }
  return `${prefix}-${collection.features.length}-h${sevCounts.high}-m${sevCounts.medium}-l${sevCounts.low}`;
}

function withSelectionHighlight(
  base: L.PathOptions,
  feature: GeoJSON.Feature,
  selectedGapKey: string | null | undefined,
): L.PathOptions {
  if (!selectedGapKey) return base;
  const key = gapFeatureKey(feature.properties as Record<string, unknown>);
  if (key !== selectedGapKey) {
    return { ...base, opacity: 0.55, fillOpacity: (base.fillOpacity ?? 0.3) * 0.65 };
  }
  return {
    ...base,
    color: "#f59e0b",
    weight: (base.weight ?? 1) + 2.5,
    opacity: 1,
    fillOpacity: Math.min(0.78, (base.fillOpacity ?? 0.3) + 0.22),
  };
}

const PLANNING_TYPE_FILL: Record<string, string> = {
  university: "#a855f7",
  government: "#0ea5e9",
  city: "#f59e0b",
  health_social: "#10b981",
};

const CRITICAL_TYPE_FILL: Record<string, string> = {
  hospital: "#ef4444",
  police: "#3b82f6",
  fire_station: "#f97316",
  ambulance_station: "#eab308",
};

function accessibilityStroke(reachable: boolean | undefined): string {
  return reachable === true ? "#059669" : "#dc2626";
}

function destinationPinStyle(
  layer: "planning" | "critical",
  reachable: boolean | undefined,
  poiType: string,
): L.CircleMarkerOptions {
  const fill =
    layer === "critical"
      ? (CRITICAL_TYPE_FILL[poiType] ?? "#f87171")
      : (PLANNING_TYPE_FILL[poiType] ?? "#6366f1");
  const stroke = accessibilityStroke(reachable);
  return {
    radius: layer === "critical" ? 7 : 5,
    color: stroke,
    fillColor: fill,
    fillOpacity: layer === "critical" ? 0.92 : 0.85,
    weight: layer === "critical" ? 2.5 : 2,
  };
}

function attachDestinationClick(
  layer: L.Layer,
  feature: GeoJSON.Feature,
  scope: "planning" | "critical",
  onSelect?: (payload: DestinationPointSelectPayload) => void,
) {
  if (!onSelect) return;
  layer.on({
    click: (e) => {
      L.DomEvent.stopPropagation(e);
      const props = (feature.properties ?? {}) as Record<string, unknown>;
      const coords =
        feature.geometry?.type === "Point"
          ? (feature.geometry as GeoJSON.Point).coordinates
          : [Number(props.lon), Number(props.lat)];
      onSelect({
        layer: scope,
        properties: props,
        lat: Number(coords[1]),
        lon: Number(coords[0]),
      });
    },
  });
}

function densityChoroplethStyle(feature: GeoJSON.Feature): L.PathOptions {
  const raw = (feature.properties as Record<string, unknown> | undefined)?.metric_value;
  const value = typeof raw === "number" ? raw : Number(raw);
  const normalized = Number.isFinite(value) ? Math.min(1, value / 5000) : 0;
  return {
    color: "#0d9488",
    weight: 0.6,
    opacity: 0.85,
    fillColor: "#14b8a6",
    fillOpacity: 0.12 + normalized * 0.55,
  };
}

function filterIntercityRoutes(
  collection: FeatureCollection | null,
): FeatureCollection | null {
  if (!collection?.features.length) return collection;
  const features = collection.features.filter((f) => {
    const seg = String(
      (f.properties as Record<string, unknown> | undefined)?.route_market_segment ?? "",
    );
    return seg === "intercity";
  });
  return { ...collection, features };
}

export function TransitMap({
  overlay,
  overlayStyle,
  overlayTooltip,
  overlayKeySuffix,
  hexOverlay,
  blockGroupOverlay,
  focusGeom,
  focusMaxZoom,
  focusGeomTrigger = null,
  fill,
  onGapSelect,
  selectedGapKey,
  planningDestinations,
  criticalInfrastructure,
  destinationReachability,
  serviceCorridor,
  onDestinationSelect,
  showTransitLayers = true,
  showRoutes: showRoutesProp,
  showStops: showStopsProp,
  interactiveStops = true,
  intercityRoutesOnly = false,
  densityOverlay,
  hideTransitToggles = false,
  feedImportId = null,
  routeAgencyId = null,
  routeCountyFips = null,
  routeTractGeoid = null,
  routeCensusYear = null,
  selectedRouteKey = null,
  onRouteSelect,
  preferCanvas: preferCanvasProp,
  flyToRoutesTrigger = null,
  flyToHomeTrigger = null,
}: Props) {
  const darkMap = useDarkModeClass();
  const tileUrl = darkMap ? MAP_TILE_DARK : MAP_TILE_LIGHT;
  const { region } = useRegion();
  const { fips: stateFips } = useStateScope();
  const bboxParam = bboxToQueryParam(region.bbox);
  const bounds = bboxToLeafletBounds(region.bbox) as LatLngBoundsExpression;
  const onGapSelectRef = useRef(onGapSelect);
  onGapSelectRef.current = onGapSelect;

  const [routes, setRoutes] = useState<FeatureCollection | null>(null);
  const [stops, setStops] = useState<FeatureCollection | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [routesOnInternal, setRoutesOnInternal] = useState(showTransitLayers);
  const [stopsOnInternal, setStopsOnInternal] = useState(showTransitLayers);
  const routesOn = showRoutesProp ?? routesOnInternal;
  const stopsOn = showStopsProp ?? stopsOnInternal;
  const shouldFetchRoutes = routesOn || intercityRoutesOnly;

  useEffect(() => {
    if (showRoutesProp != null) return;
    setRoutesOnInternal(showTransitLayers);
  }, [showTransitLayers, showRoutesProp]);

  useEffect(() => {
    if (showStopsProp != null) return;
    setStopsOnInternal(showTransitLayers);
  }, [showTransitLayers, showStopsProp]);

  const poiCount =
    (planningDestinations?.features.length ?? 0) +
    (criticalInfrastructure?.features.length ?? 0);
  const preferCanvas = preferCanvasProp ?? poiCount > 80;

  // Memoize query strings so that changes to params that don't affect the final URL
  // (e.g. county/tract when feedImportId is null) don't trigger re-fetches.
  const routeQS = useMemo(() => {
    const params = new URLSearchParams();
    const stateScoped = Boolean(stateFips);
    if (!stateScoped && !feedImportId) params.set("bbox", bboxParam);
    if (stateFips) params.set("state_fips", stateFips);
    if (feedImportId) params.set("feed_import_id", feedImportId);
    if (routeAgencyId) params.set("agency_id", routeAgencyId);
    if (feedImportId && routeCensusYear != null && (routeTractGeoid || routeCountyFips)) {
      params.set("census_year", String(routeCensusYear));
      if (routeTractGeoid) params.set("tract_geoid", routeTractGeoid);
      else if (routeCountyFips) params.set("county_fips", routeCountyFips);
    }
    return params.toString();
  }, [bboxParam, stateFips, feedImportId, routeAgencyId, routeCensusYear, routeTractGeoid, routeCountyFips]);

  const stopQS = useMemo(() => {
    const params = new URLSearchParams();
    const stateScoped = Boolean(stateFips);
    if (!stateScoped && !feedImportId) params.set("bbox", bboxParam);
    if (stateFips) params.set("state_fips", stateFips);
    if (feedImportId) params.set("feed_import_id", feedImportId);
    return params.toString();
  }, [bboxParam, stateFips, feedImportId]);

  useEffect(() => {
    if (!shouldFetchRoutes) {
      setRoutes(null);
      return;
    }
    let cancelled = false;
    setRoutes(null);
    setError(null);
    const routeUrl = `/routes?${routeQS}`;
    apiFetch<FeatureCollection>(routeUrl)
      .then((r) => {
        if (!cancelled) setRoutes(r);
      })
      .catch((e: Error) => !cancelled && setError(e.message));
    return () => {
      cancelled = true;
    };
  }, [region.slug, stateFips, shouldFetchRoutes, routeQS]);

  useEffect(() => {
    if (!stopsOn) return;
    let cancelled = false;
    setStops(null);
    setError(null);
    const stopUrl = `/stops?${stopQS}`;
    apiFetch<FeatureCollection>(stopUrl)
      .then((s) => {
        if (!cancelled) setStops(s);
      })
      .catch((e: Error) => !cancelled && setError(e.message));
    return () => {
      cancelled = true;
    };
  }, [region.slug, stateFips, stopsOn, stopQS]);

  const displayedRoutes = useMemo(() => {
    if (!routes?.features.length) return null;
    if (intercityRoutesOnly && !routesOn) return filterIntercityRoutes(routes);
    if (routesOn) return routes;
    return null;
  }, [routes, intercityRoutesOnly, routesOn]);

  const showRouteLayer = Boolean(displayedRoutes?.features.length);
  const routesPaneZ = onRouteSelect ? 560 : MAP_LAYER_Z.routes;
  const stopsPaneZ =
    interactiveStops === false ? 720 : MAP_LAYER_Z.stops;

  const routesLayerRef = useRef<L.GeoJSON | null>(null);

  const isRouteSelected = (featureKey: string | null): boolean => {
    if (!selectedRouteKey || !featureKey) return false;
    if (featureKey === selectedRouteKey) return true;
    // Loose match: same feed_id + route_id, different feed_import_id
    // Key format: "feed_id:feed_import_id:route_id" (all UUIDs, no colons within)
    const firstColon = selectedRouteKey.indexOf(":");
    const secondColon = selectedRouteKey.indexOf(":", firstColon + 1);
    const fFirstColon = featureKey.indexOf(":");
    const fSecondColon = featureKey.indexOf(":", fFirstColon + 1);
    if (firstColon < 0 || secondColon < 0 || fFirstColon < 0 || fSecondColon < 0) return false;
    return (
      selectedRouteKey.slice(0, firstColon) === featureKey.slice(0, fFirstColon) &&
      selectedRouteKey.slice(secondColon + 1) === featureKey.slice(fSecondColon + 1)
    );
  };

  const transitRouteStyle = (feature: GeoJSON.Feature): L.PathOptions => {
    if (intercityRoutesOnly && !routesOn) {
      return { color: "#f59e0b", weight: 3, opacity: 0.95 };
    }
    const key = routeSelectionKeyFromProps(
      feature.properties as Record<string, unknown>,
    );
    const isSelected = isRouteSelected(key);
    const anySelected = selectedRouteKey != null;
    if (isSelected) {
      return { color: "#059669", weight: 8, opacity: 1 };
    }
    return {
      color: "#7c3aed",
      weight: anySelected ? 2 : 2.5,
      opacity: anySelected ? 0.25 : 0.9,
    };
  };

  // Imperatively restyle the route layer when selection changes — avoids remounting
  // the entire GeoJSON layer (which clears and redraws every feature).
  useEffect(() => {
    const layer = routesLayerRef.current;
    if (!layer) return;
    layer.eachLayer((leafletLayer) => {
      const f = (leafletLayer as L.GeoJSON & { feature?: GeoJSON.Feature }).feature;
      if (!f) return;
      const path = leafletLayer as L.Path;
      path.setStyle(transitRouteStyle(f));
      const key = routeSelectionKeyFromProps(f.properties as Record<string, unknown>);
      if (isRouteSelected(key)) path.bringToFront();
    });
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedRouteKey]);

  const gapStyle = (feature: GeoJSON.Feature): L.PathOptions => {
    const base = (overlayStyle ?? severityGapStyle)(feature);
    return withSelectionHighlight(base, feature, selectedGapKey);
  };

  const blockGroupStyle = (feature: GeoJSON.Feature): L.PathOptions => {
    const sev = String(
      (feature.properties as Record<string, unknown> | undefined)?.severity ?? "",
    );
    const base: L.PathOptions = {
      color: sev ? severityStrokeColor(sev) : "#0284c7",
      weight: 1.25,
      opacity: 0.9,
      fillColor: sev ? severityFillColor(sev) : "#38bdf8",
      fillOpacity: 0.2,
      dashArray: sev ? undefined : "3 3",
    };
    return withSelectionHighlight(base, feature, selectedGapKey);
  };

  return (
    <div
      className={`relative w-full overflow-hidden rounded-lg bg-surface-raised shadow-lg shadow-black/[0.08] dark:shadow-black/40 ${
        fill ? "h-full" : "h-[min(70vh,560px)]"
      }`}
    >
      {error ? (
        <div className="absolute inset-0 z-[400] flex items-center justify-center bg-surface-base/95 text-sm text-rose-700 dark:text-rose-400">
          {error}
        </div>
      ) : null}
      <MapContainer
        key={region.slug}
        center={region.center as [number, number]}
        zoom={region.zoom}
        bounds={bounds}
        scrollWheelZoom
        preferCanvas={preferCanvas}
        style={{ height: "100%", width: "100%" }}
      >
        <TileLayer
          key={tileUrl}
          attribution="&copy; OpenStreetMap &copy; CARTO"
          url={tileUrl}
        />
        <Pane name="transitMapRoutes" style={{ zIndex: routesPaneZ }}>
          {showRouteLayer && displayedRoutes?.features.length ? (
            <GeoJSON
              key={`routes-${region.slug}-${feedImportId ?? "all"}-${displayedRoutes.features.length}-${intercityRoutesOnly ? "ic" : "all"}-${onRouteSelect ? "pick" : "view"}`}
              ref={(instance) => {
                routesLayerRef.current = (instance as unknown as L.GeoJSON) ?? null;
              }}
              data={displayedRoutes as unknown as GeoJSON.FeatureCollection}
              style={(feature) =>
                transitRouteStyle(feature as GeoJSON.Feature)
              }
              onEachFeature={(feature, layer) => {
                if (!onRouteSelect) return;
                layer.on({
                  click: (e) => {
                    L.DomEvent.stopPropagation(e);
                    onRouteSelect(
                      (feature.properties ?? {}) as Record<string, unknown>,
                    );
                  },
                });
              }}
            />
          ) : null}
        </Pane>
        <Pane name="transitMapDensity" style={{ zIndex: MAP_LAYER_Z.density }}>
          {densityOverlay?.features.length ? (
            <GeoJSON
              key={`density-${densityOverlay.features.length}`}
              data={densityOverlay as unknown as GeoJSON.FeatureCollection}
              style={(feature) => densityChoroplethStyle(feature as GeoJSON.Feature)}
            />
          ) : null}
        </Pane>
        <Pane name="transitMapHex" style={{ zIndex: MAP_LAYER_Z.hex }}>
          {hexOverlay?.features.length ? (
            <GeoJSON
              key={`hex-${hexOverlay.features.length}`}
              data={hexOverlay as unknown as GeoJSON.FeatureCollection}
              style={() => ({
                color: "#fbbf24",
                weight: 1,
                opacity: 0.85,
                fillColor: "#fbbf24",
                fillOpacity: 0.2,
              })}
            />
          ) : null}
        </Pane>
        <Pane name="transitMapBlockGroups" style={{ zIndex: MAP_LAYER_Z.blockGroups }}>
          {blockGroupOverlay?.features.length ? (
            <GeoJSON
              key={`bg-${blockGroupOverlay.features.length}-${selectedGapKey ?? ""}`}
              data={blockGroupOverlay as unknown as GeoJSON.FeatureCollection}
              style={(feature) => blockGroupStyle(feature as GeoJSON.Feature)}
              onEachFeature={(feature, layer) =>
                attachGapClick(layer, feature as GeoJSON.Feature, (p) => onGapSelectRef.current?.(p))
              }
            />
          ) : null}
        </Pane>
        <Pane name="transitMapOverlay" style={{ zIndex: MAP_LAYER_Z.gapOverlay }}>
          {overlay?.features.length ? (
            <GeoJSON
              key={`${overlayLayerKey("overlay", overlay)}-${selectedGapKey ?? ""}-${overlayKeySuffix ?? ""}`}
              data={overlay as unknown as GeoJSON.FeatureCollection}
              style={(feature) => gapStyle(feature as GeoJSON.Feature)}
              onEachFeature={(feature, layer) =>
                attachOverlayInteractions(layer, feature as GeoJSON.Feature, {
                  onGapSelect: (p) => onGapSelectRef.current?.(p),
                  overlayTooltip,
                })
              }
            />
          ) : null}
        </Pane>
        <Pane name="transitMapCorridor" style={{ zIndex: MAP_LAYER_Z.corridor }}>
          {serviceCorridor?.features.length ? (
            <GeoJSON
              key={`corridor-${serviceCorridor.features.length}`}
              data={serviceCorridor as unknown as GeoJSON.FeatureCollection}
              style={() => ({
                color: "#0ea5e9",
                weight: 1,
                opacity: 0.5,
                fillColor: "#0ea5e9",
                fillOpacity: 0.05,
                dashArray: "4 4",
              })}
            />
          ) : null}
        </Pane>
        <Pane name="transitMapPlanningDestinations" style={{ zIndex: MAP_LAYER_Z.planningDestinations }}>
          {planningDestinations?.features.length ? (
            <GeoJSON
              key={`planning-${planningDestinations.features.length}-${reachabilityLayerKey(destinationReachability)}`}
              data={planningDestinations as unknown as GeoJSON.FeatureCollection}
              pointToLayer={(feature, latlng) => {
                const props = (feature.properties ?? {}) as Record<string, unknown>;
                const id = String(props.id ?? feature.id ?? "");
                const reachable = lookupDestinationReachability(
                  destinationReachability,
                  id,
                );
                const poiType = String(
                  (feature.properties as Record<string, unknown> | undefined)
                    ?.type ?? "",
                );
                return L.circleMarker(
                  latlng,
                  destinationPinStyle("planning", reachable, poiType),
                );
              }}
              onEachFeature={(feature, layer) =>
                attachDestinationClick(
                  layer,
                  feature as GeoJSON.Feature,
                  "planning",
                  onDestinationSelect,
                )
              }
            />
          ) : null}
        </Pane>
        <Pane name="transitMapCriticalInfrastructure" style={{ zIndex: MAP_LAYER_Z.criticalInfrastructure }}>
          {criticalInfrastructure?.features.length ? (
            <GeoJSON
              key={`critical-${criticalInfrastructure.features.length}-${reachabilityLayerKey(destinationReachability)}`}
              data={
                criticalInfrastructure as unknown as GeoJSON.FeatureCollection
              }
              pointToLayer={(feature, latlng) => {
                const props = (feature.properties ?? {}) as Record<string, unknown>;
                const id = String(props.id ?? feature.id ?? "");
                const reachable = lookupDestinationReachability(
                  destinationReachability,
                  id,
                );
                const poiType = String(
                  (feature.properties as Record<string, unknown> | undefined)
                    ?.type ?? "",
                );
                return L.circleMarker(
                  latlng,
                  destinationPinStyle("critical", reachable, poiType),
                );
              }}
              onEachFeature={(feature, layer) =>
                attachDestinationClick(
                  layer,
                  feature as GeoJSON.Feature,
                  "critical",
                  onDestinationSelect,
                )
              }
            />
          ) : null}
        </Pane>
        <Pane name="transitMapStops" style={{ zIndex: stopsPaneZ }}>
          {stopsOn && stops?.features.length ? (
            <GeoJSON
              key={`stops-${region.slug}-${stops.features.length}`}
              data={stops as unknown as GeoJSON.FeatureCollection}
              pointToLayer={(_feature, latlng) =>
                L.circleMarker(latlng, {
                  radius: 4,
                  color: "#2563eb",
                  fillColor: "#3b82f6",
                  fillOpacity: 0.95,
                  weight: 1,
                  interactive: interactiveStops,
                })
              }
            />
          ) : null}
        </Pane>
        <FlyToGeom
          geom={focusGeom ?? null}
          maxZoom={focusMaxZoom}
          trigger={focusGeomTrigger}
        />
        <FlyToRoutes trigger={flyToRoutesTrigger} routes={routes} />
        <FlyToHome trigger={flyToHomeTrigger} bounds={bounds} />
      </MapContainer>
      {!hideTransitToggles ? (
        <MapTransitLayerToggles
          routesEnabled={routesOn}
          stopsEnabled={stopsOn}
          onRoutesChange={setRoutesOnInternal}
          onStopsChange={setStopsOnInternal}
        />
      ) : null}
    </div>
  );
}
