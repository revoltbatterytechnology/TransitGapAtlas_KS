"use client";

import {
  OrganizationScopeContext,
  useOrganizationScope,
  useOrganizationScopeValue,
} from "@/lib/useOrganizationScope";

export function OrganizationScopeProvider({
  children,
}: {
  children: React.ReactNode;
}) {
  const value = useOrganizationScopeValue();
  return (
    <OrganizationScopeContext.Provider value={value}>
      {children}
    </OrganizationScopeContext.Provider>
  );
}

export function OrganizationSelector() {
  const { id, organizations, isLoading, setOrganizationId } =
    useOrganizationScope();
  if (isLoading && organizations.length === 0) {
    return (
      <span className="text-xs font-medium text-fg-muted">Loading orgs…</span>
    );
  }
  if (!organizations.length) return null;
  return (
    <label className="flex items-center gap-2 text-xs font-medium text-fg-muted">
      <span className="uppercase tracking-[0.18em]">Org</span>
      <select
        value={id ?? ""}
        onChange={(e) => setOrganizationId(e.target.value)}
        className="max-w-[12rem] rounded-md border border-surface-border bg-surface-base px-2 py-1 text-sm font-medium text-fg"
      >
        {organizations.map((o) => (
          <option key={o.id} value={o.id}>
            {o.name}
          </option>
        ))}
      </select>
    </label>
  );
}
