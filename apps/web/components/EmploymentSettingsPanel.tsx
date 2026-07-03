"use client";

import { useState } from "react";
import useSWR from "swr";
import {
  API_BASE_URL,
  deleteEmploymentIngestJob,
  fetchEmploymentSummary,
  triggerEmploymentIngest,
  type EmploymentSummary,
} from "@/lib/api";
import { SettingsAsyncJobsTable } from "@/components/SettingsAsyncJobsTable";
import {
  SettingsPanelSection,
  SettingsSectionTitle,
} from "@/components/SettingsSectionTitle";
import { useStateScope } from "@/lib/useStateScope";

function formatCount(value: number | undefined | null): string {
  if (value == null) return "—";
  return value.toLocaleString();
}

export function EmploymentSettingsPanel({ embedded = false }: { embedded?: boolean }) {
  const { fips: stateFips } = useStateScope();
  const [vintage, setVintage] = useState(2022);
  const [geoType, setGeoType] = useState<"block group" | "tract">("block group");
  const [queueBusy, setQueueBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [lastJobId, setLastJobId] = useState<string | null>(null);
  const [reloadToken, setReloadToken] = useState(0);

  const swrKey = stateFips ? `employment-summary-${stateFips}` : null;

  const {
    data: summary,
    mutate: mutateSummary,
    isLoading,
    error: summaryError,
  } = useSWR<EmploymentSummary>(
    swrKey,
    () => fetchEmploymentSummary(stateFips!),
    { revalidateOnFocus: false },
  );

  async function queueIngest(e: React.FormEvent) {
    e.preventDefault();
    if (!stateFips) return;
    setErr(null);
    setQueueBusy(true);
    try {
      const accepted = await triggerEmploymentIngest({
        state_fips: stateFips,
        vintage,
        geo_type: geoType,
      });
      setLastJobId(accepted.job_id);
      setReloadToken((n) => n + 1);
      await mutateSummary();
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Employment ingest failed");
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
        <SettingsSectionTitle>LEHD employment (WAC)</SettingsSectionTitle>
      ) : null}

      <SettingsPanelSection
        title="Loaded data">
      <div className="rounded-md border border-surface-border bg-surface-base px-4 py-3 text-sm">
        {isLoading ? (
          <p className="mt-2 text-fg-muted">Loading employment inventory…</p>
        ) : summaryError ? (
          <p className="mt-2 text-rose-400">Failed to load employment summary.</p>
        ) : summary && summary.rows > 0 ? (
          <dl className="mt-2 grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
            <div>
              <dt className="text-[10px] font-semibold uppercase text-fg-muted">
                Rows
              </dt>
              <dd className="font-mono text-sm tabular-nums text-fg-default">
                {formatCount(summary.rows)}
              </dd>
            </div>
            <div>
              <dt className="text-[10px] font-semibold uppercase text-fg-muted">
                Total jobs
              </dt>
              <dd className="font-mono text-sm tabular-nums text-fg-default">
                {formatCount(summary.total_jobs)}
              </dd>
            </div>
            <div>
              <dt className="text-[10px] font-semibold uppercase text-fg-muted">
                Latest vintage
              </dt>
              <dd className="font-mono text-sm tabular-nums text-fg-default">
                {summary.latest_vintage ?? "—"}
              </dd>
            </div>
            <div>
              <dt className="text-[10px] font-semibold uppercase text-fg-muted">
                With centroid
              </dt>
              <dd className="font-mono text-sm tabular-nums text-fg-default">
                {formatCount(summary.with_centroid)}
              </dd>
            </div>
          </dl>
        ) : (
          <p className="mt-2 text-amber-800 dark:text-amber-300">
            No LEHD employment data loaded for state FIPS{" "}
            <span className="font-mono">{stateFips ?? "—"}</span> — run ingest below.
          </p>
        )}
      </div>
      </SettingsPanelSection>

      <SettingsPanelSection title="Run ingest">
      <form
        onSubmit={queueIngest}
        className="flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-end"
      >
        <label className="flex min-w-[120px] flex-col gap-1 text-xs font-medium text-fg-soft">
          LODES vintage
          <input
            type="number"
            min={2010}
            max={2030}
            value={vintage}
            onChange={(e) => setVintage(parseInt(e.target.value, 10) || 2022)}
            className="rounded-md border border-surface-border bg-surface-input px-3 py-2 text-sm text-fg-default"
          />
        </label>
        <label className="flex min-w-[140px] flex-col gap-1 text-xs font-medium text-fg-soft">
          Geo aggregation
          <select
            value={geoType}
            onChange={(e) =>
              setGeoType(e.target.value as "block group" | "tract")
            }
            className="rounded-md border border-surface-border bg-surface-input px-3 py-2 text-sm text-fg-default"
          >
            <option value="block group">Block group</option>
            <option value="tract">Tract</option>
          </select>
        </label>
        <button
          type="submit"
          disabled={queueBusy || !stateFips}
          className="rounded-md bg-accent px-4 py-2 text-sm font-medium text-surface-base hover:bg-accent-muted disabled:opacity-50"
        >
          {queueBusy ? "Queueing…" : "Run LEHD ingest"}
        </button>
        {err ? <p className="w-full text-sm text-rose-400">{err}</p> : null}
      </form>

      {lastJobId ? (
        <p className="mt-2 break-all text-[11px] text-fg-muted">
          Last queued job:{" "}
          <a
            href={`${API_BASE_URL}/jobs/${lastJobId}`}
            className="font-mono text-fg-soft underline"
            target="_blank"
            rel="noreferrer"
          >
            {lastJobId}
          </a>
        </p>
      ) : null}
      </SettingsPanelSection>

      <SettingsPanelSection title="Ingest runs">
      <SettingsAsyncJobsTable
        jobKind="employment_ingest"
        stateFips={stateFips}
        title="Recent LEHD ingest runs"
        reloadToken={reloadToken}
        deleteJob={deleteEmploymentIngestJob}
        onDeleted={() => mutateSummary()}
        deleteModalContent={(job) => (
          <>
            <p className="font-mono text-[10px] text-fg-muted">{job.id}</p>
            <p className="text-xs text-fg-muted">
              State {String(job.params?.state_fips ?? job.scope?.state_fips ?? "—")} ·
              vintage {String(job.params?.vintage ?? "—")} ·{" "}
              {String(job.params?.geo_type ?? "block group")}
            </p>
            <p className="mt-2 text-xs text-rose-300/90">
              Deletes the job and all LEHD employment rows for this state, vintage,
              and geo aggregation.
            </p>
          </>
        )}
      />
      </SettingsPanelSection>
    </div>
  );
}
