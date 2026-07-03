"use client";

import { useMemo, useState } from "react";
import useSWR from "swr";
import { API_BASE_URL, appendInsightScope, type Insight } from "@/lib/api";

const MODULE_LABELS: Record<string, string> = {
  ai1: "AI1",
  ai2: "AI2",
  ai3: "AI3",
  ai4: "AI4",
  ai5: "AI5",
  step1: "Summary",
  step2: "Analysis",
  step3: "Actions",
  baseline: "KPI",
};

const fetcher = (url: string) => fetch(url).then((r) => r.json());

const MODULE_ORDER = ["step1", "step2", "step3", "baseline"];

function normalizeFips(fips: string | null | undefined): string | null {
  if (!fips) return null;
  const t = fips.trim();
  if (!t) return null;
  return t.padStart(5, "0");
}

function citedCountyFips(insight: Insight): string | null {
  const c = insight.citations as
    | { county_fips?: string; fips?: string }
    | undefined;
  return normalizeFips(c?.county_fips ?? c?.fips);
}

function isStateScopedInsight(insight: Insight): boolean {
  const c = insight.citations as
    | { scope_level?: string; kind?: string; module?: string; county_fips?: string; fips?: string }
    | undefined;
  if (c?.scope_level === "state") return true;
  if (c?.scope_level === "county") return false;
  const kind = c?.kind;
  if (kind === "county_kpi" || kind === "county_analysis") return false;
  if (citedCountyFips(insight)) return false;
  if (kind === "state_analysis" || kind === "executive_summary") return true;
  if (
    c?.module === "step2" &&
    (kind === "risk_cluster" ||
      kind === "neighbor_clusters" ||
      kind === "equity_quintiles" ||
      kind === "destination_failures")
  ) {
    return true;
  }
  if (c?.module === "baseline" && kind === "kpi_baseline") return true;
  if (c?.module === "baseline" && !kind) return true;
  if (c?.module === "step1" && !citedCountyFips(insight)) return true;
  return false;
}

function moduleLabel(moduleId: string | undefined): string {
  if (!moduleId) return "—";
  return MODULE_LABELS[moduleId] ?? moduleId.toUpperCase();
}

function truncateBody(body: string, maxLen = 220): { text: string; truncated: boolean } {
  if (body.length <= maxLen) return { text: body, truncated: false };
  return { text: `${body.slice(0, maxLen).trim()}…`, truncated: true };
}

function moduleOf(insight: Insight): string {
  return (insight.citations as { module?: string } | undefined)?.module ?? "other";
}

function groupConfidence(items: Insight[]): number | null {
  for (const it of items) {
    const c = (it.citations as { confidence_score?: number } | undefined)?.confidence_score;
    if (typeof c === "number") return c;
  }
  return null;
}

function InsightRow({
  insight,
}: {
  insight: Insight;
}) {
  const [expanded, setExpanded] = useState(false);
  const { text, truncated } = truncateBody(insight.body);

  return (
    <tr className="align-top hover:bg-surface-input/50">
      <td className="px-3 py-2.5">
        <div className="flex items-start justify-between gap-2">
          <span className="text-sm font-medium text-fg">
            {insight.title}
          </span>
        </div>
      </td>
      <td className="max-w-md px-3 py-2.5 text-sm text-fg-subtle">
        <p className="whitespace-pre-line">
          {expanded ? insight.body : text}
        </p>
        {truncated ? (
          <button
            type="button"
            onClick={() => setExpanded((v) => !v)}
            className="mt-1 text-[11px] font-medium text-accent hover:underline"
          >
            {expanded ? "Show less" : "Show more"}
          </button>
        ) : null}
      </td>
      <td className="whitespace-nowrap px-3 py-2.5 text-xs text-fg-dim">
        {new Date(insight.created_at).toLocaleString(undefined, {
          month: "short",
          day: "numeric",
          hour: "2-digit",
          minute: "2-digit",
        })}
      </td>
    </tr>
  );
}

export function InsightsPanel({
  llmRunId,
  countyFips,
  tractGeoid,
  includeModules,
  excludeModules,
}: {
  llmRunId?: string | null;
  countyFips?: string | null;
  tractGeoid?: string | null;
  includeModules?: string[];
  excludeModules?: string[];
}) {
  const effectiveCountyFips = normalizeFips(
    tractGeoid ? tractGeoid.slice(0, 5) : countyFips,
  );

  const insightsUrl = (() => {
    if (!llmRunId) return null;
    const qs = new URLSearchParams({ limit: "100", llm_run_id: llmRunId });
    if (effectiveCountyFips) {
      appendInsightScope(qs, {
        countyFips: effectiveCountyFips,
        tractGeoid: tractGeoid ?? undefined,
      });
    }
    return `${API_BASE_URL}/insights?${qs.toString()}`;
  })();

  const { data, error, isLoading } = useSWR<Insight[]>(insightsUrl, fetcher, {
    refreshInterval: 60_000,
  });

  const scoped = Boolean(effectiveCountyFips);
  const scopeBanner = tractGeoid
    ? `Tract ${tractGeoid} selected — showing narrative insights for parent county ${effectiveCountyFips}`
    : countyFips
      ? `County ${countyFips} selected`
      : null;
  const scopeNote = tractGeoid
    ? `parent county ${effectiveCountyFips} (tract ${tractGeoid})`
    : countyFips
      ? `county ${countyFips}`
      : null;

  const rows = useMemo(
    () =>
      (data ?? []).filter((insight) => {
        const citationModule = (insight.citations as { module?: string } | undefined)
          ?.module;
        const kind = (insight.citations as { kind?: string } | undefined)?.kind;
        if (citationModule === "ai4") return false;
        if (citationModule === "ai2") return false;
        if (
          (citationModule === "ai1" || citationModule === "step1") &&
          kind === "county_narrative"
        ) {
          return false;
        }
        if (effectiveCountyFips) {
          return citedCountyFips(insight) === effectiveCountyFips;
        }
        if (citationModule === "baseline" && citedCountyFips(insight)) {
          return false;
        }
        return isStateScopedInsight(insight);
      }),
    [data, effectiveCountyFips],
  );

  const groups = useMemo(() => {
    const map = new Map<string, Insight[]>();
    for (const insight of rows) {
      const moduleId = moduleOf(insight);
      if (includeModules && !includeModules.includes(moduleId)) continue;
      if (excludeModules && excludeModules.includes(moduleId)) continue;
      const bucket = map.get(moduleId);
      if (bucket) bucket.push(insight);
      else map.set(moduleId, [insight]);
    }
    return [...map.entries()].sort(([a], [b]) => {
      const ia = MODULE_ORDER.indexOf(a);
      const ib = MODULE_ORDER.indexOf(b);
      return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
    });
  }, [rows, includeModules, excludeModules]);

  if (!llmRunId) {
    return (
      <p className="text-sm text-fg-muted">
        Select an insight run above to view its narrative insights.
      </p>
    );
  }
  if (isLoading) {
    return <p className="text-sm text-fg-muted">Loading insights…</p>;
  }
  if (error) {
    return (
      <p className="text-sm text-rose-700 dark:text-rose-400">
        Failed to load insights.
      </p>
    );
  }
  if (!rows.length) {
    return (
      <>
        {scopeBanner ? (
          <p className="mb-2 text-[11px] text-yellow-500">{scopeBanner}</p>
        ) : null}
        <p className="text-sm text-fg-muted">
          {scoped
            ? `No narrative insights for ${scopeNote}. Clear the geography to see statewide insights, or queue modules from Settings → AI Insights.`
            : "No narrative insights for this run yet. Queue or rerun modules from Settings → AI Insights."}
        </p>
      </>
    );
  }
  if (!groups.length) {
    return (
      <p className="text-sm text-fg-muted">
        No insights in this section for the current run.
      </p>
    );
  }

  return (
    <div className="space-y-5">
      {scopeBanner ? (
        <p className="text-[11px] text-yellow-500">{scopeBanner}</p>
      ) : (
        <p className="text-[11px] text-yellow-500">Insights for statewide analysis</p>
      )}
      {groups.map(([moduleId, items]) => {
        const confidence = groupConfidence(items);
        return (
          <section
            key={moduleId}
            className="overflow-hidden rounded-lg border border-surface-border"
          >
            <header className="flex items-center justify-between border-b border-surface-border bg-surface-base px-3 py-2 dark:bg-surface-input">
              <h3 className="text-sm font-semibold text-fg-display">
                {moduleLabel(moduleId)}
                <span className="ml-2 text-xs font-normal text-fg-dim">
                  {items.length} {items.length === 1 ? "insight" : "insights"}
                </span>
              </h3>
              {confidence !== null ? (
                <span className="shrink-0 rounded-full bg-accent/10 px-2 py-0.5 font-mono text-[10px] tabular-nums text-accent">
                  LLM confidence {(confidence * 100).toFixed(0)}%
                </span>
              ) : null}
            </header>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[560px] text-left text-sm">
                <thead className="border-b border-surface-border bg-surface-base text-xs font-semibold uppercase tracking-wide text-fg-secondary dark:bg-surface-input">
                  <tr>
                    <th className="px-3 py-2">Title</th>
                    <th className="px-3 py-2">Summary</th>
                    <th className="px-3 py-2">Date</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-surface-border">
                  {items.map((insight) => (
                    <InsightRow key={insight.id} insight={insight} />
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        );
      })}
    </div>
  );
}
