"use client";

type Props = {
  geoMode: "county" | "tract";
  label: string | null;
  fipsOrGeoid: string | null;
  onClear: () => void;
};

export function EnergyGeoSelectionBanner({
  geoMode,
  label,
  fipsOrGeoid,
  onClear,
}: Props) {
  if (!fipsOrGeoid) {
    return (
      <p className="rounded-xl border border-dashed border-surface-border bg-white dark:bg-surface-raised px-4 py-3 text-sm text-fg-muted">
        Pick a {geoMode} on the map to scope agencies and energy results, or use{" "}
        <span className="font-medium text-fg-secondary">Clear</span> to hide
        counties/tracts and pick routes on the map.
      </p>
    );
  }

  const modeLabel = geoMode === "tract" ? "Tract" : "County";
  const displayName = label?.trim() || fipsOrGeoid;

  return (
    <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-emerald-200/90 bg-gradient-to-r from-emerald-50 via-teal-50/90 to-white px-4 py-3 shadow-sm shadow-emerald-900/[0.06] dark:border-emerald-800/50 dark:from-emerald-950/50 dark:via-teal-950/40 dark:to-surface-raised dark:shadow-black/20">
      <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
        <span className="inline-flex items-center rounded-full bg-emerald-600 px-2.5 py-0.5 text-[10px] font-bold uppercase tracking-wider text-white shadow-sm">
          {modeLabel}
        </span>
        <span className="truncate text-lg font-semibold tracking-tight text-emerald-950 dark:text-emerald-100">
          {displayName}
        </span>
        {label && label !== fipsOrGeoid ? (
          <code className="rounded-md bg-white/70 px-2 py-0.5 font-mono text-[11px] text-emerald-800/90 dark:bg-black/20 dark:text-emerald-200/90">
            {fipsOrGeoid}
          </code>
        ) : null}
      </div>
      <button
        type="button"
        onClick={onClear}
        className="shrink-0 rounded-full border border-emerald-300/80 bg-white/80 px-3 py-1 text-[11px] font-semibold uppercase tracking-wide text-emerald-800 transition hover:border-emerald-500 hover:bg-white dark:border-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-100 dark:hover:bg-emerald-900/50"
      >
        Clear
      </button>
    </div>
  );
}
