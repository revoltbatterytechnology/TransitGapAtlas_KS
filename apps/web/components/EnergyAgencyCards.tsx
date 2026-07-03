"use client";

import useSWR from "swr";
import {
  fetchAgenciesGeo,
  type AgencyGeoCard,
} from "@/lib/api";

type Props = {
  feedImportIds: string[];
  censusYear: number;
  stateFips?: string;
  countyFips: string | null;
  tractGeoid: string | null;
  selectedAgencyId?: string | null;
  /** When set, only this agency is shown (route-scoped view). */
  agencyFilterId?: string | null;
  onSelectAgency?: (agencyId: string, name: string) => void;
};

function mergeAgencyGeoCards(cards: AgencyGeoCard[]): AgencyGeoCard[] {
  const byId = new Map<string, AgencyGeoCard>();
  for (const card of cards) {
    const existing = byId.get(card.id);
    if (!existing) {
      byId.set(card.id, card);
      continue;
    }
    byId.set(card.id, {
      ...existing,
      route_count: existing.route_count + card.route_count,
      counties_served: [
        ...new Set([...existing.counties_served, ...card.counties_served]),
      ],
      tracts_served: [
        ...new Set([...existing.tracts_served, ...card.tracts_served]),
      ],
      cache_hit: existing.cache_hit && card.cache_hit,
    });
  }
  return [...byId.values()].sort((a, b) => a.name.localeCompare(b.name));
}

export function EnergyAgencyCards({
  feedImportIds,
  censusYear,
  stateFips,
  countyFips,
  tractGeoid,
  selectedAgencyId = null,
  agencyFilterId = null,
  onSelectAgency,
}: Props) {
  const sortedImportIds = [...feedImportIds].sort();
  const key =
    sortedImportIds.length > 0 && censusYear >= 2010
      ? [
          "agencies-geo",
          ...sortedImportIds,
          censusYear,
          stateFips ?? "",
          countyFips ?? "",
          tractGeoid ?? "",
        ]
      : null;

  const { data, error, isLoading } = useSWR(key, async () => {
    const batches = await Promise.all(
      sortedImportIds.map((feedImportId) =>
        fetchAgenciesGeo({
          feedImportId,
          censusYear,
          stateFips,
          countyFips: countyFips ?? undefined,
          tractGeoid: tractGeoid ?? undefined,
        }),
      ),
    );
    return mergeAgencyGeoCards(batches.flat());
  });

  if (!sortedImportIds.length) {
    return (
      <p className="text-sm text-fg-muted">
        No succeeded energy runs yet — queue a FASTSim run under Settings · Energy
        runs.
      </p>
    );
  }
  if (censusYear < 2010) {
    return (
      <p className="text-sm text-fg-muted">Loading census vintage…</p>
    );
  }
  if (isLoading) {
    return (
      <p className="text-sm text-fg-muted">
        Building geographic coverage… (first run for this import + census year may
        take a few seconds while census geometry loads).
      </p>
    );
  }
  if (error) {
    return (
      <p className="text-sm text-rose-700 dark:text-rose-400">
        Failed to load agencies: {(error as Error).message}
      </p>
    );
  }
  if (!data || data.length === 0) {
    return (
      <p className="text-sm text-fg-muted">
        No agencies serve the selected geography in this import.
      </p>
    );
  }

  const selectable = Boolean(onSelectAgency);
  const displayData = agencyFilterId ? data.filter((c) => c.id === agencyFilterId) : data;

  return (
    <div className="space-y-2">
      <div className="overflow-hidden rounded-2xl border border-surface-border bg-surface-raised shadow-md shadow-black/[0.06] dark:shadow-black/25">
      <div className="overflow-x-auto">
        <table className="w-full min-w-[640px] border-collapse text-left text-sm">
          <thead>
            <tr className="border-b border-surface-border bg-surface-base/80">
              <th className="min-w-[12rem] px-3 py-3 text-[10px] font-bold uppercase tracking-wider text-fg-muted">
                Agency
              </th>
              <th className="whitespace-nowrap px-3 py-3 text-[10px] font-bold uppercase tracking-wider text-fg-muted">
                Routes
              </th>
              <th className="whitespace-nowrap px-3 py-3 text-[10px] font-bold uppercase tracking-wider text-fg-muted">
                Counties
              </th>
              <th className="whitespace-nowrap px-3 py-3 text-[10px] font-bold uppercase tracking-wider text-fg-muted">
                Tracts
              </th>
            </tr>
          </thead>
          <tbody>
            {displayData.map((card, i) => {
              const isSelected = selectedAgencyId === card.id;
              const select = selectable
                ? () => onSelectAgency?.(card.id, card.name)
                : undefined;
              return (
              <tr
                key={card.id}
                role={selectable ? "button" : undefined}
                tabIndex={selectable ? 0 : undefined}
                aria-pressed={selectable ? isSelected : undefined}
                onClick={select}
                onKeyDown={
                  selectable
                    ? (e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          select?.();
                        }
                      }
                    : undefined
                }
                className={`border-b border-surface-border/80 ${
                  selectable ? "cursor-pointer transition-colors" : ""
                } ${
                  isSelected
                    ? "bg-emerald-100/70 hover:bg-emerald-100/90 dark:bg-emerald-950/50 dark:hover:bg-emerald-950/70"
                    : i % 2 === 0
                      ? "bg-surface-raised hover:bg-surface-base/70"
                      : "bg-surface-base/35 hover:bg-surface-base/60"
                }`}
              >
                <td className="px-3 py-3 align-middle">
                  <div className="font-semibold leading-snug text-fg-default">
                    {card.name}
                  </div>
                  <div className="mt-1 text-[10px] text-fg-dim">
                    {card.cache_hit ? "cached" : "computed"} ·{" "}
                    {new Date(card.computed_at).toLocaleString()}
                  </div>
                </td>
                <td className="whitespace-nowrap px-3 py-3 align-middle tabular-nums text-sm font-semibold text-fg-default">
                  {card.route_count}
                </td>
                <td className="whitespace-nowrap px-3 py-3 align-middle tabular-nums text-sm font-semibold text-fg-default">
                  {card.counties_served.length}
                </td>
                <td className="whitespace-nowrap px-3 py-3 align-middle tabular-nums text-sm font-semibold text-fg-default">
                  {card.tracts_served.length}
                </td>
              </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      </div>
    </div>
  );
}
