"use client";

import { useEffect, useState } from "react";
import useSWR from "swr";
import {
  API_BASE_URL,
  apiDelete,
  apiPost,
  fetchAnalysisLogs,
  insightRunCanStop,
  insightRunsApiUrl,
  stopInsightRun,
  swrFetcher,
  type InsightRunSummary,
  type InsightScope,
  type LogReadResponse,
  readStoredInsightConfig,
  readStoredInsightScope,
  writeStoredInsightScope,
} from "@/lib/api";
import { ConfirmDeleteModal } from "@/components/ConfirmDeleteModal";
import { FeedImportLogSection } from "./FeedImportLogSection";
import { SettingsSectionTitle, SettingsSubsectionTitle } from "@/components/SettingsSectionTitle";
import { useStateScope } from "@/lib/useStateScope";

const fetcher = swrFetcher;

type FeedScopeKind = "feed_id" | "feed_import_id";

function statusClass(status: string): string {
  const s = status.toLowerCase();
  if (s === "succeeded") return "text-emerald-800 dark:text-emerald-400";
  if (s === "failed") return "text-rose-700 dark:text-rose-400";
  if (s === "running" || s === "queued")
    return "text-amber-800 dark:text-amber-300";
  return "text-fg-default";
}

function buildInsightScope(
  kind: FeedScopeKind | "statewide",
  value: string,
  analysisRunId: string,
  stateFips?: string | null,
): InsightScope | null {
  const v = value.trim();
  const gapId = analysisRunId.trim();
  const base: InsightScope = {};
  if (gapId) base.analysis_run_id = gapId;
  if (stateFips) base.state_fips = stateFips;
  if (kind === "statewide" || !v) {
    return Object.keys(base).length ? base : null;
  }
  if (kind === "feed_id") return { ...base, feed_ids: [v] };
  return { ...base, feed_import_id: v };
}

function formatFeedScope(scope: InsightScope | null): string {
  if (!scope) return "statewide";
  if (scope.feed_import_id) return `feed_import_id=${scope.feed_import_id}`;
  if (scope.feed_ids?.length) {
    return `feed_id=${scope.feed_ids[0]}`;
  }
  return "statewide";
}

function formatRunScope(run: InsightRunSummary): string {
  return run.analysis_run_id
    ? run.analysis_run_id
    : "—";
}

export function InsightsRunsLog({ embedded = false }: { embedded?: boolean }) {
  const { fips: stateFips } = useStateScope();
  const runsUrl = insightRunsApiUrl(25, stateFips);
  const { data, mutate, isLoading, isValidating } = useSWR<InsightRunSummary[]>(
    runsUrl,
    fetcher,
  );

  const [scopeKind, setScopeKind] = useState<FeedScopeKind | "statewide">(
    "feed_id",
  );
  const [scopeValue, setScopeValue] = useState("");
  const [analysisRunId, setAnalysisRunId] = useState("");
  const [queueBusy, setQueueBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [pendingDelete, setPendingDelete] = useState<InsightRunSummary | null>(
    null,
  );
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteErr, setDeleteErr] = useState<string | null>(null);
  const [rerunBusyId, setRerunBusyId] = useState<string | null>(null);
  const [stopBusyId, setStopBusyId] = useState<string | null>(null);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [logCache, setLogCache] = useState<
    Record<string, LogReadResponse | null | undefined>
  >({});
  const [storedScope, setStoredScope] = useState<InsightScope | null>(null);

  useEffect(() => {
    const stored = readStoredInsightScope();
    setStoredScope(stored);
    if (stored?.analysis_run_id) {
      setAnalysisRunId(stored.analysis_run_id);
    }
  }, []);

  async function queueRun(e: React.FormEvent) {
    e.preventDefault();
    setErr(null);
    if (scopeKind !== "statewide" && !scopeValue.trim()) {
      setErr("Enter the UUID for the selected scope.");
      return;
    }
    setQueueBusy(true);
    try {
      const scope = buildInsightScope(scopeKind, scopeValue, analysisRunId, stateFips);
      const body: Record<string, unknown> = {
        config: readStoredInsightConfig(),
        include_anomalies: true,
      };
      if (scope) {
        body.scope = scope;
        writeStoredInsightScope(scope);
      } else {
        writeStoredInsightScope(
          analysisRunId.trim()
            ? { analysis_run_id: analysisRunId.trim() }
            : null,
        );
      }
      setStoredScope(readStoredInsightScope());
      await apiPost("/insights/runs", body);
      setScopeValue("");
      await mutate();
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setQueueBusy(false);
    }
  }

  async function refreshRunLog(runId: string) {
    try {
      const log = await fetchAnalysisLogs(runId, "insights");
      setLogCache((prev) => ({ ...prev, [runId]: log }));
    } catch {
      setLogCache((prev) => ({ ...prev, [runId]: null }));
    }
  }

  async function rerunRun(run: InsightRunSummary) {
    setRerunBusyId(run.id);
    setErr(null);
    try {
      const body: Record<string, unknown> = {
        config: readStoredInsightConfig(),
        include_anomalies: true,
      };
      const gapId = (run.analysis_run_id || analysisRunId).trim();
      const scope = buildInsightScope(scopeKind, scopeValue, gapId, stateFips);
      if (scope) body.scope = scope;
      else if (gapId) body.scope = { analysis_run_id: gapId };
      await apiPost("/insights/runs", body);
      await mutate();
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setRerunBusyId(null);
    }
  }

  async function stopRun(runId: string) {
    setStopBusyId(runId);
    setErr(null);
    try {
      await stopInsightRun(runId);
      await mutate();
      if (expandedId === runId) await refreshRunLog(runId);
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setStopBusyId(null);
    }
  }

  async function confirmDeleteRun() {
    if (!pendingDelete) return;
    const id = pendingDelete.id;
    setDeleteBusy(true);
    setDeleteErr(null);
    try {
      await apiDelete(`/insights/runs/${id}`);
      await mutate(
        (prev) => prev?.filter((r) => r.id !== id) ?? [],
        { revalidate: false },
      );
      setLogCache((prev) => {
        const { [id]: _omit, ...rest } = prev;
        return rest;
      });
      if (expandedId === id) setExpandedId(null);
      setPendingDelete(null);
    } catch (e) {
      setDeleteErr((e as Error).message);
    } finally {
      setDeleteBusy(false);
    }
  }

  async function reloadRuns() {
    await mutate();
  }

  async function toggleExpand(runId: string) {
    if (expandedId === runId) {
      setExpandedId(null);
      setLogCache((prev) => {
        const next = { ...prev };
        delete next[runId];
        return next;
      });
      return;
    }
    setExpandedId(runId);
    setLogCache((prev) => ({ ...prev, [runId]: undefined }));
    await refreshRunLog(runId);
  }

  const content = (
    <>
      {!embedded ? (
        <SettingsSectionTitle>AI Insights runs</SettingsSectionTitle>
      ) : (
        <SettingsSubsectionTitle className="border-t border-surface-border pt-4">
          Runs
        </SettingsSubsectionTitle>
      )}

      <form
        onSubmit={queueRun}
        className="mt-4 flex flex-col gap-3"
      >
        <div className="flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-end">
          <label className="flex min-w-[200px] flex-col gap-1 text-xs font-medium text-fg-soft">
            Scope
            <select
              value={scopeKind}
              onChange={(e) =>
                setScopeKind(e.target.value as FeedScopeKind | "statewide")
              }
              className="rounded-md border border-surface-border bg-surface-input px-3 py-2 text-sm text-fg-default"
            >
              <option value="feed_id">feed_id</option>
              <option value="feed_import_id">feed_import_id</option>
              <option value="statewide">statewide (no feed filter)</option>
            </select>
          </label>
          <label className="flex min-w-[220px] flex-1 flex-col gap-1 text-xs font-medium text-fg-soft">
            Feed UUID
            <input
              value={scopeValue}
              onChange={(e) => setScopeValue(e.target.value)}
              placeholder={
                scopeKind === "statewide"
                  ? "—"
                  : "00000000-0000-0000-0000-000000000000"
              }
              disabled={scopeKind === "statewide"}
              className="rounded-md border border-surface-border bg-surface-input px-3 py-2 font-mono text-sm text-fg-default disabled:opacity-50"
            />
          </label>
          <label className="flex min-w-[220px] flex-1 flex-col gap-1 text-xs font-medium text-fg-soft">
            Gap analysis run id
            <input
              value={analysisRunId}
              onChange={(e) => setAnalysisRunId(e.target.value)}
              placeholder="00000000-0000-0000-0000-000000000000"
              className="rounded-md border border-surface-border bg-surface-input px-3 py-2 font-mono text-sm text-fg-default"
            />
          </label>
          <button
            type="submit"
            disabled={queueBusy}
            className="rounded-md bg-accent px-4 py-2 text-sm font-medium text-surface-base hover:bg-accent-muted disabled:opacity-50"
          >
            {queueBusy ? "Queueing…" : "Queue insight run"}
          </button>
        </div>
        {err ? <p className="w-full text-sm text-rose-400">{err}</p> : null}
      </form>

      {storedScope ? (
        <p className="mt-2 text-[11px] text-fg-muted">
          Last stored scope:{" "}
          <span className="font-mono text-fg-soft">
            {formatFeedScope(storedScope)}
            {storedScope.analysis_run_id
              ? ` · gap=${storedScope.analysis_run_id}`
              : ""}
          </span>
        </p>
      ) : null}

      <div className="mt-6">
        {!isLoading ? (
          <div className="mb-3 flex flex-wrap items-center gap-2 border-b border-surface-border pb-3">
            <span className="text-sm font-semibold uppercase tracking-wider text-fg-soft">
              Recent runs
            </span>
            <button
              type="button"
              onClick={() => void reloadRuns()}
              disabled={isValidating}
              className="rounded-md border border-surface-border bg-surface-base px-2.5 py-1 text-[11px] font-medium text-fg-secondary hover:border-accent/40 hover:text-fg-default disabled:opacity-50"
            >
              {isValidating ? "Reloading…" : "Reload"}
            </button>
          </div>
        ) : null}
        {isLoading ? (
          <p className="text-sm text-fg-secondary">Loading runs…</p>
        ) : !data?.length ? (
          <p className="text-sm text-fg-secondary">No insight runs yet.</p>
        ) : (
          <div className="overflow-x-auto rounded-lg border border-surface-border">
            <table className="w-full min-w-[900px] text-left text-sm">
              <thead className="sticky top-0 z-10 border-b border-surface-border bg-surface-base text-xs font-semibold uppercase tracking-wide text-fg-secondary dark:bg-surface-raised dark:text-fg-default">
                <tr>
                  <th className="px-3 py-2">Run ID</th>
                  <th className="px-3 py-2">Created</th>
                  <th className="px-3 py-2">Status</th>
                  <th className="px-3 py-2">Model</th>
                  <th className="px-3 py-2">Gap run id</th>
                  <th className="px-3 py-2 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-surface-border">
                {data.map((run) => {
                  const expanded = expandedId === run.id;
                  return (
                    <>
                      <tr key={run.id} className="bg-surface-base/40">
                        <td className="px-3 py-2 font-mono text-[10px] leading-snug break-all text-fg-secondary">
                          {run.id}
                        </td>
                        <td className="whitespace-nowrap px-3 py-2 text-xs tabular-nums text-fg-secondary">
                          {run.created_at
                            ? new Date(run.created_at).toLocaleString()
                            : "—"}
                        </td>
                        <td className="px-3 py-2 text-xs font-medium">
                          <span className={statusClass(run.status)}>
                            {run.status}
                          </span>
                        </td>
                        <td className="px-3 py-2 text-xs text-fg-secondary">
                          {run.model}
                        </td>
                        <td className="px-3 py-2 font-mono text-[10px] leading-snug break-all text-fg-secondary">
                          {formatRunScope(run)}
                        </td>
                        <td className="space-x-2 px-3 py-2 text-right">
                          {insightRunCanStop(run.status) ? (
                            <button
                              type="button"
                              disabled={stopBusyId === run.id}
                              onClick={() => void stopRun(run.id)}
                              className="rounded border border-amber-600/40 px-2 py-1 text-[11px] font-medium text-amber-900 hover:border-amber-500/60 disabled:opacity-50 dark:border-amber-500/40 dark:text-amber-200"
                            >
                              {stopBusyId === run.id ? "Stopping…" : "Stop"}
                            </button>
                          ) : (
                            <button
                              type="button"
                              disabled={!!rerunBusyId}
                              onClick={() => void rerunRun(run)}
                              className="rounded border border-surface-border px-2 py-1 text-[11px] font-medium text-fg-secondary hover:border-accent/50 hover:text-fg-default disabled:opacity-50"
                            >
                              {rerunBusyId === run.id ? "Queueing…" : "Re-run"}
                            </button>
                          )}
                          <button
                            type="button"
                            onClick={() => void toggleExpand(run.id)}
                            className="rounded border border-surface-border px-2 py-1 text-[11px] font-medium text-fg-secondary hover:border-accent/50 hover:text-fg-default"
                          >
                            {expanded ? "Hide log" : "View log"}
                          </button>
                          <button
                            type="button"
                            onClick={() => {
                              setDeleteErr(null);
                              setPendingDelete(run);
                            }}
                            className="rounded border border-rose-600/35 px-2 py-1 text-[11px] font-medium text-rose-800 hover:border-rose-500/50 dark:border-rose-500/40 dark:text-rose-200 dark:hover:border-rose-400/60"
                          >
                            Delete
                          </button>
                        </td>
                      </tr>
                      {expanded ? (
                        <tr key={`${run.id}-log`}>
                          <td colSpan={6} className="bg-surface-base/30 p-3">
                            <FeedImportLogSection
                              title={`insights_${run.id}.ndjson`}
                              data={logCache[run.id]}
                            />
                          </td>
                        </tr>
                      ) : null}
                    </>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
      {pendingDelete ? (
        <ConfirmDeleteModal
          title="Delete this AI insights run?"
          description={
            <>
              <p className="font-mono text-[10px] text-fg-muted">
                {pendingDelete.id}
              </p>
              <p className="text-xs text-fg-muted">
                Gap run: {formatRunScope(pendingDelete)}
              </p>
              <p className="mt-2 text-xs text-rose-300/90">
                Insights, anomalies, and logs for this run will be removed. This
                cannot be undone.
              </p>
            </>
          }
          confirmLabel="Delete run"
          busy={deleteBusy}
          error={deleteErr}
          onClose={() => {
            if (deleteBusy) return;
            setPendingDelete(null);
            setDeleteErr(null);
          }}
          onConfirm={() => void confirmDeleteRun()}
        />
      ) : null}
    </>
  );

  if (embedded) return content;

  return (
    <div className="rounded-lg border border-surface-border bg-surface-raised p-5">
      {content}
    </div>
  );
}
