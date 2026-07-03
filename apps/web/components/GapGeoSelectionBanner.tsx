"use client";

type Props = {
  geoLevel: "county" | "tract" | "block group";
  label: string;
  code: string | null;
  onClear: () => void;
};

const LEVEL_LABEL: Record<Props["geoLevel"], string> = {
  county: "County",
  tract: "Tract",
  "block group": "Block group",
};

export function GapGeoSelectionBanner({ geoLevel, label, code, onClear }: Props) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-emerald-200/90 bg-gradient-to-r from-emerald-50 via-teal-50/90 to-white px-4 py-3 shadow-sm shadow-emerald-900/[0.06] dark:border-emerald-800/50 dark:from-emerald-950/50 dark:via-teal-950/40 dark:to-surface-raised dark:shadow-black/20">
      <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
        <span className="inline-flex items-center rounded-full bg-emerald-600 px-2.5 py-0.5 text-[10px] font-bold uppercase tracking-wider text-white shadow-sm">
          {LEVEL_LABEL[geoLevel]}
        </span>
        <span className="truncate text-base font-semibold tracking-tight text-emerald-950 dark:text-emerald-100">
          Showing {label} only
        </span>
        {code && code !== label ? (
          <code className="rounded-md bg-white/70 px-2 py-0.5 font-mono text-[11px] text-emerald-800/90 dark:bg-black/20 dark:text-emerald-200/90">
            {code}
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
