"use client";

import { useEffect, useMemo } from "react";
import useSWR from "swr";
import {
  fetchAccessibilityRun,
  fetchAccessibilityRuns,
  type AccessibilityRun,
} from "@/lib/api";
import { formatShareFine } from "@/lib/formatMetrics";
import { useStateScope } from "@/lib/useStateScope";

function formatNumber(n: number | null | undefined): string {
  if (n == null) return "—";
  return n.toLocaleString(undefined, { maximumFractionDigits: 0 });
}

function formatDecimal(n: number | null | undefined, digits = 2): string {
  if (n == null) return "—";
  return n.toFixed(digits);
}

function statusClass(status: string): string {
  const s = status.toLowerCase();
  if (s === "succeeded") return "text-emerald-800 dark:text-emerald-400";
  if (s === "failed") return "text-rose-700 dark:text-rose-400";
  if (s === "running" || s === "queued")
    return "text-amber-800 dark:text-amber-300";
  return "text-fg-default";
}

function formatRunLabel(run: AccessibilityRun): string {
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

export function AccessibilityResultsPanel({
  selectedRunId,
  onSelectedRunIdChange,
}: {
  selectedRunId: string | null;
  onSelectedRunIdChange: (id: string | null) => void;
}) {
  const { fips: stateFips } = useStateScope();

  const { data: runs, isLoading } = useSWR(
    stateFips ? `accessibility-runs-${stateFips}` : "accessibility-runs",
    () => fetchAccessibilityRuns(stateFips),
    { refreshInterval: 20_000 },
  );

  const runList = useMemo(() => runs ?? [], [runs]);

  useEffect(() => {
    if (!runList.length) {
      onSelectedRunIdChange(null);
      return;
    }
    if (selectedRunId && runList.some((r) => r.id === selectedRunId)) return;
    const succeeded = runList.find((r) => r.status === "succeeded");
    onSelectedRunIdChange((succeeded ?? runList[0]).id);
  }, [runList, selectedRunId, onSelectedRunIdChange]);

  const selectedRun = useMemo(
    () => runList.find((r) => r.id === selectedRunId) ?? null,
    [runList, selectedRunId],
  );

  const { data: runDetail } = useSWR(
    selectedRunId ? `accessibility-run-${selectedRunId}` : null,
    () => fetchAccessibilityRun(selectedRunId!),
    { refreshInterval: 15_000 },
  );

  const summary = (runDetail?.summary ?? selectedRun?.summary ?? {}) as Record<
    string,
    unknown
  >;

  return (
    <div className="space-y-4 rounded-lg border border-surface-border bg-white p-4 shadow-sm dark:bg-surface-raised">
      <header className="flex flex-wrap items-end justify-between gap-3 border-b border-surface-border pb-3">
        <div>
          <h2 className="text-xs font-semibold uppercase tracking-wider text-fg-muted">
            Accessibility run results
          </h2>
          <p className="mt-1 text-xs text-fg-muted">
            Schedule-aware r5 reachability to LEHD jobs and POIs. Use the Map
            layer switcher for findings choropleth.
          </p>
        </div>
        {runList.length ? (
          <span className="text-[11px] text-fg-muted">
            {runList.length} run{runList.length === 1 ? "" : "s"}
          </span>
        ) : null}
      </header>

      {isLoading ? (
        <p className="text-sm text-fg-muted">Loading accessibility runs…</p>
      ) : !runList.length ? (
        <p className="text-sm text-fg-muted">
          No accessibility runs yet. Queue one from{" "}
          <span className="font-medium text-fg-secondary">
            Settings → Accessibility runs
          </span>
          .
        </p>
      ) : (
        <div className="space-y-3">
          <label className="block max-w-xl text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
            Run
            <select
              value={selectedRunId ?? ""}
              onChange={(e) => onSelectedRunIdChange(e.target.value || null)}
              className="mt-1 w-full rounded-md border border-surface-border bg-white px-2 py-1.5 font-mono text-[11px] text-fg dark:bg-surface-input"
            >
              {runList.map((run) => (
                <option key={run.id} value={run.id}>
                  {formatRunLabel(run)}
                </option>
              ))}
            </select>
          </label>

          {selectedRun ? (
            <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-fg-muted">
              <span>
                Status:{" "}
                <span className={statusClass(selectedRun.status)}>
                  {selectedRun.status}
                </span>
              </span>
              {summary.origin_count != null ? (
                <span>
                  Origins:{" "}
                  <span className="tabular-nums text-fg-secondary">
                    {formatNumber(Number(summary.origin_count))}
                  </span>
                </span>
              ) : null}
              {summary.average_jobs_reachable_share != null ? (
                <span>
                  Avg jobs share:{" "}
                  <span className="tabular-nums text-fg-secondary">
                    {formatShareFine(Number(summary.average_jobs_reachable_share))}
                  </span>
                </span>
              ) : null}
              {summary.jobs_total_region != null ? (
                <span>
                  Regional job pool:{" "}
                  <span className="tabular-nums text-fg-secondary">
                    {formatNumber(Number(summary.jobs_total_region))}
                  </span>
                </span>
              ) : null}
              {summary.destinations_jobs != null ? (
                <span>
                  Job destinations:{" "}
                  <span className="tabular-nums text-fg-secondary">
                    {formatNumber(Number(summary.destinations_jobs))}
                  </span>
                </span>
              ) : null}
              {summary.average_connectivity != null ? (
                <span>
                  Avg connectivity:{" "}
                  <span className="tabular-nums text-fg-secondary">
                    {formatDecimal(Number(summary.average_connectivity), 1)}%
                  </span>
                </span>
              ) : null}
            </div>
          ) : null}

          {selectedRun?.status !== "succeeded" ? (
            <p className="text-sm text-amber-800 dark:text-amber-300">
              Run is {selectedRun?.status ?? "pending"}. Summary metrics appear
              when the run succeeds; map layer shows when succeeded.
            </p>
          ) : null}

          {selectedRun?.error_log ? (
            <pre className="max-h-32 overflow-auto rounded border border-rose-500/30 bg-rose-500/5 p-2 font-mono text-[10px] text-rose-800 dark:text-rose-300">
              {selectedRun.error_log}
            </pre>
          ) : null}
        </div>
      )}
    </div>
  );
}
