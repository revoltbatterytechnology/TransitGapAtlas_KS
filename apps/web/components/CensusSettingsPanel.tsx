"use client";

import { Fragment, useCallback, useEffect, useState } from "react";
import useSWR from "swr";
import {
  API_BASE_URL,
  deleteCensusIngestJob,
  fetchCensusInfo,
  fetchJobLogs,
  listJobs,
  triggerCensusIngest,
  type AsyncJob,
  type CensusDbInfo,
  type JobLogsResponse,
} from "@/lib/api";
import { ConfirmDeleteModal } from "@/components/ConfirmDeleteModal";
import { CensusInventorySummary } from "@/components/CensusInventorySummary";
import {
  SettingsPanelSection,
  SettingsSectionTitle,
  SettingsSubsectionTitle,
} from "@/components/SettingsSectionTitle";
import { filterAsyncJobsByState, formatJobStateFips } from "@/lib/jobScope";
import { useStateScope } from "@/lib/useStateScope";

const CENSUS_GEOMETRY_FIELDS = [
  "Tract polygon geometry (EPSG:4326)",
  "GEOID, state FIPS, tract name",
  "Stored in census_geographies (geo_type = tract)",
];

const CENSUS_ACS_FIELDS = [
  "Population (B01003)",
  "Median household income (B19013)",
  "Age distribution → pct under 18, 18–64, 65+",
  "Households without a vehicle (B08201)",
  "Population below poverty (B17001)",
  "Derived mobility_need_score and underserved_flag",
  "Raw ACS variables preserved in indicators JSON",
];

function statusClass(status: string): string {
  const s = status.toLowerCase();
  if (s === "succeeded") return "text-emerald-800 dark:text-emerald-400";
  if (s === "failed") return "text-rose-700 dark:text-rose-400";
  if (s === "running" || s === "queued")
    return "text-amber-800 dark:text-amber-300";
  return "text-fg-default";
}

function formatCount(value: number | undefined | null): string {
  if (value == null) return "—";
  return value.toLocaleString();
}

function truncateText(text: string, maxLen = 72): string {
  const trimmed = text.trim();
  if (trimmed.length <= maxLen) return trimmed;
  return `${trimmed.slice(0, maxLen - 1)}…`;
}

function formatJobReceived(job: AsyncJob): string {
  const result = job.result ?? {};
  const loaded =
    typeof result.tracts_loaded === "number" ? result.tracts_loaded : null;
  const indicators =
    typeof result.indicators_loaded === "number" ? result.indicators_loaded : null;
  const total =
    typeof result.tracts_total === "number" ? result.tracts_total : null;
  const counties =
    typeof result.counties_total === "number" ? result.counties_total : null;
  const blockGroups =
    typeof result.block_groups_total === "number" ? result.block_groups_total : null;

  if (loaded != null) {
    const parts = [
      total != null ? `${loaded}/${total} tracts` : `${loaded} tracts`,
      indicators != null ? `${indicators} indicators` : null,
      counties != null ? `${counties} counties` : null,
      blockGroups != null ? `${blockGroups} block groups` : null,
      job.params?.include_geometry === false ? "geometry skipped" : null,
    ].filter(Boolean);
    return parts.join(" · ");
  }
  if (job.error_log) return job.error_log;
  return "—";
}

function DataReceivedList({ items }: { items: string[] }) {
  return (
    <ul className="mt-2 space-y-1 text-xs text-fg-secondary">
      {items.map((item) => (
        <li key={item} className="flex gap-2">
          <span className="text-fg-dim">·</span>
          <span>{item}</span>
        </li>
      ))}
    </ul>
  );
}

function JobLogLines({ data }: { data: JobLogsResponse | null | undefined }) {
  if (data === undefined) {
    return <p className="mt-2 text-xs text-fg-muted">Loading log…</p>;
  }
  if (data === null || !data.lines.length) {
    return <p className="mt-2 text-xs text-fg-dim">No log entries.</p>;
  }
  return (
    <div className="mt-2 max-h-56 space-y-1 overflow-y-auto rounded border border-surface-border bg-surface-base/60 p-2">
      {data.lines.map((line, i) => {
        let text = line;
        try {
          text = JSON.stringify(JSON.parse(line), null, 2);
        } catch {
          /* raw line */
        }
        return (
          <pre
            key={i}
            className="whitespace-pre-wrap break-all font-mono text-[10px] text-fg-subtle"
          >
            {text}
          </pre>
        );
      })}
    </div>
  );
}

export function CensusSettingsPanel({ embedded = false }: { embedded?: boolean }) {
  const { fips: stateFips, state } = useStateScope();
  const [displayVintage, setDisplayVintage] = useState<number | null>(null);
  const [ingestVintage, setIngestVintage] = useState<number | "">("");
  const [includeGeometry, setIncludeGeometry] = useState(true);
  const [queueBusy, setQueueBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [lastJobId, setLastJobId] = useState<string | null>(null);
  const [jobs, setJobs] = useState<AsyncJob[] | null>(null);
  const [jobsLoading, setJobsLoading] = useState(false);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [logCache, setLogCache] = useState<
    Record<string, JobLogsResponse | null | undefined>
  >({});
  const [pendingDeleteJob, setPendingDeleteJob] = useState<AsyncJob | null>(null);
  const [deleteJobBusy, setDeleteJobBusy] = useState(false);
  const [deleteJobErr, setDeleteJobErr] = useState<string | null>(null);
  const [purgeData, setPurgeData] = useState(false);

  const censusSwrKey =
    stateFips && displayVintage != null
      ? `census-db-info-${stateFips}-${displayVintage}`
      : stateFips
        ? `census-db-info-${stateFips}-init`
        : null;

  const {
    data: census,
    mutate: mutateCensus,
    isLoading: censusLoading,
    error: censusError,
  } = useSWR<CensusDbInfo>(
    censusSwrKey,
    () => fetchCensusInfo(stateFips!, displayVintage ?? undefined),
  );

  useEffect(() => {
    if (!census || displayVintage != null) return;
    const preferred =
      census.available_vintages?.[0] ??
      census.by_vintage[0]?.vintage ??
      census.configured_acs_vintage;
    setDisplayVintage(preferred);
  }, [census, displayVintage]);

  useEffect(() => {
    if (census && ingestVintage === "") {
      setIngestVintage(census.configured_acs_vintage);
    }
  }, [census, ingestVintage]);

  const reloadJobs = useCallback(async () => {
    setJobsLoading(true);
    try {
      const data = await listJobs({
        kind: "census_ingest",
        limit: 20,
        state_fips: stateFips ?? undefined,
      });
      setJobs(data);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Failed to load jobs");
    } finally {
      setJobsLoading(false);
    }
  }, [stateFips]);

  useEffect(() => {
    void reloadJobs();
  }, [reloadJobs]);

  async function reloadJobsAndLogs() {
    await Promise.all([reloadJobs(), mutateCensus()]);
  }

  async function toggleExpand(jobId: string) {
    if (expandedId === jobId) {
      setExpandedId(null);
      setLogCache((prev) => {
        const next = { ...prev };
        delete next[jobId];
        return next;
      });
      return;
    }
    setExpandedId(jobId);
    setLogCache((prev) => ({ ...prev, [jobId]: undefined }));
    try {
      const log = await fetchJobLogs(jobId);
      setLogCache((prev) => ({ ...prev, [jobId]: log }));
    } catch {
      setLogCache((prev) => ({ ...prev, [jobId]: null }));
    }
  }

  function requestDeleteIngestJob(job: AsyncJob) {
    if (job.status === "running" || job.status === "queued") {
      setErr("Wait until the job finishes before deleting.");
      return;
    }
    setDeleteJobErr(null);
    setPurgeData(false);
    setPendingDeleteJob(job);
  }

  async function confirmDeleteIngestJob() {
    if (!pendingDeleteJob) return;
    setDeleteJobBusy(true);
    setDeleteJobErr(null);
    try {
      await deleteCensusIngestJob(pendingDeleteJob.id, { purgeData });
      if (expandedId === pendingDeleteJob.id) {
        setExpandedId(null);
      }
      setLogCache((prev) => {
        const next = { ...prev };
        delete next[pendingDeleteJob.id];
        return next;
      });
      setPendingDeleteJob(null);
      await (purgeData ? reloadJobsAndLogs() : reloadJobs());
    } catch (ex) {
      setDeleteJobErr(ex instanceof Error ? ex.message : "Delete failed");
    } finally {
      setDeleteJobBusy(false);
    }
  }

  async function queueIngest(e: React.FormEvent) {
    e.preventDefault();
    setErr(null);
    setQueueBusy(true);
    try {
      const accepted = await triggerCensusIngest({
        state_fips: stateFips ?? undefined,
        vintage: typeof ingestVintage === "number" ? ingestVintage : undefined,
        include_geometry: includeGeometry,
        overwrite: true,
      });
      setLastJobId(accepted.job_id);
      if (typeof ingestVintage === "number") {
        setDisplayVintage(ingestVintage);
      }
      await Promise.all([reloadJobs(), mutateCensus()]);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Census ingest failed");
    } finally {
      setQueueBusy(false);
    }
  }

  const censusJobs = filterAsyncJobsByState(jobs ?? [], stateFips);
  const resolvedIngestVintage =
    typeof ingestVintage === "number" ? ingestVintage : census?.configured_acs_vintage;
  const vintageOptions =
    census?.available_vintages?.length
      ? census.available_vintages
      : census?.by_vintage?.map((row) => row.vintage) ?? [];
  const stateLabel = state?.name ?? "selected state";

  const shell = embedded
    ? "p-5"
    : "rounded-lg border border-surface-border bg-surface-raised p-5";

  return (
    <div className={shell}>
      {!embedded ? (
        <SettingsSectionTitle>Census demographics</SettingsSectionTitle>
      ) : null}

      <SettingsPanelSection
        title="Loaded data">
      <div className="rounded-md border border-surface-border bg-surface-base px-4 py-3 text-sm">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <p className="text-xs font-semibold uppercase tracking-wider text-fg-soft">
            Inventory
          </p>
          {vintageOptions.length ? (
            <label className="flex flex-col gap-1 text-[11px] font-medium text-fg-soft">
              Show data for year
              <select
                value={displayVintage ?? ""}
                onChange={(e) =>
                  setDisplayVintage(parseInt(e.target.value, 10) || null)
                }
                className="min-w-[6rem] rounded-md border border-surface-border bg-surface-input px-2 py-1 text-xs text-fg-default"
              >
                {vintageOptions.map((year) => (
                  <option key={year} value={year}>
                    {year}
                  </option>
                ))}
              </select>
            </label>
          ) : null}
        </div>
        {censusLoading && displayVintage == null ? (
          <p className="mt-2 text-fg-muted">Loading census inventory…</p>
        ) : censusLoading ? (
          <p className="mt-2 text-fg-muted">Loading {displayVintage} data…</p>
        ) : censusError ? (
          <p className="mt-2 text-rose-400">Failed to load census inventory.</p>
        ) : census ? (
          <div className="mt-2">
            <CensusInventorySummary
              info={census}
              stateFips={stateFips}
              stateName={state?.name}
            />
          </div>
        ) : (
          <p className="mt-2 text-amber-800 dark:text-amber-300">
            No census data loaded — run ingest below.
          </p>
        )}
      </div>

      {!census?.api_key_configured ? (
        <p className="mt-2 text-xs text-amber-800 dark:text-amber-300">
          Set <span className="font-mono">CENSUS_API_KEY</span> in the API
          environment before running ingest.
        </p>
      ) : null}
      </SettingsPanelSection>

      <SettingsPanelSection
        title="Run ingest">
      <form
        onSubmit={queueIngest}
        className="flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-end"
      >
        <label className="flex min-w-[120px] flex-col gap-1 text-xs font-medium text-fg-soft">
          Ingest ACS vintage
          <input
            type="number"
            min={2010}
            max={2030}
            value={resolvedIngestVintage ?? ""}
            onChange={(e) =>
              setIngestVintage(
                parseInt(e.target.value, 10) ||
                  census?.configured_acs_vintage ||
                  2022,
              )
            }
            className="rounded-md border border-surface-border bg-surface-input px-3 py-2 text-sm text-fg-default"
          />
        </label>
        <label className="flex items-center gap-2 text-xs text-fg-soft">
          <input
            type="checkbox"
            checked={includeGeometry}
            onChange={(e) => setIncludeGeometry(e.target.checked)}
            className="rounded border-surface-border"
          />
          Include tract geometry
        </label>
        <button
          type="submit"
          disabled={queueBusy || !census?.api_key_configured}
          className="rounded-md bg-accent px-4 py-2 text-sm font-medium text-surface-base hover:bg-accent-muted disabled:opacity-50"
        >
          {queueBusy ? "Queueing…" : "Run census ingest"}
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

      <SettingsPanelSection
        title="Ingest runs">
        <div className="mb-3 flex flex-wrap items-center gap-2 border-b border-surface-border pb-3">
          <SettingsSubsectionTitle className="mb-0 border-0 pb-0">
            Job log
          </SettingsSubsectionTitle>
          <button
            type="button"
            onClick={() => void reloadJobsAndLogs()}
            disabled={jobsLoading}
            className="rounded-md border border-surface-border bg-surface-base px-2.5 py-1 text-[11px] font-medium text-fg-secondary hover:border-accent/40 hover:text-fg-default disabled:opacity-50"
          >
            {jobsLoading ? "Reloading…" : "Reload"}
          </button>
        </div>
        {jobsLoading && !censusJobs.length ? (
          <p className="text-sm text-fg-secondary">Loading jobs…</p>
        ) : !censusJobs.length ? (
          <p className="text-sm text-fg-secondary">No census ingest jobs yet.</p>
        ) : (
          <div className="overflow-x-auto rounded-lg border border-surface-border">
            <table className="w-full min-w-[880px] text-left text-sm">
              <thead className="border-b border-surface-border bg-surface-base text-xs font-semibold uppercase tracking-wide text-fg-secondary">
                <tr>
                  <th className="px-3 py-2">Created</th>
                  <th className="px-3 py-2">Job ID</th>
                  <th className="px-3 py-2">State</th>
                  <th className="px-3 py-2">Vintage</th>
                  <th className="px-3 py-2">Status</th>
                  <th className="px-3 py-2">Received</th>
                  <th className="px-3 py-2 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-surface-border">
                {censusJobs.map((job) => {
                  const expanded = expandedId === job.id;
                  const receivedText = formatJobReceived(job);
                  const receivedDisplay = truncateText(receivedText);
                  return (
                    <Fragment key={job.id}>
                      <tr className="bg-surface-base/50">
                        <td className="whitespace-nowrap px-3 py-2 text-xs tabular-nums text-fg-secondary">
                          {new Date(job.created_at).toLocaleString()}
                        </td>
                        <td className="max-w-[220px] px-3 py-2 font-mono text-[10px] break-all text-fg-muted">
                          {job.id}
                        </td>
                        <td className="px-3 py-2 font-mono text-xs">
                          {formatJobStateFips(job)}
                        </td>
                        <td className="px-3 py-2 font-mono text-xs">
                          {String(job.params?.vintage ?? "—")}
                        </td>
                        <td className={`px-3 py-2 text-xs ${statusClass(job.status)}`}>
                          {job.status}
                        </td>
                        <td
                          className="max-w-[14rem] px-3 py-2 text-xs text-fg-muted"
                          title={receivedText !== receivedDisplay ? receivedText : undefined}
                        >
                          <span className="line-clamp-2 break-words">{receivedDisplay}</span>
                        </td>
                        <td className="space-x-2 px-3 py-2 text-right">
                          <button
                            type="button"
                            onClick={() => void toggleExpand(job.id)}
                            className="rounded border border-surface-border px-2 py-1 text-[11px] font-medium text-fg-secondary hover:border-accent/50 hover:text-fg-default"
                          >
                            {expanded ? "Hide log" : "View log"}
                          </button>
                          <button
                            type="button"
                            onClick={() => requestDeleteIngestJob(job)}
                            disabled={job.status === "running" || job.status === "queued"}
                            title={
                              job.status === "running" || job.status === "queued"
                                ? "Cannot delete while job is queued or running"
                                : "Delete job record"
                            }
                            className="rounded border border-rose-600/35 px-2 py-1 text-[11px] font-medium text-rose-800 hover:border-rose-500/50 disabled:opacity-50 dark:border-rose-500/40 dark:text-rose-200 dark:hover:border-rose-400/60"
                          >
                            Delete
                          </button>
                        </td>
                      </tr>
                      {expanded ? (
                        <tr>
                          <td colSpan={7} className="bg-surface-base/30 px-3 py-2">
                            <p className="font-mono text-[10px] break-all text-fg-dim">
                              {job.id}
                            </p>
                            <JobLogLines data={logCache[job.id]} />
                          </td>
                        </tr>
                      ) : null}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </SettingsPanelSection>
      {pendingDeleteJob ? (
        <ConfirmDeleteModal
          title="Delete this census ingest job?"
          description={
            <>
              <p className="font-mono text-[10px] text-fg-muted">
                {pendingDeleteJob.id}
              </p>
              <p className="text-xs text-fg-muted">
                State {String(pendingDeleteJob.params?.state_fips ?? "—")} · vintage{" "}
                {String(pendingDeleteJob.params?.vintage ?? "—")}
              </p>
              <label className="mt-3 flex items-start gap-2 rounded-md border border-surface-border bg-surface-base px-3 py-2 text-xs text-fg-soft">
                <input
                  type="checkbox"
                  checked={purgeData}
                  onChange={(e) => setPurgeData(e.target.checked)}
                  className="mt-0.5 h-3.5 w-3.5"
                />
                <span>
                  Also remove loaded census data for vintage{" "}
                  <span className="font-mono">
                    {String(pendingDeleteJob.params?.vintage ?? "—")}
                  </span>{" "}
                  from the database (only allowed when this is the latest job for
                  that year).
                </span>
              </label>
              <p className="mt-2 text-xs text-rose-300/90">
                {purgeData
                  ? "The job record, its log file, and that year's census demographics will be permanently deleted."
                  : "The job record and its log file will be removed. Loaded census data in the database is not deleted."}
              </p>
            </>
          }
          confirmLabel={purgeData ? "Delete job + data" : "Delete job"}
          busy={deleteJobBusy}
          error={deleteJobErr}
          onClose={() => {
            if (deleteJobBusy) return;
            setPendingDeleteJob(null);
            setDeleteJobErr(null);
          }}
          onConfirm={() => void confirmDeleteIngestJob()}
        />
      ) : null}
    </div>
  );
}
