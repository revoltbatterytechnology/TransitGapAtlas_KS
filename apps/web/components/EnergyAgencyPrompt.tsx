"use client";

type Props = {
  /** Name of the currently selected agency, or null when none is selected. */
  agencyName: string | null;
  /** Open + scroll the user to the Agencies section. */
  onNavigateToAgencies: () => void;
  /** Clear the active agency selection. */
  onClear: () => void;
};

/**
 * Shown beneath the map once a county/tract is in scope. Invites the user to
 * pick an agency, then flips to a blue-green status block naming the active one.
 */
export function EnergyAgencyPrompt({
  agencyName,
  onNavigateToAgencies,
  onClear,
}: Props) {
  if (agencyName) {
    return (
      <div className="animate-fade-slide-in flex flex-wrap items-center justify-between gap-3 rounded-xl border border-cyan-300/80 bg-gradient-to-r from-sky-50 via-cyan-50 to-teal-50/80 px-4 py-3 shadow-sm shadow-cyan-900/[0.06] dark:border-cyan-700/50 dark:from-sky-950/50 dark:via-cyan-950/40 dark:to-teal-950/30 dark:shadow-black/20">
        <div className="flex min-w-0 items-center gap-x-3 gap-y-1">
          <span className="inline-flex items-center rounded-full bg-gradient-to-r from-sky-500 to-teal-500 px-2.5 py-0.5 text-[10px] font-bold uppercase tracking-wider text-white shadow-sm">
            Agency
          </span>
          <span className="truncate text-sm font-semibold tracking-tight text-sky-950 dark:text-sky-100">
            Selected Agency: {agencyName}
          </span>
        </div>
        <button
          type="button"
          onClick={onClear}
          className="shrink-0 rounded-full border border-cyan-300/80 bg-white/80 px-3 py-1 text-[11px] font-semibold uppercase tracking-wide text-cyan-800 transition hover:border-cyan-500 hover:bg-white dark:border-cyan-700 dark:bg-cyan-950/40 dark:text-cyan-100 dark:hover:bg-cyan-900/50"
        >
          Clear
        </button>
      </div>
    );
  }

  return (
    <button
      type="button"
      onClick={onNavigateToAgencies}
      className="group flex w-full items-center gap-2 rounded-xl border border-dashed border-teal-300/80 bg-teal-50/40 px-4 py-3 text-left text-sm text-teal-800 transition hover:border-teal-500 hover:bg-teal-50 dark:border-teal-800/60 dark:bg-teal-950/20 dark:text-teal-200 dark:hover:bg-teal-950/40"
    >
      <span className="font-medium">
        Want to view data for a specific agency? Go to the Agencies section and
        select one.
      </span>
      <span
        aria-hidden
        className="ml-auto shrink-0 text-base font-bold leading-none transition-transform group-hover:translate-y-0.5"
      >
        ↓
      </span>
    </button>
  );
}
