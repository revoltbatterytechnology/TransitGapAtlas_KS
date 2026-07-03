"use client";

import { useMemo } from "react";
import useSWR from "swr";
import { TransitMap, type GapFeatureSelectPayload } from "@/components/MapClient";
import {
  fetchCensusChoropleth,
  type FeatureCollection,
} from "@/lib/api";

export type GeoMode = "county" | "tract";

type Props = {
  stateFips: string | undefined;
  censusYear: number;
  mode: GeoMode;
  selectedRouteKey?: string | null;
  routeFocusGeom?: FeatureCollection | null;
  selectedCounty: string | null;
  selectedTract: string | null;
  /** GTFS import snapshot the drawn routes are scoped to (matches the results table). */
  feedImportId?: string | null;
  /** When set, only the selected agency's routes are drawn. */
  selectedAgencyId?: string | null;
  /** Increment to trigger map fly-to current agency routes. */
  flyToRoutesTrigger?: number | null;
  /** Increment to trigger map fly-to state home bounds. */
  flyToHomeTrigger?: number | null;
  /** Increment to re-run fly-to the focused route geometry. */
  routeFocusTrigger?: number | null;
  onSelectCounty: (countyFips: string, name?: string | null) => void;
  onSelectTract: (tractGeoid: string) => void;
  /** Called when the user taps the already-selected county/tract to deselect it. */
  onClearGeo?: () => void;
  onRouteSelect?: (properties: Record<string, unknown>) => void;
  showGeoOverlay?: boolean;
};

function featureGeoid(props: Record<string, unknown> | undefined): string | null {
  if (!props) return null;
  const g = props.geoid;
  return typeof g === "string" ? g : null;
}

export function EnergyGeoMapPanel({
  stateFips,
  censusYear,
  mode,
  selectedRouteKey = null,
  routeFocusGeom = null,
  selectedCounty,
  selectedTract,
  feedImportId = null,
  selectedAgencyId = null,
  flyToRoutesTrigger = null,
  flyToHomeTrigger = null,
  routeFocusTrigger = null,
  onSelectCounty,
  onSelectTract,
  onClearGeo,
  onRouteSelect,
  showGeoOverlay = true,
}: Props) {
  const { data: choropleth } = useSWR<FeatureCollection>(
    stateFips && censusYear >= 2010
      ? ["energy-choropleth", stateFips, censusYear, mode]
      : null,
    () =>
      fetchCensusChoropleth(stateFips as string, "population_density", {
        vintage: censusYear,
        geoType: mode === "county" ? "county" : "tract",
      }),
  );

  const featureGeoidForMode = (
    props: Record<string, unknown> | undefined,
  ): string | null => {
    if (!props) return null;
    if (mode === "county") {
      const county =
        typeof props.county_fips === "string"
          ? props.county_fips
          : typeof props.geoid === "string"
            ? props.geoid.slice(0, 5)
            : null;
      return county;
    }
    return featureGeoid(props);
  };

  const isSelected = (geoid: string | null): boolean => {
    if (!geoid) return false;
    if (mode === "tract") return selectedTract === geoid;
    return selectedCounty === geoid;
  };

  const geoFocusGeom = useMemo(() => {
    if (!choropleth?.features.length) return null;
    const matches = choropleth.features.filter((f) =>
      isSelected(
        featureGeoidForMode(f.properties as Record<string, unknown>),
      ),
    );
    if (!matches.length) return null;
    return { type: "FeatureCollection", features: matches } as FeatureCollection;
  }, [choropleth, mode, selectedCounty, selectedTract]);

  const mapFocusGeom = routeFocusGeom ?? geoFocusGeom;
  const mapFocusMaxZoom = routeFocusGeom ? 14 : mode === "tract" ? 12 : 9;

  const handleSelect = (payload: GapFeatureSelectPayload) => {
    const props = payload.properties;
    if (mode === "tract") {
      const geoid = featureGeoid(props);
      if (!geoid) return;
      if (geoid === selectedTract) { onClearGeo?.(); return; }
      onSelectTract(geoid);
      return;
    }
    const county = featureGeoidForMode(props);
    if (!county) return;
    if (county === selectedCounty) { onClearGeo?.(); return; }
    const name = typeof props.name === "string" ? props.name.trim() : null;
    onSelectCounty(county, name);
  };

  return (
    <div className="energy-geo-map h-[min(70vh,560px)] [&_.leaflet-interactive:focus]:outline-none [&_.leaflet-interactive:focus-visible]:outline-none">
      <TransitMap
        fill
        feedImportId={feedImportId}
        selectedRouteKey={selectedRouteKey}
        onRouteSelect={onRouteSelect}
        flyToHomeTrigger={flyToHomeTrigger}
        focusGeomTrigger={routeFocusTrigger}
        showStops
        interactiveStops={false}
        overlay={showGeoOverlay ? (choropleth ?? null) : null}
        overlayStyle={(feature) => {
          const geoid = featureGeoidForMode(
            feature.properties as Record<string, unknown>,
          );
          const selected = isSelected(geoid);
          if (selected) {
            return {
              stroke: false,
              fillColor: "#14b8a6",
              fillOpacity: 0.38,
            };
          }
          return {
            color: "#94a3b8",
            weight: 0.5,
            opacity: 0.6,
            fillColor: "#cbd5e1",
            fillOpacity: 0.12,
          };
        }}
        overlayTooltip={(feature) => {
          const props = feature.properties as Record<string, unknown>;
          const geoid = featureGeoidForMode(props);
          if (!geoid) return null;
          if (mode === "tract") return `Tract ${geoid}`;
          const name =
            typeof props.name === "string" ? props.name.trim() : "";
          return name ? `${name} (${geoid})` : `County ${geoid}`;
        }}
        onGapSelect={showGeoOverlay ? handleSelect : undefined}
        focusGeom={mapFocusGeom}
        focusMaxZoom={mapFocusMaxZoom}
      />
    </div>
  );
}
