"use client";

import { useState } from "react";
import useSWR from "swr";
import {
  API_BASE_URL,
  deletePlacesIngestJob,
  fetchPlacesInfo,
  triggerPlacesIngest,
  type PlacesInfo,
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

export function PlacesSettingsPanel({ embedded = false }: { embedded?: boolean }) {
  const { fips: stateFips } = useStateScope();
  const [releaseYear, setReleaseYear] = useState(2022);
  const [queueBusy, setQueueBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [lastJobId, setLastJobId] = useState<string | null>(null);
  const [reloadToken, setReloadToken] = useState(0);

  const swrKey = stateFips ? `places-info-${stateFips}` : null;

  const {
    data: info,
    mutate: mutateInfo,
    isLoading,
    error: infoError,
  } = useSWR<PlacesInfo>(
    swrKey,
    () => fetchPlacesInfo(stateFips!),
    { revalidateOnFocus: false },
  );

  async function queueIngest(e: React.FormEvent) {
    e.preventDefault();
    if (!stateFips) return;
    setErr(null);
    setQueueBusy(true);
    try {
      const accepted = await triggerPlacesIngest({
        state_fips: stateFips,
        release_year: releaseYear,
      });
      setLastJobId(accepted.job_id);
      setReloadToken((n) => n + 1);
      await mutateInfo();
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "PLACES ingest failed");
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
        <SettingsSectionTitle>CDC PLACES health indicators</SettingsSectionTitle>
      ) : null}

      <SettingsPanelSection
        title="Loaded data">
      <div className="rounded-md border border-surface-border bg-surface-base px-4 py-3 text-sm">
        {isLoading ? (
          <p className="mt-2 text-fg-muted">Loading PLACES inventory…</p>
        ) : infoError ? (
          <p className="mt-2 text-rose-400">Failed to load PLACES info.</p>
        ) : info && info.tract_count > 0 ? (
          <dl className="mt-2 grid gap-2 sm:grid-cols-3">
            <div>
              <dt className="text-[10px] font-semibold uppercase text-fg-muted">
                Tracts
              </dt>
              <dd className="font-mono text-sm tabular-nums text-fg-default">
                {formatCount(info.tract_count)}
              </dd>
            </div>
            <div>
              <dt className="text-[10px] font-semibold uppercase text-fg-muted">
                Indicators
              </dt>
              <dd className="font-mono text-sm tabular-nums text-fg-default">
                {formatCount(info.indicator_count)}
              </dd>
            </div>
            <div>
              <dt className="text-[10px] font-semibold uppercase text-fg-muted">
                Latest release
              </dt>
              <dd className="font-mono text-sm tabular-nums text-fg-default">
                {info.latest_release_year ?? "—"}
              </dd>
            </div>
          </dl>
        ) : (
          <p className="mt-2 text-amber-800 dark:text-amber-300">
            No CDC PLACES data loaded for state FIPS{" "}
            <span className="font-mono">{stateFips ?? "—"}</span> — run ingest below.
          </p>
        )}
      </div>
      <p className="mt-3 text-xs text-fg-muted">
        Recommended pipeline: Census ingest → PLACES ingest → GTFS import → Gap
        run → Employment / Accessibility run → Insight run (AI1 county narratives).
        Re-run gap analysis after PLACES ingest so composite need scores flow into
        gap scoring.
      </p>
      </SettingsPanelSection>

      <SettingsPanelSection title="Run ingest">
      <form
        onSubmit={queueIngest}
        className="flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-end"
      >
        <label className="flex min-w-[120px] flex-col gap-1 text-xs font-medium text-fg-soft">
          Release year
          <input
            type="number"
            min={2010}
            max={2030}
            value={releaseYear}
            onChange={(e) => setReleaseYear(parseInt(e.target.value, 10) || 2022)}
            className="rounded-md border border-surface-border bg-surface-input px-3 py-2 text-sm text-fg-default"
          />
        </label>
        <button
          type="submit"
          disabled={queueBusy || !stateFips}
          className="rounded-md bg-accent px-4 py-2 text-sm font-medium text-surface-base hover:bg-accent-muted disabled:opacity-50"
        >
          {queueBusy ? "Queueing…" : "Run PLACES ingest"}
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
        jobKind="places_ingest"
        stateFips={stateFips}
        title="Recent PLACES ingest runs"
        reloadToken={reloadToken}
        deleteJob={deletePlacesIngestJob}
        onDeleted={() => mutateInfo()}
        deleteModalContent={(job) => (
          <>
            <p className="font-mono text-[10px] text-fg-muted">{job.id}</p>
            <p className="text-xs text-fg-muted">
              State {String(job.params?.state_fips ?? job.scope?.state_fips ?? "—")} ·
              release {String(job.params?.release_year ?? "—")}
            </p>
            <p className="mt-2 text-xs text-rose-300/90">
              Deletes the job and all CDC PLACES health indicators for this state
              and release year.
            </p>
          </>
        )}
      />
      </SettingsPanelSection>
    </div>
  );
}
