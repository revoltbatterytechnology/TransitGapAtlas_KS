"use client";

import { useCallback, useState } from "react";
import useSWR from "swr";
import {
  API_BASE_URL,
  fetchTazSummary,
  listJobs,
  triggerTazIngest,
  type AsyncJob,
  type TazSummaryRow,
} from "@/lib/api";
import { SettingsSectionTitle } from "@/components/SettingsSectionTitle";
import { filterAsyncJobsByState, formatJobStateFips } from "@/lib/jobScope";
import { useStateScope } from "@/lib/useStateScope";

const summaryFetcher = () => fetchTazSummary();

function statusClass(status: string): string {
  const s = status.toLowerCase();
  if (s === "succeeded") return "text-emerald-800 dark:text-emerald-400";
  if (s === "failed") return "text-rose-700 dark:text-rose-400";
  if (s === "running" || s === "queued")
    return "text-amber-800 dark:text-amber-300";
  return "text-fg-default";
}

export function TazSettingsPanel() {
  const { fips: stateFips } = useStateScope();
  const [vintage, setVintage] = useState(2020);
  const [queueBusy, setQueueBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [lastJobId, setLastJobId] = useState<string | null>(null);

  const [jobs, setJobs] = useState<AsyncJob[] | null>(null);
  const [jobsLoading, setJobsLoading] = useState(false);

  const {
    data: summary,
    mutate: mutateSummary,
    isLoading: summaryLoading,
  } = useSWR("taz-summary", summaryFetcher);

  const reloadJobs = useCallback(async () => {
    setJobsLoading(true);
    try {
      const data = await listJobs({
        kind: "taz_ingest",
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

  const stateRows: TazSummaryRow[] = (summary?.rows ?? []).filter(
    (r) => !stateFips || r.state_fips === stateFips,
  );
  const totalForState = stateRows.reduce((n, r) => n + r.count, 0);

  async function queueIngest(e: React.FormEvent) {
    e.preventDefault();
    setErr(null);
    setQueueBusy(true);
    try {
      const accepted = await triggerTazIngest({
        state_fips: stateFips ?? undefined,
        vintage,
      });
      setLastJobId(accepted.job_id);
      await Promise.all([reloadJobs(), mutateSummary()]);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "TAZ ingest failed");
    } finally {
      setQueueBusy(false);
    }
  }

  const tazJobs = filterAsyncJobsByState(jobs ?? [], stateFips);
  const jobsLoaded = jobs !== null;

  return (
    <div className="rounded-lg border border-surface-border bg-surface-raised p-5">
      <SettingsSectionTitle>TAZ boundaries</SettingsSectionTitle>

      <div className="mt-4 rounded-md border border-surface-border bg-surface-base px-3 py-2 text-sm">
        {summaryLoading ? (
          <span className="text-fg-muted p-5">Loading TAZ inventory…</span>
        ) : totalForState > 0 ? (
          <span className="text-fg-default">
            <span className="font-mono tabular-nums">{totalForState}</span> TAZ
            polygon{totalForState === 1 ? "" : "s"} loaded for state FIPS{" "}
            <span className="font-mono">{stateFips ?? "—"}</span>
          </span>
        ) : (
          <span className="text-amber-800 dark:text-amber-300">
            No TAZ polygons in the database for this state — queue an ingest
            below.
          </span>
        )}
      </div>

      {stateRows.length ? (
        <ul className="mt-2 space-y-1 text-[11px] text-fg-muted">
          {stateRows.map((r) => (
            <li key={`${r.state_fips}-${r.vintage}-${r.source}`}>
              vintage {r.vintage} · {r.source} ·{" "}
              <span className="font-mono tabular-nums">{r.count}</span>
            </li>
          ))}
        </ul>
      ) : null}

      <form
        onSubmit={queueIngest}
        className="mt-4 flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-end"
      >
        <label className="flex min-w-[120px] flex-col gap-1 text-xs font-medium text-fg-soft">
          Vintage
          <input
            type="number"
            min={2000}
            max={2030}
            value={vintage}
            onChange={(e) => setVintage(parseInt(e.target.value, 10) || 2020)}
            className="rounded-md border border-surface-border bg-surface-input px-3 py-2 text-sm text-fg-default"
          />
        </label>
        <button
          type="submit"
          disabled={queueBusy}
          className="rounded-md bg-accent px-4 py-2 text-sm font-medium text-surface-base hover:bg-accent-muted disabled:opacity-50"
        >
          {queueBusy ? "Queueing…" : "Queue TAZ ingest"}
        </button>
        {err ? <p className="w-full text-sm text-rose-400">{err}</p> : null}
      </form>

      {lastJobId ? (
        <p className="mt-2 text-[11px] text-fg-muted">
          Last queued job:{" "}
          <a
            href={`${API_BASE_URL}/jobs/${lastJobId}`}
            className="font-mono text-fg-soft underline"
            target="_blank"
            rel="noreferrer"
          >
            {lastJobId.slice(0, 8)}…
          </a>
        </p>
      ) : null}

      <div className="mt-6">
        <div className="mb-3 flex flex-wrap items-center gap-2 border-b border-surface-border pb-3">
          <span className="text-sm font-semibold uppercase tracking-wider text-fg-soft">
            Recent TAZ ingest jobs
          </span>
          <button
            type="button"
            onClick={() => void Promise.all([reloadJobs(), mutateSummary()])}
            disabled={jobsLoading}
            className="rounded-md border border-surface-border bg-surface-base px-2.5 py-1 text-[11px] font-medium text-fg-secondary hover:border-accent/40 hover:text-fg-default disabled:opacity-50"
          >
            {jobsLoading ? "Reloading…" : "Reload"}
          </button>
        </div>
        {jobsLoading ? (
          <p className="text-sm text-fg-secondary p-5">Loading jobs…</p>
        ) : !jobsLoaded ? (
          <p className="text-sm text-fg-secondary p-5">
            Click Reload to load recent TAZ ingest jobs.
          </p>
        ) : !tazJobs.length ? (
          <p className="text-sm text-fg-secondary p-5">No TAZ ingest jobs yet.</p>
        ) : (
          <div className="overflow-x-auto rounded-lg border border-surface-border">
            <table className="w-full min-w-[640px] text-left text-sm">
              <thead className="border-b border-surface-border bg-surface-base text-xs font-semibold uppercase tracking-wide text-fg-secondary">
                <tr>
                  <th className="px-3 py-2">Job</th>
                  <th className="px-3 py-2">State</th>
                  <th className="px-3 py-2">Status</th>
                  <th className="px-3 py-2">Result</th>
                  <th className="px-3 py-2">Created</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-surface-border">
                {tazJobs.map((job: AsyncJob) => {
                  const result = job.result ?? {};
                  const fetched =
                    typeof result.fetched === "number" ? result.fetched : null;
                  const inserted =
                    typeof result.inserted === "number" ? result.inserted : null;
                  return (
                    <tr key={job.id} className="bg-surface-base/50">
                      <td className="px-3 py-2 font-mono text-xs">
                        {job.id.slice(0, 8)}
                      </td>
                      <td className="px-3 py-2 font-mono text-xs">
                        {formatJobStateFips(job)}
                      </td>
                      <td className={`px-3 py-2 text-xs ${statusClass(job.status)}`}>
                        {job.status}
                      </td>
                      <td className="px-3 py-2 text-xs text-fg-muted">
                        {fetched != null
                          ? `fetched ${fetched}${inserted != null ? ` · ins ${inserted}` : ""}`
                          : job.error_log
                            ? job.error_log.slice(0, 80)
                            : "—"}
                      </td>
                      <td className="px-3 py-2 text-xs text-fg-muted">
                        {new Date(job.created_at).toLocaleString()}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
