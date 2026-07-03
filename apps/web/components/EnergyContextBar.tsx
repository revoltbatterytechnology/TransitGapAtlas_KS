"use client";

type Crumb = {
  key: string;
  label: string;
  value: string;
  onClear?: () => void;
};

export function EnergyContextBar({ crumbs }: { crumbs: Crumb[] }) {
  const active = crumbs.filter((c) => c.value);
  if (active.length === 0) {
    return (
      <p className="text-xs text-fg-muted">
        Pick a county or tract on the map to scope agencies and energy results.
      </p>
    );
  }
  return (
    <nav
      aria-label="Energy geographic context"
      className="flex flex-wrap items-center gap-1.5 text-xs"
    >
      {active.map((c, i) => (
        <span key={c.key} className="flex items-center gap-1.5">
          {i > 0 ? <span className="text-fg-dim">›</span> : null}
          <span className="inline-flex items-center gap-1 rounded-full border border-surface-border bg-surface-base px-2 py-0.5">
            <span className="text-fg-muted">{c.label}:</span>
            <span className="font-medium text-fg-secondary">{c.value}</span>
            {c.onClear ? (
              <button
                type="button"
                onClick={c.onClear}
                aria-label={`Clear ${c.label}`}
                className="ml-0.5 text-fg-dim hover:text-rose-600 dark:hover:text-rose-300"
              >
                ×
              </button>
            ) : null}
          </span>
        </span>
      ))}
    </nav>
  );
}
