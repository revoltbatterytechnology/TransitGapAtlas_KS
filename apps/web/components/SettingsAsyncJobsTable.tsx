"use client";

import { Fragment, useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import {
  fetchJobLogs,
  listJobs,
  type AsyncJob,
  type JobLogsResponse,
} from "@/lib/api";
import {
  filterAsyncJobsByState,
  formatJobStateFips,
} from "@/lib/jobScope";
import { ConfirmDeleteModal } from "@/components/ConfirmDeleteModal";
import { SettingsSubsectionTitle } from "@/components/SettingsSectionTitle";

function statusClass(status: string): string {
  const s = status.toLowerCase();
  if (s === "succeeded") return "text-emerald-800 dark:text-emerald-400";
  if (s === "failed") return "text-rose-700 dark:text-rose-400";
  if (s === "running" || s === "queued")
    return "text-amber-800 dark:text-amber-300";
  return "text-fg-default";
}

function truncateText(text: string, maxLen = 72): string {
  const trimmed = text.trim();
  if (trimmed.length <= maxLen) return trimmed;
  return `${trimmed.slice(0, maxLen - 1)}…`;
}

function defaultFormatReceived(job: AsyncJob): string {
  const result = job.result ?? {};
  const parts: string[] = [];

  if (typeof result.rows_fetched === "number") {
    parts.push(`${result.rows_fetched} rows fetched`);
  }
  if (typeof result.block_groups_written === "number") {
    parts.push(`${result.block_groups_written} block groups`);
  }
  if (typeof result.total_jobs === "number") {
    parts.push(`${result.total_jobs} jobs`);
  }
  if (typeof result.written === "number") {
    parts.push(`${result.written} written`);
  }
  if (typeof result.derived === "number") {
    parts.push(`${result.derived} derived`);
  }
  if (typeof result.skipped === "number") {
    parts.push(`${result.skipped} skipped`);
  }
  if (typeof result.fetched_rows === "number") {
    parts.push(`${result.fetched_rows} fetched`);
  }
  if (typeof result.origin_count === "number") {
    parts.push(`${result.origin_count} origins`);
  }
  if (typeof result.average_connectivity === "number") {
    parts.push(`avg connectivity ${result.average_connectivity}`);
  }
  if (typeof result.tracts_loaded === "number") {
    parts.push(`${result.tracts_loaded} tracts`);
  }
  if (typeof result.indicators_loaded === "number") {
    parts.push(`${result.indicators_loaded} indicators`);
  }

  if (parts.length) return parts.join(" · ");
  if (job.error_log) return job.error_log;
  return "—";
}

function firstLogObject(lines: string[]): unknown | null {
  for (const line of lines) {
    try {
      return JSON.parse(line) as unknown;
    } catch {
      /* raw line */
    }
  }
  return null;
}

function JobLogLines({ data }: { data: JobLogsResponse | null | undefined }) {
  if (data === undefined) {
    return <p className="mt-2 text-xs text-fg-muted p-5">Loading log…</p>;
  }
  if (data === null || !data.lines.length) {
    return <p className="mt-2 text-xs text-fg-dim p-5">No log entries.</p>;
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

export function SettingsAsyncJobsTable({
  jobKind,
  stateFips,
  title,
  limit = 20,
  formatReceived = defaultFormatReceived,
  reloadToken,
  deleteJob,
  allowDeleteWhileActive = false,
  deleteModalContent,
  onDeleted,
  rerunJob,
  rerunLabel = "Rerun",
  disableRerunWhileActive = false,
}: {
  jobKind: string;
  stateFips?: string | null;
  title: string;
  limit?: number;
  formatReceived?: (job: AsyncJob) => string;
  reloadToken?: string | number;
  deleteJob?: (jobId: string) => Promise<unknown>;
  allowDeleteWhileActive?: boolean;
  deleteModalContent?: (job: AsyncJob) => ReactNode;
  onDeleted?: () => void | Promise<unknown>;
  rerunJob?: (job: AsyncJob) => Promise<unknown>;
  rerunLabel?: string;
  disableRerunWhileActive?: boolean;
}) {
  const [jobs, setJobs] = useState<AsyncJob[] | null>(null);
  const [jobsLoading, setJobsLoading] = useState(false);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [logCache, setLogCache] = useState<
    Record<string, JobLogsResponse | null | undefined>
  >({});
  const [pendingDeleteJob, setPendingDeleteJob] = useState<AsyncJob | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteErr, setDeleteErr] = useState<string | null>(null);
  const [rerunBusyId, setRerunBusyId] = useState<string | null>(null);
  const [rerunErr, setRerunErr] = useState<string | null>(null);

  const reloadJobs = useCallback(async () => {
    setJobsLoading(true);
    try {
      const data = await listJobs({
        kind: jobKind,
        limit,
        state_fips: stateFips ?? undefined,
      });
      setJobs(data);
    } catch {
      setJobs([]);
    } finally {
      setJobsLoading(false);
    }
  }, [jobKind, limit, stateFips]);

  useEffect(() => {
    void reloadJobs();
  }, [reloadJobs, reloadToken]);

  const filteredJobs = useMemo(
    () => filterAsyncJobsByState(jobs ?? [], stateFips),
    [jobs, stateFips],
  );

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

  async function handleRerun(job: AsyncJob) {
    if (!rerunJob) return;
    setRerunErr(null);
    setRerunBusyId(job.id);
    try {
      await rerunJob(job);
      await reloadJobs();
    } catch (ex) {
      setRerunErr(ex instanceof Error ? ex.message : "Rerun failed");
    } finally {
      setRerunBusyId(null);
    }
  }

  function requestDelete(job: AsyncJob) {
    if (!deleteJob) return;
    if (
      !allowDeleteWhileActive &&
      (job.status === "running" || job.status === "queued")
    ) {
      setDeleteErr("Wait until the job finishes before deleting.");
      return;
    }
    setDeleteErr(null);
    setPendingDeleteJob(job);
  }

  async function confirmDelete() {
    if (!pendingDeleteJob || !deleteJob) return;
    setDeleteBusy(true);
    setDeleteErr(null);
    try {
      await deleteJob(pendingDeleteJob.id);
      if (expandedId === pendingDeleteJob.id) {
        setExpandedId(null);
      }
      setLogCache((prev) => {
        const next = { ...prev };
        delete next[pendingDeleteJob.id];
        return next;
      });
      setPendingDeleteJob(null);
      await reloadJobs();
      await onDeleted?.();
    } catch (ex) {
      setDeleteErr(ex instanceof Error ? ex.message : "Delete failed");
    } finally {
      setDeleteBusy(false);
    }
  }

  return (
    <div className="mt-0">
      <div className="mb-3 flex flex-wrap items-center gap-2 border-b border-surface-border pb-3">
        <SettingsSubsectionTitle className="mb-0 border-0 pb-0">
          {title}
        </SettingsSubsectionTitle>
        <button
          type="button"
          onClick={() => void reloadJobs()}
          disabled={jobsLoading}
          className="rounded-md border border-surface-border bg-surface-base px-2.5 py-1 text-[11px] font-medium text-fg-secondary hover:border-accent/40 hover:text-fg-default disabled:opacity-50"
        >
          {jobsLoading ? "Reloading…" : "Reload"}
        </button>
      </div>
      {rerunErr ? (
        <p className="mb-3 text-xs text-rose-400">{rerunErr}</p>
      ) : null}
      {jobsLoading && !filteredJobs.length ? (
        <p className="text-sm text-fg-secondary p-5">Loading runs…</p>
      ) : !filteredJobs.length ? (
        <p className="text-sm text-fg-secondary p-5">No runs yet.</p>
      ) : (
        <div className="overflow-x-auto rounded-lg border border-surface-border">
          <table className="w-full min-w-[880px] text-left text-sm">
            <thead className="border-b border-surface-border bg-surface-base text-xs font-semibold uppercase tracking-wide text-fg-secondary">
              <tr>
                <th className="px-3 py-2">Created</th>
                <th className="px-3 py-2">Run ID</th>
                <th className="px-3 py-2">State</th>
                <th className="px-3 py-2">Status</th>
                <th className="px-3 py-2">Received</th>
                <th className="px-3 py-2 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-surface-border">
              {filteredJobs.map((job) => {
                const expanded = expandedId === job.id;
                const receivedText = formatReceived(job);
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
                      <td className={`px-3 py-2 text-xs ${statusClass(job.status)}`}>
                        {job.status}
                      </td>
                      <td
                        className="max-w-[14rem] px-3 py-2 text-xs text-fg-muted"
                        title={
                          receivedText !== receivedDisplay ? receivedText : undefined
                        }
                      >
                        <span className="line-clamp-2 break-words">
                          {receivedDisplay}
                        </span>
                      </td>
                      <td className="space-x-2 px-3 py-2 text-right">
                        <button
                          type="button"
                          onClick={() => void toggleExpand(job.id)}
                          className="rounded border border-surface-border px-2 py-1 text-[11px] font-medium text-fg-secondary hover:border-accent/50 hover:text-fg-default"
                        >
                          {expanded ? "Hide log" : "View log"}
                        </button>
                        {rerunJob ? (
                          <button
                            type="button"
                            onClick={() => void handleRerun(job)}
                            disabled={
                              rerunBusyId === job.id ||
                              (disableRerunWhileActive &&
                                (job.status === "running" ||
                                  job.status === "queued"))
                            }
                            title={
                              disableRerunWhileActive &&
                              (job.status === "running" ||
                                job.status === "queued")
                                ? "Cannot rerun while job is queued or running"
                                : "Queue a new run with the same parameters"
                            }
                            className="rounded border border-surface-border px-2 py-1 text-[11px] font-medium text-fg-secondary hover:border-accent/50 hover:text-fg-default disabled:opacity-50"
                          >
                            {rerunBusyId === job.id ? "Rerunning…" : rerunLabel}
                          </button>
                        ) : null}
                        {deleteJob ? (
                          <button
                            type="button"
                            onClick={() => requestDelete(job)}
                            disabled={
                              !allowDeleteWhileActive &&
                              (job.status === "running" || job.status === "queued")
                            }
                            title={
                              !allowDeleteWhileActive &&
                              (job.status === "running" || job.status === "queued")
                                ? "Cannot delete while job is queued or running"
                                : "Delete run and related data"
                            }
                            className="rounded border border-rose-600/35 px-2 py-1 text-[11px] font-medium text-rose-800 hover:border-rose-500/50 disabled:opacity-50 dark:border-rose-500/40 dark:text-rose-200 dark:hover:border-rose-400/60"
                          >
                            Delete
                          </button>
                        ) : null}
                      </td>
                    </tr>
                    {expanded ? (
                      <tr>
                        <td colSpan={6} className="bg-surface-base/30 px-3 py-2">
                          <p className="font-mono text-[10px] break-all text-fg-dim">
                            {job.id}
                          </p>
                          <p className="mt-2 text-[10px] font-semibold uppercase tracking-wider text-fg-muted">
                            Step log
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
      {pendingDeleteJob && deleteJob && deleteModalContent ? (
        <ConfirmDeleteModal
          title="Delete this run?"
          description={deleteModalContent(pendingDeleteJob)}
          confirmLabel="Delete run"
          busy={deleteBusy}
          error={deleteErr}
          onClose={() => {
            if (deleteBusy) return;
            setPendingDeleteJob(null);
            setDeleteErr(null);
          }}
          onConfirm={() => void confirmDelete()}
        />
      ) : null}
    </div>
  );
}
