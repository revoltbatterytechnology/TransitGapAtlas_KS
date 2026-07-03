"use client";

type Props = {
  routesEnabled: boolean;
  stopsEnabled: boolean;
  onRoutesChange: (enabled: boolean) => void;
  onStopsChange: (enabled: boolean) => void;
};

export function MapTransitLayerToggles({
  routesEnabled,
  stopsEnabled,
  onRoutesChange,
  onStopsChange,
}: Props) {
  return (
    <div className="pointer-events-auto absolute bottom-3 left-3 z-[500] flex flex-wrap items-center gap-3 rounded-md border border-surface-border bg-surface-raised/95 px-3 py-2 text-[11px] shadow-md backdrop-blur-sm">
      <label className="inline-flex cursor-pointer items-center gap-1.5 text-fg-secondary">
        <input
          type="checkbox"
          checked={routesEnabled}
          onChange={(e) => onRoutesChange(e.target.checked)}
          className="h-3 w-3"
        />
        <span
          className="inline-block h-2 w-5 rounded-sm"
          style={{ backgroundColor: "#7c3aed" }}
        />
        Routes
      </label>
      <label className="inline-flex cursor-pointer items-center gap-1.5 text-fg-secondary">
        <input
          type="checkbox"
          checked={stopsEnabled}
          onChange={(e) => onStopsChange(e.target.checked)}
          className="h-3 w-3"
        />
        <span
          className="inline-block h-2.5 w-2.5 rounded-full"
          style={{ backgroundColor: "#3b82f6" }}
        />
        Bus stops
      </label>
    </div>
  );
}
