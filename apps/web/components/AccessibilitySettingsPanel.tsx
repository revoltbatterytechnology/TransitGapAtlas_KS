"use client";

import { useState } from "react";
import {
  API_BASE_URL,
  deleteAccessibilityIngestJob,
  triggerAccessibilityRun,
} from "@/lib/api";
import { SettingsAsyncJobsTable } from "@/components/SettingsAsyncJobsTable";
import {
  SettingsPanelSection,
  SettingsSectionTitle,
} from "@/components/SettingsSectionTitle";
import { useStateScope } from "@/lib/useStateScope";

export function AccessibilitySettingsPanel({ embedded = false }: { embedded?: boolean }) {
  const { fips: stateFips } = useStateScope();
  const [cutoffMin, setCutoffMin] = useState(30);
  const [ensureEmployment, setEnsureEmployment] = useState(true);
  const [queueBusy, setQueueBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [lastRunId, setLastRunId] = useState<string | null>(null);
  const [reloadToken, setReloadToken] = useState(0);

  async function queueRun(e: React.FormEvent) {
    e.preventDefault();
    if (!stateFips) return;
    setErr(null);
    setQueueBusy(true);
    try {
      const accepted = await triggerAccessibilityRun({
        state_fips: stateFips,
        cutoff_min: cutoffMin,
        ensure_employment: ensureEmployment,
      });
      setLastRunId(accepted.run_id);
      setReloadToken((n) => n + 1);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Accessibility run failed");
    } finally {
      setQueueBusy(false);
    }
  }

  const shell = embedded
    ? "p-5"
    : "rounded-lg border border-surface-border bg-surface-raised p-5";

  return (
    <div className={shell}>
      {!embedded ? (
        <SettingsSectionTitle>Accessibility analysis</SettingsSectionTitle>
      ) : null}

      <SettingsPanelSection
        title="Queue run">
      <form
        onSubmit={queueRun}
        className="flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-end "
      >
        <label className="flex min-w-[120px] flex-col gap-1 text-xs font-medium text-fg-soft">
          Cutoff (minutes)
          <input
            type="number"
            min={5}
            max={180}
            value={cutoffMin}
            onChange={(e) => setCutoffMin(parseInt(e.target.value, 10) || 30)}
            className="rounded-md border border-surface-border bg-surface-input px-3 py-2 text-sm text-fg-default"
          />
        </label>
        <label className="flex items-center gap-2 text-xs text-fg-soft">
          <input
            type="checkbox"
            checked={ensureEmployment}
            onChange={(e) => setEnsureEmployment(e.target.checked)}
            className="rounded border-surface-border"
          />
          Ensure employment data loaded
        </label>
        <button
          type="submit"
          disabled={queueBusy || !stateFips}
          className="rounded-md bg-accent px-4 py-2 text-sm font-medium text-surface-base hover:bg-accent-muted disabled:opacity-50"
        >
          {queueBusy ? "Queueing…" : "Run accessibility analysis"}
        </button>
        {err ? <p className="w-full text-sm text-rose-400">{err}</p> : null}
      </form>

      </SettingsPanelSection>

      <SettingsPanelSection title="">
      <SettingsAsyncJobsTable
        jobKind="accessibility_run"
        stateFips={stateFips}
        title="Accessibility runs"
        reloadToken={reloadToken}
        deleteJob={deleteAccessibilityIngestJob}
        allowDeleteWhileActive
        deleteModalContent={(job) => (
          <>
            <p className="font-mono text-[10px] text-fg-muted">{job.id}</p>
            <p className="text-xs text-fg-muted">
              State {String(job.params?.state_fips ?? job.scope?.state_fips ?? "—")}
            </p>
            <p className="mt-2 text-xs text-rose-300/90">
              Deletes the job, accessibility run, findings, and any
              tract metrics linked to this run.
              {job.status === "running" || job.status === "queued" ? (
                <>
                  {" "}
                  If the job is still running in the API process, in-flight work may
                  continue until it finishes or the API is restarted.
                </>
              ) : null}
            </p>
          </>
        )}
      />
      </SettingsPanelSection>
    </div>
  );
}
