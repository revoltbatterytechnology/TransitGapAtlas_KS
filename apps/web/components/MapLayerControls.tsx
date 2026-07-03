"use client";

import type { ReactNode } from "react";

type LayerToggleProps = {
  checked: boolean;
  onChange: (enabled: boolean) => void;
  swatch: ReactNode;
  label: string;
};

function LayerToggle({ checked, onChange, swatch, label }: LayerToggleProps) {
  return (
    <label className="inline-flex cursor-pointer items-center gap-1.5 text-fg-secondary">
      <input
        type="checkbox"
        checked={checked}
        onChange={(e) => onChange(e.target.checked)}
        className="h-3 w-3"
      />
      {swatch}
      {label}
    </label>
  );
}

export type MapLayerState = {
  stops: boolean;
  routes: boolean;
  populationDensity: boolean;
  criticalDest: boolean;
  intercityHubs: boolean;
};

export type MapLayerControlsProps = {
  stopsEnabled: boolean;
  routesEnabled: boolean;
  populationDensityEnabled: boolean;
  criticalDestEnabled: boolean;
  intercityHubsEnabled: boolean;
  onStopsChange: (enabled: boolean) => void;
  onRoutesChange: (enabled: boolean) => void;
  onPopulationDensityChange: (enabled: boolean) => void;
  onCriticalDestChange: (enabled: boolean) => void;
  onIntercityHubsChange: (enabled: boolean) => void;
};

type MapLayerControlsGroupedProps = {
  layers: MapLayerState;
  onChange: (layers: MapLayerState) => void;
};

function isGroupedProps(
  props: MapLayerControlsProps | MapLayerControlsGroupedProps,
): props is MapLayerControlsGroupedProps {
  return "layers" in props;
}

export function MapLayerControls(
  props: MapLayerControlsProps | MapLayerControlsGroupedProps,
) {
  const {
    stopsEnabled,
    routesEnabled,
    populationDensityEnabled,
    criticalDestEnabled,
    intercityHubsEnabled,
    onStopsChange,
    onRoutesChange,
    onPopulationDensityChange,
    onCriticalDestChange,
    onIntercityHubsChange,
  } = isGroupedProps(props)
    ? {
        stopsEnabled: props.layers.stops,
        routesEnabled: props.layers.routes,
        populationDensityEnabled: props.layers.populationDensity,
        criticalDestEnabled: props.layers.criticalDest,
        intercityHubsEnabled: props.layers.intercityHubs,
        onStopsChange: (enabled: boolean) =>
          props.onChange({ ...props.layers, stops: enabled }),
        onRoutesChange: (enabled: boolean) =>
          props.onChange({ ...props.layers, routes: enabled }),
        onPopulationDensityChange: (enabled: boolean) =>
          props.onChange({ ...props.layers, populationDensity: enabled }),
        onCriticalDestChange: (enabled: boolean) =>
          props.onChange({ ...props.layers, criticalDest: enabled }),
        onIntercityHubsChange: (enabled: boolean) =>
          props.onChange({ ...props.layers, intercityHubs: enabled }),
      }
    : props;
  return (
    <div className="pointer-events-auto absolute bottom-3 left-3 z-[500] flex flex-wrap items-center gap-3 rounded-md border border-surface-border bg-surface-raised/95 px-3 py-2 text-[11px] shadow-md backdrop-blur-sm">
      <LayerToggle
        checked={routesEnabled}
        onChange={onRoutesChange}
        label="Routes"
        swatch={
          <span
            className="inline-block h-2 w-5 rounded-sm"
            style={{ backgroundColor: "#7c3aed" }}
          />
        }
      />
      <LayerToggle
        checked={stopsEnabled}
        onChange={onStopsChange}
        label="Bus stops"
        swatch={
          <span
            className="inline-block h-2.5 w-2.5 rounded-full"
            style={{ backgroundColor: "#3b82f6" }}
          />
        }
      />
    </div>
  );
}
