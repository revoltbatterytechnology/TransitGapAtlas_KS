"use client";

import { useMemo } from "react";
import useSWR from "swr";
import {
  API_BASE_URL,
  fetchInsightRunRankings,
  type CountyRankingItem,
  type Insight,
  type InsightRunRankings,
} from "@/lib/api";

const insightsFetcher = (url: string) => fetch(url).then((r) => r.json());

function narrativeFor(
  insights: Insight[] | undefined,
  fips: string,
): string | null {
  if (!insights) return null;
  const target = fips.padStart(5, "0");
  for (const insight of insights) {
    const citations = insight.citations as
      | { module?: string; kind?: string; county_fips?: string; fips?: string }
      | undefined;
    const cited = (citations?.county_fips ?? citations?.fips)?.padStart(5, "0");
    if (
      citations?.module === "step2" &&
      citations?.kind === "county_analysis" &&
      cited === target
    ) {
      return insight.body?.trim() || null;
    }
  }
  return null;
}

function formatMetric(value: number | null | undefined): string {
  if (value == null || Number.isNaN(value)) return "—";
  return Number.isInteger(value) ? String(value) : value.toFixed(1);
}

const METRIC_LABELS: Record<string, string> = {
  composite_score: "Composite",
  connectivity_score: "Connectivity",
  need_score: "Need",
  accessibility_score: "Accessibility",
  gap_count: "Gaps",
  population_at_risk: "Pop. at risk",
};

const DEFAULT_METRIC_COLUMNS = [
  "composite_score",
  "connectivity_score",
  "need_score",
  "gap_count",
  "population_at_risk",
];

export function CountyRankingsPanel({
  runId,
  selectedCountyFips,
  onCountyFipsChange,
}: {
  runId?: string | null;
  selectedCountyFips?: string | null;
  onCountyFipsChange?: (fips: string | null) => void;
}) {
  const adjacentMode = Boolean(selectedCountyFips);

  const { data, error } = useSWR<InsightRunRankings>(
    runId
      ? `insight-rankings-${runId}-${selectedCountyFips ?? "statewide"}`
      : null,
    () => fetchInsightRunRankings(runId as string, selectedCountyFips ?? null),
    { refreshInterval: 15_000 },
  );

  const { data: insights } = useSWR<Insight[]>(
    runId && !adjacentMode
      ? `${API_BASE_URL}/insights?limit=500&llm_run_id=${encodeURIComponent(runId)}&module=step2&kind=county_analysis`
      : null,
    insightsFetcher,
    { refreshInterval: 30_000 },
  );

  const orderedRows = useMemo(() => {
    if (!data) return [];
    const rows: Array<
      { kind: "row"; item: CountyRankingItem } | { kind: "divider" }
    > = [];
    if (data.mode === "adjacent") {
      for (const item of data.items ?? []) rows.push({ kind: "row", item });
      return rows;
    }
    const best = data.best_items ?? [];
    const worst = data.worst_items ?? [];
    for (const item of best) rows.push({ kind: "row", item });
    if (best.length > 0 && worst.length > 0) rows.push({ kind: "divider" });
    for (const item of worst) rows.push({ kind: "row", item });
    return rows;
  }, [data]);

  if (!runId) {
    return (
      <p className="text-sm text-fg-muted p-5">
        Select a succeeded insight run to see county rankings.
      </p>
    );
  }
  if (error) {
    return (
      <p className="text-sm text-rose-700 dark:text-rose-400 p-5">
        Failed to load county rankings.
      </p>
    );
  }
  if (!data) {
    return <p className="text-sm text-fg-muted p-5">Loading county rankings…</p>;
  }
  if (orderedRows.length === 0) {
    return (
      <p className="text-sm text-fg-muted p-5">
        {adjacentMode
          ? "No adjacent-county rankings available for this county."
          : "No county rankings available for this run yet."}
      </p>
    );
  }

  const metricColumns =
    data.mode === "adjacent"
      ? (data.metrics_columns ?? DEFAULT_METRIC_COLUMNS)
      : [];
  const selectedName =
    data.mode === "adjacent"
      ? (data.items ?? []).find(
          (r) =>
            r.fips.padStart(5, "0") ===
            (selectedCountyFips ?? "").padStart(5, "0"),
        )?.county_name
      : null;

  return (
    <div className="space-y-3 p-5">
      {data.mode === "adjacent" ? (
        <header className="flex items-center justify-between gap-2">
          <h3 className="text-sm font-semibold text-fg-default">
            Adjacent counties — {selectedName ?? selectedCountyFips}
          </h3>
          <button
            type="button"
            onClick={() => onCountyFipsChange?.(null)}
            className="rounded-md border border-surface-border px-2 py-1 text-[11px] text-fg-muted hover:border-accent/40 hover:text-fg-soft"
          >
            Clear
          </button>
        </header>
      ) : null}
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-surface-border text-left text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
              <th className="py-2 pr-3 w-12">Rank</th>
              <th className="py-2 pr-3 w-40">County</th>
              {data.mode === "adjacent" ? (
                metricColumns.map((col) => (
                  <th key={col} className="py-2 pr-3 text-right tabular-nums">
                    {METRIC_LABELS[col] ?? col}
                  </th>
                ))
              ) : (
                <th className="py-2">Summary</th>
              )}
            </tr>
          </thead>
          <tbody>
            {orderedRows.map((entry, idx) => {
              if (entry.kind === "divider") {
                return (
                  <tr
                    key={`divider-${idx}`}
                    className="border-b border-surface-border/60"
                  >
                    <td
                      colSpan={2 + (metricColumns.length || 1)}
                      className="py-2 text-center text-fg-muted"
                    >
                      …
                    </td>
                  </tr>
                );
              }
              const row = entry.item;
              const isSelected =
                selectedCountyFips != null &&
                row.fips.padStart(5, "0") ===
                  selectedCountyFips.padStart(5, "0");
              return (
                <tr
                  key={row.fips}
                  onClick={() =>
                    onCountyFipsChange?.(isSelected ? null : row.fips)
                  }
                  className={[
                    "cursor-pointer border-b border-surface-border/60 align-top transition-colors",
                    isSelected
                      ? "bg-emerald-100 dark:bg-emerald-900/40"
                      : "hover:bg-surface-base/60 dark:hover:bg-surface-base/30",
                  ].join(" ")}
                >
                  <td className="py-2 pr-3 tabular-nums text-fg-muted">
                    {row.rank ?? "—"}
                  </td>
                  <td className="py-2 pr-3 font-medium">
                    {row.county_name ?? row.fips}
                  </td>
                  {data.mode === "adjacent" ? (
                    metricColumns.map((col) => (
                      <td
                        key={col}
                        className="py-2 pr-3 text-right tabular-nums text-fg-secondary"
                      >
                        {formatMetric(
                          (row as Record<string, unknown>)[col] as
                            | number
                            | null
                            | undefined,
                        )}
                      </td>
                    ))
                  ) : (
                    <td className="py-2 text-fg-subtle">
                      {row.summary?.trim() ||
                        narrativeFor(insights, row.fips) ||
                        "—"}
                    </td>
                  )}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
