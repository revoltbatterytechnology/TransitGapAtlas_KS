"use client";

import { useStateScope, useStateScopeValue, StateScopeContext } from "@/lib/useStateScope";

export function StateScopeProvider({ children }: { children: React.ReactNode }) {
  const value = useStateScopeValue();
  return (
    <StateScopeContext.Provider value={value}>
      {children}
    </StateScopeContext.Provider>
  );
}

export function StateSelector() {
  const { fips, states, isLoading, setStateFips } = useStateScope();
  if (isLoading && states.length === 0) {
    return (
      <span className="text-xs font-medium text-fg-muted">Loading states…</span>
    );
  }
  if (!states.length) return null;
  return (
    <label className="flex items-center gap-2 text-xs font-medium text-fg-muted">
      <span className="uppercase tracking-[0.18em]">State</span>
      <select
        value={fips}
        onChange={(e) => setStateFips(e.target.value)}
        className="rounded-md border border-surface-border bg-surface-base px-2 py-1 text-sm font-medium text-fg"
      >
        {states.map((s) => (
          <option key={s.code} value={s.fips}>
            {s.code} — {s.name}
          </option>
        ))}
      </select>
    </label>
  );
}
