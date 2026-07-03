"use client";

import { useMemo } from "react";
import useSWR from "swr";
import {
  fetchAccessibilityRun,
  fetchAccessibilityRuns,
  insightRunsApiUrl,
  swrFetcher,
  type AccessibilityRun,
  type InsightRunSummary,
} from "@/lib/api";
import { useStateScope } from "@/lib/useStateScope";

function formatNumber(n: number | null | undefined): string {
  if (n == null) return "—";
  return n.toLocaleString(undefined, { maximumFractionDigits: 0 });
}

function formatDecimal(n: number | null | undefined, digits = 2): string {
  if (n == null) return "—";
  return n.toFixed(digits);
}

function formatPctFraction(n: number | null | undefined): string {
  if (n == null) return "—";
  const pct = n <= 1 ? n * 100 : n;
  return `${pct.toFixed(2)}%`;
}

function statusClass(status: string): string {
  const s = status.toLowerCase();
  if (s === "succeeded") return "text-emerald-800 dark:text-emerald-400";
  if (s === "failed") return "text-rose-700 dark:text-rose-400";
  if (s === "running" || s === "queued")
    return "text-amber-800 dark:text-amber-300";
  return "text-fg-default";
}

function formatInsightRunLabel(run: InsightRunSummary): string {
  const when = run.created_at
    ? new Date(run.created_at).toLocaleString(undefined, {
        month: "short",
        day: "numeric",
        year: "numeric",
        hour: "2-digit",
        minute: "2-digit",
      })
    : "—";
  const gap = run.analysis_run_id
    ? `gap ${run.analysis_run_id.slice(0, 8)}…`
    : "no linked gap run";
  return `${when} · ${run.status} · ${gap}`;
}

function formatAccessibilityRunLabel(run: AccessibilityRun): string {
  const when = run.created_at
    ? new Date(run.created_at).toLocaleString(undefined, {
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
      })
    : "—";
  const cutoff =
    typeof run.params?.cutoff_min === "number"
      ? `${run.params.cutoff_min} min`
      : "30 min";
  return `${when} · ${run.status} · ${cutoff}`;
}

export function AiInsightsRunSelectors({
  selectedInsightRunId,
  onInsightRunIdChange,
  accessibilityRunId,
  onAccessibilityRunIdChange,
}: {
  selectedInsightRunId: string | null;
  onInsightRunIdChange: (id: string | null) => void;
  accessibilityRunId: string | null;
  onAccessibilityRunIdChange: (id: string | null) => void;
}) {
  const { fips: stateFips } = useStateScope();
  const runsUrl = insightRunsApiUrl(25, stateFips);
  const { data: insightRuns, isLoading: insightLoading } = useSWR<
    InsightRunSummary[]
  >(runsUrl, swrFetcher, { refreshInterval: 15_000 });

  const { data: accessibilityRuns, isLoading: accLoading } = useSWR(
    stateFips ? `accessibility-runs-${stateFips}` : "accessibility-runs",
    () => fetchAccessibilityRuns(stateFips),
    { refreshInterval: 20_000 },
  );

  const insightRunList = insightRuns ?? [];
  const accessibilityRunList = useMemo(
    () => accessibilityRuns ?? [],
    [accessibilityRuns],
  );

  const selectedInsightRun = useMemo(
    () => insightRunList.find((r) => r.id === selectedInsightRunId) ?? null,
    [insightRunList, selectedInsightRunId],
  );

  const selectedAccessibilityRun = useMemo(
    () => accessibilityRunList.find((r) => r.id === accessibilityRunId) ?? null,
    [accessibilityRunList, accessibilityRunId],
  );

  const { data: accessibilityRunDetail } = useSWR(
    accessibilityRunId ? `accessibility-run-${accessibilityRunId}` : null,
    () => fetchAccessibilityRun(accessibilityRunId!),
    { refreshInterval: 15_000 },
  );

  const accSummary = (accessibilityRunDetail?.summary ??
    selectedAccessibilityRun?.summary ??
    {}) as Record<string, unknown>;

  function onSelectInsight(id: string) {
    onInsightRunIdChange(id || null);
  }

  return (
    <section className="rounded-lg border border-surface-border bg-white p-4 shadow-sm dark:bg-surface-raised">
      <div className="grid gap-6 lg:grid-cols-2">
        <div>
          <label className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
            Insight run
          </label>
          {insightLoading ? (
            <p className="mt-2 text-xs text-fg-muted">Loading runs…</p>
          ) : insightRunList.length === 0 ? (
            <p className="mt-2 text-xs text-fg-muted">
              No insight runs yet. Queue one from{" "}
              <span className="font-medium text-fg-secondary">
                Settings → AI Insights
              </span>
              .
            </p>
          ) : (
            <>
              <select
                value={selectedInsightRunId ?? ""}
                onChange={(e) => onSelectInsight(e.target.value)}
                className="mt-2 w-full rounded-md border border-surface-border bg-white px-2 py-1.5 font-mono text-[11px] text-fg dark:bg-surface-input"
              >
                {insightRunList.map((run) => (
                  <option key={run.id} value={run.id}>
                    {formatInsightRunLabel(run)}
                  </option>
                ))}
              </select>
              {selectedInsightRun ? (
                <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-fg-muted">
                  <span>
                    Status:{" "}
                    <span className={statusClass(selectedInsightRun.status)}>
                      {selectedInsightRun.status}
                    </span>
                  </span>
                  {selectedInsightRun.model ? (
                    <span>
                      Model:{" "}
                      <span className="font-mono text-fg-secondary">
                        {selectedInsightRun.model}
                      </span>
                    </span>
                  ) : null}
                  {selectedInsightRun.status === "running" ||
                  selectedInsightRun.status === "queued" ? (
                    <span className="text-amber-800 dark:text-amber-300">
                      Run in progress — data may be incomplete.
                    </span>
                  ) : null}
                </div>
              ) : null}
            </>
          )}
        </div>

        <div>
          <label className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
            Accessibility run
          </label>
          {accLoading ? (
            <p className="mt-2 text-xs text-fg-muted">Loading accessibility runs…</p>
          ) : !accessibilityRunList.length ? (
            <p className="mt-2 text-xs text-fg-muted">
              No accessibility runs yet. Queue one from{" "}
              <span className="font-medium text-fg-secondary">
                Settings → Accessibility runs
              </span>
              .
            </p>
          ) : (
            <>
              <select
                value={accessibilityRunId ?? ""}
                onChange={(e) =>
                  onAccessibilityRunIdChange(e.target.value || null)
                }
                className="mt-2 w-full rounded-md border border-surface-border bg-white px-2 py-1.5 font-mono text-[11px] text-fg dark:bg-surface-input"
              >
                {accessibilityRunList.map((run) => (
                  <option key={run.id} value={run.id}>
                    {formatAccessibilityRunLabel(run)}
                  </option>
                ))}
              </select>
              {selectedAccessibilityRun ? (
                <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-fg-muted">
                  <span>
                    Status:{" "}
                    <span className={statusClass(selectedAccessibilityRun.status)}>
                      {selectedAccessibilityRun.status}
                    </span>
                  </span>
                  {accSummary.origin_count != null ? (
                    <span>
                      Origins:{" "}
                      <span className="tabular-nums text-fg-secondary">
                        {formatNumber(Number(accSummary.origin_count))}
                      </span>
                    </span>
                  ) : null}
                  {accSummary.average_jobs_reachable_share != null ? (
                    <span>
                      Avg jobs reachable:{" "}
                      <span className="tabular-nums text-fg-secondary">
                        {formatPctFraction(
                          Number(accSummary.average_jobs_reachable_share),
                        )}
                      </span>
                    </span>
                  ) : null}
                  {accSummary.average_connectivity != null ? (
                    <span>
                      Avg connectivity:{" "}
                      <span className="tabular-nums text-fg-secondary">
                        {formatDecimal(Number(accSummary.average_connectivity), 2)}%
                      </span>
                    </span>
                  ) : null}
                </div>
              ) : null}
              {selectedAccessibilityRun?.status !== "succeeded" ? (
                <p className="mt-2 text-xs text-amber-800 dark:text-amber-300">
                  Run is {selectedAccessibilityRun?.status ?? "pending"}. Map
                  layer shows when succeeded.
                </p>
              ) : null}
            </>
          )}
        </div>
      </div>
    </section>
  );
}
