"use client";

export function EquityProfilesPanel(_props: {
  runId?: string | null;
  countyFips?: string | null;
}) {
  return null;
}

/* 
import useSWR from "swr";
import { API_BASE_URL, appendInsightScope, type Insight } from "@/lib/api";

const fetcher = (url: string) => fetch(url).then((r) => r.json());

function formatWeights(weights: unknown): string | null {
  if (!weights || typeof weights !== "object") return null;
  const entries = Object.entries(weights as Record<string, unknown>).filter(
    ([, v]) => typeof v === "number",
  );
  if (!entries.length) return null;
  return entries.map(([k, v]) => `${k} ${(v as number).toFixed(2)}`).join(" · ");
}

export function EquityProfilesPanel({
  runId,
  countyFips,
}: {
  runId?: string | null;
  countyFips?: string | null;
}) {
  const url = (() => {
    if (!runId) return null;
    const qs = new URLSearchParams({
      limit: "50",
      llm_run_id: runId,
      module: "ai4",
    });
    appendInsightScope(qs, { countyFips: countyFips ?? undefined });
    return `${API_BASE_URL}/insights?${qs.toString()}`;
  })();
  const { data, error, isLoading } = useSWR<Insight[]>(url, fetcher, {
    refreshInterval: 60_000,
  });

  if (!runId) return null;

  const rows = (data ?? []).filter((insight) => {
    if (!countyFips) return true;
    const fips = (insight.citations as { county_fips?: string } | undefined)?.county_fips;
    return fips === countyFips;
  });

  if (error || !rows.length) {
    return null;
  }

  return (
    <div className="mt-6">
      <h4 className="mb-2 text-xs font-semibold uppercase tracking-wide text-fg-secondary">
        Equity weight suggestions
      </h4>
      <ul className="space-y-3">
        {rows.map((insight) => {
          const citations = insight.citations as {
            county_fips?: string;
            weights?: unknown;
          };
          const weights = formatWeights(citations.weights);
          return (
            <li
              key={insight.id}
              className="rounded-lg border border-surface-border bg-surface-raised p-4"
            >
              <div className="flex flex-wrap items-start justify-between gap-2">
                <h5 className="text-sm font-semibold text-fg">{insight.title}</h5>
                {citations.county_fips ? (
                  <span className="font-mono text-[11px] text-fg-muted">
                    FIPS {citations.county_fips}
                  </span>
                ) : null}
              </div>
              {weights ? (
                <p className="mt-1 font-mono text-[11px] text-fg-muted">{weights}</p>
              ) : null}
              <p className="mt-2 whitespace-pre-line text-sm text-fg-subtle">
                {insight.body}
              </p>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
*/
