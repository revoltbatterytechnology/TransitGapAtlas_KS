"use client";

import { useMemo, useState } from "react";
import useSWR from "swr";
import { CollapsibleSection } from "@/components/CollapsibleSection";
import { GapAnalysisRunsLog } from "@/components/GapAnalysisRunsLog";
import { SettingsAsyncJobsTable } from "@/components/SettingsAsyncJobsTable";
import { SettingsGapAnalysisPanel } from "@/components/SettingsGapAnalysisPanel";
import {
  SettingsPanelSection,
  SettingsSectionTitle,
} from "@/components/SettingsSectionTitle";
import { useStateScope } from "@/lib/useStateScope";
import {
  API_BASE_URL,
  deleteTractMetricsComputeJob,
  swrFetcher,
  triggerTractMetricsCompute,
  type AnalysisRun,
  type AsyncJob,
} from "@/lib/api";

function formatTractMetricsReceived(job: AsyncJob): string {
  const result = job.result ?? {};
  const parts: string[] = [];
  if (typeof result.written === "number") {
    parts.push(`${result.written} tracts written`);
  }
  if (typeof result.derived === "number") {
    parts.push(`${result.derived} derived`);
  }
  const runId = job.params?.analysis_run_id;
  if (typeof runId === "string" && runId.length >= 8) {
    parts.push(`gap ${runId.slice(0, 8)}…`);
  }
  const trigger = job.params?.triggered_by;
  if (trigger === "gap_analysis") {
    parts.push("auto after gap");
  }
  if (parts.length) return parts.join(" · ");
  if (job.error_log) return job.error_log;
  return "—";
}

function TractMetricsRunForm({
  stateFips,
  onQueued,
}: {
  stateFips: string | null;
  onQueued: () => void;
}) {
  const listUrl = stateFips
    ? `${API_BASE_URL}/analyses?state_fips=${encodeURIComponent(stateFips)}`
    : null;
  const { data: runs } = useSWR<AnalysisRun[]>(listUrl, swrFetcher);

  const gapRuns = useMemo(
    () => (runs ?? []).filter((r) => r.kind === "gap"),
    [runs],
  );

  const [selectedRunId, setSelectedRunId] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const effectiveRunId =
    selectedRunId || gapRuns.find((r) => r.status === "succeeded")?.id || "";

  async function queue(e: React.FormEvent) {
    e.preventDefault();
    setErr(null);
    if (!stateFips) {
      setErr("Select a state scope first.");
      return;
    }
    if (!effectiveRunId) {
      setErr("Choose a gap analysis run.");
      return;
    }
    setBusy(true);
    try {
      await triggerTractMetricsCompute({
        state_fips: stateFips,
        analysis_run_id: effectiveRunId,
      });
      onQueued();
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Failed to queue tract metrics");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form
      onSubmit={queue}
      className="mb-4 flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-end"
    >
      <label className="flex min-w-[280px] flex-1 flex-col gap-1 text-xs font-medium text-fg-soft">
        Gap analysis run
        <select
          value={effectiveRunId}
          onChange={(e) => setSelectedRunId(e.target.value)}
          className="rounded-md border border-surface-border bg-surface-input px-3 py-2 font-mono text-xs text-fg-default"
        >
          {!gapRuns.length ? (
            <option value="">No gap analysis runs yet</option>
          ) : (
            gapRuns.map((r) => (
              <option key={r.id} value={r.id}>
                {r.id.slice(0, 8)}… · {r.status} ·{" "}
                {new Date(r.created_at).toLocaleString()}
              </option>
            ))
          )}
        </select>
      </label>
      <button
        type="submit"
        disabled={busy || !effectiveRunId || !stateFips}
        className="rounded-md bg-accent px-4 py-2 text-sm font-medium text-surface-base hover:bg-accent-muted disabled:opacity-50"
      >
        {busy ? "Queueing…" : "Run tract metrics"}
      </button>
      {err ? <p className="w-full text-sm text-rose-400">{err}</p> : null}
    </form>
  );
}

export function GapAnalysisSettingsSection({ embedded = false }: { embedded?: boolean }) {
  const { fips: stateFips } = useStateScope();
  const [tractReloadToken, setTractReloadToken] = useState(0);

  return (
    <div className={embedded ? "space-y-4 p-5" : "space-y-4 rounded-lg border border-surface-border bg-surface-raised p-5"}>
      {!embedded ? (
        <SettingsSectionTitle>Gap Analysis</SettingsSectionTitle>
      ) : null}

      <SettingsPanelSection
        title="Run configuration">
        <CollapsibleSection title="Filters" defaultOpen={false}>
          <SettingsGapAnalysisPanel embedded />
        </CollapsibleSection>
      </SettingsPanelSection>

      <SettingsPanelSection
        title="Gap analysis runs">
        <GapAnalysisRunsLog embedded />
      </SettingsPanelSection>

      <SettingsPanelSection
        title="Tract metrics runs">
        <TractMetricsRunForm
          stateFips={stateFips}
          onQueued={() => setTractReloadToken((n) => n + 1)}
        />
        <SettingsAsyncJobsTable
          jobKind="tract_metrics_compute"
          stateFips={stateFips}
          title="Recent tract metrics jobs"
          formatReceived={formatTractMetricsReceived}
          reloadToken={tractReloadToken}
          deleteJob={deleteTractMetricsComputeJob}
          allowDeleteWhileActive
          disableRerunWhileActive
          deleteModalContent={(job) => {
            const runId = job.params?.analysis_run_id;
            return (
              <>
                <p className="font-mono text-[10px] text-fg-muted">{job.id}</p>
                <p className="text-xs text-fg-muted">
                  Gap run{" "}
                  <span className="font-mono">
                    {typeof runId === "string" ? runId : "—"}
                  </span>
                </p>
                <p className="mt-2 text-xs text-rose-300/90">
                  Deletes the job and all derived tract_metrics rows for this gap
                  analysis run.
                </p>
              </>
            );
          }}
          rerunJob={async (job) => {
            const runId = job.params?.analysis_run_id;
            const jobState = job.params?.state_fips ?? job.scope?.state_fips;
            const resolvedState =
              typeof jobState === "string" ? jobState : stateFips;
            if (typeof runId !== "string" || !resolvedState) {
              throw new Error(
                "Job is missing analysis_run_id or state_fips; cannot rerun.",
              );
            }
            const accessibilityRunId = job.params?.accessibility_run_id;
            await triggerTractMetricsCompute({
              state_fips: resolvedState,
              analysis_run_id: runId,
              accessibility_run_id:
                typeof accessibilityRunId === "string"
                  ? accessibilityRunId
                  : undefined,
            });
          }}
        />
      </SettingsPanelSection>
    </div>
  );
}
