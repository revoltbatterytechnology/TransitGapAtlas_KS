"use client";

import { useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { GeoJSON, MapContainer, Pane, TileLayer, useMap } from "react-leaflet";
import L, { type LatLngBoundsExpression } from "leaflet";
import useSWR from "swr";
import { API_BASE_URL, type FeatureCollection } from "@/lib/api";
import { MAP_TILE_DARK, MAP_TILE_LIGHT } from "@/lib/mapTiles";
import {
  bboxToLeafletBounds,
  bboxToQueryParam,
} from "@/lib/regions";
import { useRegion } from "@/lib/useRegion";
import { useStateScope } from "@/lib/useStateScope";
import { MapTransitLayerToggles } from "@/components/MapTransitLayerToggles";
import { useDarkModeClass } from "@/components/useDarkModeClass";

function FlyToSelection({
  trigger,
  selectedKey,
  routesLayerRef,
  homeBounds,
}: {
  trigger: number;
  selectedKey: string | null;
  routesLayerRef: RefObject<L.GeoJSON | null>;
  homeBounds: L.LatLngBoundsExpression;
}) {
  const map = useMap();
  const firedRef = useRef(0);
  useEffect(() => {
    if (!trigger || trigger === firedRef.current) return;
    firedRef.current = trigger;

    if (selectedKey) {
      const layer = routesLayerRef.current;
      if (!layer) return;
      const selectedFeatures: GeoJSON.Feature[] = [];
      layer.eachLayer((leafletLayer) => {
        const f = (leafletLayer as L.GeoJSON & { feature?: GeoJSON.Feature })
          .feature;
        if (!f) return;
        const props = f.properties as RouteProps;
        if (routeSelectionKey(props) === selectedKey) {
          selectedFeatures.push(f);
        }
      });
      if (!selectedFeatures.length) return;
      try {
        const fc: GeoJSON.FeatureCollection = {
          type: "FeatureCollection",
          features: selectedFeatures,
        };
        const tmp = L.geoJSON(fc);
        const bounds = tmp.getBounds();
        if (bounds.isValid()) {
          map.flyToBounds(bounds, {
            padding: [40, 40],
            maxZoom: 13,
            duration: 0.65,
          });
        }
      } catch {
        /* ignore malformed geometry */
      }
      return;
    }

    map.flyToBounds(homeBounds as L.LatLngBounds, {
      padding: [20, 20],
      maxZoom: 9,
      duration: 0.65,
    });
  }, [map, trigger, selectedKey, homeBounds, routesLayerRef]);
  return null;
}
type RouteProps = {
  feed_id: string;
  feed_import_id: string | null;
  shape_id: string;
  route_id: string;
  agency_id: string | null;
  short_name: string | null;
  long_name: string | null;
  route_type: number | null;
  color: string | null;
  route_market_segment: string | null;
  route_market_confidence: number | null;
  trip_count: number;
  stop_count: number;
  weekly_trips_estimated?: number;
  max_shape_length_km?: number;
  distance_segment_hint?: string | null;
};

type StopTier = "local" | "major" | "hub";

type StopProps = {
  feed_id: string;
  stop_id: string;
  name: string | null;
  stop_code: string | null;
  visit_count: number;
  route_count: number;
  importance_tier: StopTier;
};

export type SelectedRouteSummary = {
  key: string;
  feed_id: string;
  feed_import_id: string | null;
  route_id: string;
  agency_id: string | null;
  short_name: string | null;
  long_name: string | null;
  route_type: number | null;
  trip_count: number;
  stop_count: number;
  route_market_segment: string | null;
  weekly_trips_estimated?: number;
  max_shape_length_km?: number;
  distance_segment_hint?: string | null;
};

type Props = {
  selectedKey: string | null;
  onSelectRoute: (route: SelectedRouteSummary) => void;
  feedImportId: string | null;
};

const fetcher = (url: string) => fetch(url).then((r) => r.json());

function routePaletteKey(p: { feed_id: string; route_id: string }): string {
  return `${p.feed_id}:${p.route_id}`;
}

function routeSelectionKey(p: RouteProps): string {
  const fi = (p.feed_import_id ?? "").trim();
  return `${p.feed_id}:${fi}:${p.route_id}`;
}

function gtfsHex(c: string | null | undefined): string | null {
  if (!c) return null;
  const t = c.trim().replace(/^#/, "");
  if (!/^[0-9a-fA-F]{6}$/.test(t)) return null;
  return `#${t.toLowerCase()}`;
}

function routeLineRelativeLuminance(hex: string): number {
  const t = hex.replace("#", "");
  const r = parseInt(t.slice(0, 2), 16) / 255;
  const g = parseInt(t.slice(2, 4), 16) / 255;
  const b = parseInt(t.slice(4, 6), 16) / 255;
  const lin = (c: number) =>
    c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
}

function isBrightRouteLineHex(hex: string): boolean {
  const ban = new Set([
    "#000000",
    "#ffffff",
    "#fefefe",
    "#fffffe",
    "#f0f0f0",
    "#0a0a0a",
  ]);
  if (ban.has(hex)) return false;
  const L = routeLineRelativeLuminance(hex);
  return L > 0.2 && L < 0.82;
}

function hashHsl(key: string): string {
  let h = 0;
  for (let i = 0; i < key.length; i++) {
    h = (h * 31 + key.charCodeAt(i)) >>> 0;
  }
  return `hsl(${h % 360}, 82%, 54%)`;
}

const ROUTE_LINE_FALLBACK = "#34d399";

const STOP_TIER_STYLE: Record<StopTier, { color: string; radius: number }> = {
  local: { color: "#22c55e", radius: 3 },
  major: { color: "#3b82f6", radius: 4.5 },
  hub: { color: "#ef4444", radius: 6 },
};

const HTML_ESCAPE: Record<string, string> = {
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;",
};

function escapeHtml(s: string): string {
  return s.replace(/[&<>"']/g, (c) => HTML_ESCAPE[c] ?? c);
}

function titleCase(s: string): string {
  return s.replace(/^./, (c) => c.toUpperCase());
}

function routeTooltipHtml(p: RouteProps): string {
  const name = p.short_name || p.long_name || p.route_id;
  const sub = p.short_name && p.long_name ? p.long_name : null;
  const segment = p.route_market_segment ? titleCase(p.route_market_segment) : null;
  const wt =
    typeof p.weekly_trips_estimated === "number" && p.weekly_trips_estimated > 0
      ? `~${Math.round(p.weekly_trips_estimated)} trips/wk (cal)`
      : null;
  const km =
    typeof p.max_shape_length_km === "number" && p.max_shape_length_km > 0
      ? `${p.max_shape_length_km.toFixed(1)} km shape`
      : null;
  return [
    `<div class="text-sm font-semibold text-fg-display">${escapeHtml(name)}</div>`,
    sub ? `<div class="text-xs text-fg-soft">${escapeHtml(sub)}</div>` : "",
    segment
      ? `<div class="text-[10px] font-medium uppercase tracking-wider text-emerald-700 dark:text-emerald-300">${escapeHtml(segment)}</div>`
      : "",
    wt ? `<div class="text-[10px] text-fg-subtle">${escapeHtml(wt)}</div>` : "",
    km ? `<div class="text-[10px] text-fg-muted">${escapeHtml(km)}</div>` : "",
  ].join("");
}

function stopTooltipHtml(p: StopProps): string {
  const name = p.name ? escapeHtml(p.name) : "Stop";
  const visits = `${p.visit_count} visit${p.visit_count === 1 ? "" : "s"}`;
  const routes = `${p.route_count} route${p.route_count === 1 ? "" : "s"}`;
  return `<div class="text-xs"><div class="font-medium text-fg-display">${name}</div><div class="text-fg-soft">${routes} · ${visits}</div></div>`;
}

export function OverviewRouteDemoMap({
  selectedKey,
  onSelectRoute,
  feedImportId,
}: Props) {
  const darkMap = useDarkModeClass();
  const tileUrl = darkMap ? MAP_TILE_DARK : MAP_TILE_LIGHT;
  const { region } = useRegion();
  const { fips: stateFips } = useStateScope();
  const bboxParam = bboxToQueryParam(region.bbox);
  const bounds = bboxToLeafletBounds(region.bbox) as LatLngBoundsExpression;
  const qsBase = new URLSearchParams({ bbox: bboxParam });
  qsBase.set("limit", "2000");
  if (feedImportId) qsBase.set("feed_import_id", feedImportId);
  if (stateFips && !feedImportId) qsBase.set("state_fips", stateFips);
  const qs = qsBase.toString();
  const qsStops = (() => {
    const p = new URLSearchParams({ bbox: bboxParam });
    p.set("limit", "4000");
    if (feedImportId) p.set("feed_import_id", feedImportId);
    if (stateFips && !feedImportId) p.set("state_fips", stateFips);
    return p.toString();
  })();

  const [hoveredKey, setHoveredKey] = useState<string | null>(null);
  const [routesOn, setRoutesOn] = useState(true);
  const [stopsOn, setStopsOn] = useState(true);

  const { data: routes, error: routesError } = useSWR<FeatureCollection>(
    routesOn ? ([`${API_BASE_URL}/routes?${qs}`, region.slug] as const) : null,
    ([url]) => fetcher(url),
  );
  const { data: stops, error: stopsError } = useSWR<FeatureCollection>(
    stopsOn
      ? ([`${API_BASE_URL}/stops?${qsStops}`, region.slug] as const)
      : null,
    ([url]) => fetcher(url),
  );
  const error = routesError ?? stopsError;

  const routeColors = useMemo(() => {
    const map = new Map<string, string>();
    if (!routes) return map;
    for (const f of routes.features) {
      const p = f.properties as unknown as RouteProps;
      const k = routePaletteKey(p);
      if (map.has(k)) continue;
      const raw = gtfsHex(p.color);
      const lineColor =
        raw && isBrightRouteLineHex(raw) ? raw : hashHsl(k);
      map.set(k, lineColor);
    }
    return map;
  }, [routes]);

  const routesLayerRef = useRef<L.GeoJSON | null>(null);
  const onSelectRouteRef = useRef(onSelectRoute);
  useEffect(() => {
    onSelectRouteRef.current = onSelectRoute;
  }, [onSelectRoute]);

  const [flyTrigger, setFlyTrigger] = useState(0);
  useEffect(() => {
    setFlyTrigger((t) => t + 1);
  }, [selectedKey]);

  function styleFor(p: RouteProps): L.PathOptions {
    const pk = routePaletteKey(p);
    const sk = routeSelectionKey(p);
    const color = routeColors.get(pk) ?? ROUTE_LINE_FALLBACK;
    const isSelected = selectedKey === sk;
    const isHovered = hoveredKey === sk;
    const anySelected = selectedKey !== null;
    if (isSelected) return { color, weight: 5, opacity: 1 };
    if (isHovered) return { color, weight: 4, opacity: 0.95 };
    return {
      color,
      weight: anySelected ? 2 : 2.5,
      opacity: anySelected ? 0.25 : 0.85,
    };
  }

  useEffect(() => {
    const layer = routesLayerRef.current;
    if (!layer) return;
    let selectedLayer: L.Path | null = null;
    layer.eachLayer((leafletLayer) => {
      const f = (leafletLayer as L.GeoJSON & { feature?: GeoJSON.Feature })
        .feature;
      if (!f) return;
      const props = f.properties as RouteProps;
      const path = leafletLayer as L.Path;
      path.setStyle(styleFor(props));
      if (selectedKey && routeSelectionKey(props) === selectedKey) {
        selectedLayer = path;
      }
    });
    if (selectedLayer) (selectedLayer as L.Path).bringToFront();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedKey, hoveredKey, routes, routeColors]);

  return (
    <div className="relative h-[min(70vh,560px)] w-full overflow-hidden rounded-lg bg-surface-raised shadow-lg shadow-black/[0.08] dark:shadow-black/40">
      {error ? (
        <div className="absolute inset-0 z-[400] flex items-center justify-center bg-surface-base/95 text-sm text-rose-700 dark:text-rose-400">
          {(error as Error).message}
        </div>
      ) : null}
      <MapContainer
        key={region.slug}
        center={region.center as [number, number]}
        zoom={region.zoom}
        bounds={bounds}
        scrollWheelZoom
        style={{ height: "100%", width: "100%" }}
      >
        <TileLayer
          key={tileUrl}
          attribution="&copy; OpenStreetMap &copy; CARTO"
          url={tileUrl}
        />
        <Pane name="overviewMapRoutes" style={{ zIndex: 390 }}>
          {routesOn && routes?.features.length ? (
            <GeoJSON
              key={`routes-${region.slug}-${feedImportId ?? "all"}-${routes.features.length}`}
              ref={(instance) => {
                routesLayerRef.current = (instance as unknown as L.GeoJSON) ?? null;
              }}
              data={routes as unknown as GeoJSON.FeatureCollection}
              style={(f) =>
                styleFor((f?.properties as RouteProps) ?? ({} as RouteProps))
              }
              onEachFeature={(feature, layer) => {
                const p = feature.properties as RouteProps;
                const sk = routeSelectionKey(p);
                layer.bindTooltip(routeTooltipHtml(p), {
                  sticky: true,
                  direction: "top",
                  opacity: 0.95,
                });
                layer.on({
                  mouseover: () => setHoveredKey(sk),
                  mouseout: () => setHoveredKey(null),
                  click: () => {
                    onSelectRouteRef.current({
                      key: sk,
                      feed_id: p.feed_id,
                      feed_import_id: p.feed_import_id ?? null,
                      route_id: p.route_id,
                      agency_id: p.agency_id,
                      short_name: p.short_name,
                      long_name: p.long_name,
                      route_type: p.route_type,
                      trip_count: p.trip_count,
                      stop_count: p.stop_count,
                      route_market_segment: p.route_market_segment,
                      weekly_trips_estimated: p.weekly_trips_estimated,
                      max_shape_length_km: p.max_shape_length_km,
                      distance_segment_hint: p.distance_segment_hint ?? null,
                    });
                  },
                });
              }}
            />
          ) : null}
        </Pane>
        <Pane name="overviewMapStops" style={{ zIndex: 420 }}>
          {stopsOn && stops?.features.length ? (
            <GeoJSON
              key={`stops-${region.slug}-${feedImportId ?? "all"}-${stops.features.length}`}
              data={stops as unknown as GeoJSON.FeatureCollection}
              pointToLayer={(feature, latlng) => {
                const p = feature.properties as StopProps;
                const tier: StopTier = (p.importance_tier ?? "local") as StopTier;
                const cfg = STOP_TIER_STYLE[tier] ?? STOP_TIER_STYLE.local;
                return L.circleMarker(latlng, {
                  radius: cfg.radius,
                  color: cfg.color,
                  fillColor: cfg.color,
                  fillOpacity: 0.95,
                  weight: 0,
                });
              }}
              onEachFeature={(feature, layer) => {
                const p = feature.properties as StopProps;
                layer.bindTooltip(stopTooltipHtml(p), {
                  direction: "top",
                  opacity: 0.95,
                });
              }}
            />
          ) : null}
        </Pane>
        <FlyToSelection
          trigger={flyTrigger}
          selectedKey={selectedKey}
          routesLayerRef={routesLayerRef}
          homeBounds={bounds}
        />
      </MapContainer>
      <MapTransitLayerToggles
        routesEnabled={routesOn}
        stopsEnabled={stopsOn}
        onRoutesChange={setRoutesOn}
        onStopsChange={setStopsOn}
      />
    </div>
  );
}
