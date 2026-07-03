"use client";

import { useEffect, useState } from "react";
import useSWR from "swr";
import {
  API_BASE_URL,
  apiDelete,
  apiPost,
  fetchAnalysisLogs,
  type AnalysisRun,
  type LogReadResponse,
  fetchGapConfig,
  fetchGapScope,
  swrFetcher,
  saveGapScope,
  type FeedScopeStored,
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

function formatRunScope(run: AnalysisRun): string {
  const params = run.params as Record<string, unknown> | null;
  if (!params) return "—";
  if (params.feed_import_id) return `feed_import_id: ${params.feed_import_id}`;
  const feeds = params.feed_ids;
  if (Array.isArray(feeds) && feeds.length)
    return `feed_id: ${feeds[0]}`;
  return "statewide";
}

export function GapAnalysisRunsLog({ embedded = false }: { embedded?: boolean }) {
  const { fips: stateFips } = useStateScope();
  const listUrl = stateFips
    ? `${API_BASE_URL}/analyses?state_fips=${encodeURIComponent(stateFips)}`
    : `${API_BASE_URL}/analyses`;
  const { data, mutate, isLoading, isValidating } = useSWR<AnalysisRun[]>(
    listUrl,
    fetcher,
  );

  const [scopeKind, setScopeKind] = useState<FeedScopeKind | "statewide">(
    "feed_id",
  );
  const [scopeValue, setScopeValue] = useState("");
  const [queueBusy, setQueueBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [pendingDelete, setPendingDelete] = useState<AnalysisRun | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteErr, setDeleteErr] = useState<string | null>(null);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [logCache, setLogCache] = useState<
    Record<string, LogReadResponse | null | undefined>
  >({});
  const [storedScope, setStoredScope] = useState<FeedScopeStored>(null);

  useEffect(() => {
    let cancelled = false;
    fetchGapScope().then((scope) => {
      if (!cancelled) setStoredScope(scope);
    });
    return () => {
      cancelled = true;
    };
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
      const gapConfig = await fetchGapConfig();
      const body: Record<string, unknown> = {
        buffer_meters: gapConfig.buffer_meters,
        demographics_vintage: gapConfig.demographics_vintage,
        weight_population: gapConfig.weight_population,
        weight_mobility_need: gapConfig.weight_mobility_need,
      };
      if (gapConfig.weight_distance != null) {
        body.weight_distance = gapConfig.weight_distance;
      }
      if (stateFips) body.state_fips = stateFips;
      let nextScope: FeedScopeStored = null;
      if (scopeKind === "feed_id") {
        body.feed_ids = [scopeValue.trim()];
        nextScope = { kind: "feed_id", value: scopeValue.trim() };
      } else if (scopeKind === "feed_import_id") {
        body.feed_import_id = scopeValue.trim();
        nextScope = { kind: "feed_import_id", value: scopeValue.trim() };
      }
      await saveGapScope(nextScope);
      setStoredScope(nextScope);
      await apiPost("/analyses/gap", body);
      setScopeValue("");
      await mutate();
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setQueueBusy(false);
    }
  }

  async function confirmDeleteRun() {
    if (!pendingDelete) return;
    const id = pendingDelete.id;
    setDeleteBusy(true);
    setDeleteErr(null);
    try {
      await apiDelete(`/analyses/${id}`);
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
    try {
      const log = await fetchAnalysisLogs(runId, "gap_analysis");
      setLogCache((prev) => ({ ...prev, [runId]: log }));
    } catch {
      setLogCache((prev) => ({ ...prev, [runId]: null }));
    }
  }

  const gapRuns = (data ?? []).filter((r) => r.kind === "gap");

  const content = (
    <>
      {!embedded ? (
        <SettingsSectionTitle>Gap analysis runs</SettingsSectionTitle>
      ) : (
        <SettingsSubsectionTitle className="border-t border-surface-border pt-4">
          Runs
        </SettingsSubsectionTitle>
      )}

      <form
        onSubmit={queueRun}
        className="mt-4 flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-end"
      >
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
            <option value="statewide">statewide (all feeds)</option>
          </select>
        </label>
        <label className="flex min-w-[220px] flex-1 flex-col gap-1 text-xs font-medium text-fg-soft">
          UUID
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
        <button
          type="submit"
          disabled={queueBusy}
          className="rounded-md bg-accent px-4 py-2 text-sm font-medium text-surface-base hover:bg-accent-muted disabled:opacity-50"
        >
          {queueBusy ? "Queueing…" : "Queue gap analysis"}
        </button>
        {err ? <p className="w-full text-sm text-rose-400">{err}</p> : null}
      </form>

      {storedScope ? (
        <p className="mt-2 text-[11px] text-fg-muted">
          Last stored scope:{" "}
          <span className="font-mono text-fg-soft">
            {storedScope.kind}={storedScope.value}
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
              onClick={() => void mutate()}
              disabled={isValidating}
              className="rounded-md border border-surface-border bg-surface-base px-2.5 py-1 text-[11px] font-medium text-fg-secondary hover:border-accent/40 hover:text-fg-default disabled:opacity-50"
            >
              {isValidating ? "Reloading…" : "Reload"}
            </button>
          </div>
        ) : null}
        {isLoading ? (
          <p className="text-sm text-fg-secondary">Loading runs…</p>
        ) : !gapRuns.length ? (
          <p className="text-sm text-fg-secondary">No gap analysis runs yet.</p>
        ) : (
          <div className="overflow-x-auto rounded-lg border border-surface-border">
            <table className="w-full min-w-[800px] text-left text-sm">
              <thead className="sticky top-0 z-10 border-b border-surface-border bg-surface-base text-xs font-semibold uppercase tracking-wide text-fg-secondary dark:bg-surface-raised dark:text-fg-default">
                <tr>
                  <th className="px-3 py-2">Run ID</th>
                  <th className="px-3 py-2">Created</th>
                  <th className="px-3 py-2">Status</th>
                  <th className="px-3 py-2 text-right tabular-nums">Tracts</th>
                  <th className="px-3 py-2 text-right tabular-nums">BG</th>
                  <th className="px-3 py-2">Weights</th>
                  <th className="px-3 py-2">Scope</th>
                  <th className="px-3 py-2 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-surface-border">
                {gapRuns.map((run) => {
                  const expanded = expandedId === run.id;
                  const summary = run.summary as Record<string, unknown> | null;
                  const tractCount =
                    summary && typeof summary.tract_count === "number"
                      ? summary.tract_count
                      : summary && typeof summary.gap_count === "number"
                        ? summary.gap_count
                        : null;
                  const uncoveredGaps =
                    summary && typeof summary.gap_count === "number"
                      ? summary.gap_count
                      : null;
                  const coveredCount =
                    summary && typeof summary.covered_count === "number"
                      ? summary.covered_count
                      : null;
                  const bgRaw =
                    summary &&
                    summary.block_groups &&
                    typeof summary.block_groups === "object"
                      ? (summary.block_groups as Record<string, unknown>)
                      : null;
                  const bgGapCount =
                    bgRaw && typeof bgRaw.gap_count === "number"
                      ? bgRaw.gap_count
                      : null;
                  const params = run.params as Record<string, unknown> | null;
                  const wPop =
                    params && typeof params.weight_population === "number"
                      ? params.weight_population
                      : null;
                  const wNeed =
                    params && typeof params.weight_mobility_need === "number"
                      ? params.weight_mobility_need
                      : null;
                  const wDist =
                    params && typeof params.weight_distance === "number"
                      ? params.weight_distance
                      : null;
                  const topTracts =
                    summary && Array.isArray(summary.top_tracts)
                      ? (summary.top_tracts as Array<Record<string, unknown>>)
                      : [];
                  return (
                    <>
                      <tr key={run.id} className="bg-surface-base/40">
                        <td className="px-3 py-2 font-mono text-[10px] leading-snug break-all text-fg-secondary">
                          {run.id}
                        </td>
                        <td className="whitespace-nowrap px-3 py-2 text-xs tabular-nums text-fg-secondary">
                          {new Date(run.created_at).toLocaleString()}
                        </td>
                        <td className="px-3 py-2 text-xs font-medium">
                          <span className={statusClass(run.status)}>
                            {run.status}
                          </span>
                        </td>
                        <td
                          className="px-3 py-2 text-right text-xs font-semibold tabular-nums text-fg-default"
                          title={
                            uncoveredGaps != null && coveredCount != null
                              ? `${uncoveredGaps} gaps · ${coveredCount} covered`
                              : undefined
                          }
                        >
                          {tractCount ?? "—"}
                        </td>
                        <td className="px-3 py-2 text-right text-xs tabular-nums text-fg-secondary">
                          {bgGapCount ?? "—"}
                        </td>
                        <td className="px-3 py-2 font-mono text-[10px] text-fg-muted">
                          {wPop != null && wNeed != null
                            ? `${(wPop * 100).toFixed(0)}/${(wNeed * 100).toFixed(0)}/${wDist != null ? (wDist * 100).toFixed(0) : "·"}`
                            : "—"}
                        </td>
                        <td className="max-w-xs px-3 py-2 font-mono text-[11px] leading-snug text-fg-secondary">
                          {formatRunScope(run)}
                        </td>
                        <td className="space-x-2 px-3 py-2 text-right">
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
                          <td colSpan={7} className="bg-surface-base/30 p-3">
                            <FeedImportLogSection
                              title={`gap_${run.id}.ndjson`}
                              data={logCache[run.id]}
                            />
                            {topTracts.length ? (
                              <div className="mt-3 rounded border border-surface-border bg-surface-base/50 p-3">
                                <p className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
                                  Top affected tracts
                                </p>
                                <ul className="mt-2 space-y-1 text-xs">
                                  {topTracts.slice(0, 8).map((t) => (
                                    <li
                                      key={String(t.geoid)}
                                      className="flex flex-wrap justify-between gap-2 font-mono"
                                    >
                                      <span>{String(t.geoid)}</span>
                                      <span className="text-fg-muted">
                                        score {String(t.score ?? "—")} · pop{" "}
                                        {String(t.population_uncovered ?? "—")}{" "}
                                        · nearest stop{" "}
                                        {t.nearest_stop_km != null
                                          ? `${Number(t.nearest_stop_km).toFixed(2)} km`
                                          : "—"}
                                      </span>
                                    </li>
                                  ))}
                                </ul>
                              </div>
                            ) : null}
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
          title="Delete this gap analysis run?"
          description={
            <>
              <p className="font-mono text-[10px] text-fg-muted">
                {pendingDelete.id}
              </p>
              <p className="text-xs text-fg-muted">
                {formatRunScope(pendingDelete)} ·{" "}
                {new Date(pendingDelete.created_at).toLocaleString()}
              </p>
              <p className="mt-2 text-xs text-rose-300/90">
                Gap findings, service buffers, and run logs for this analysis
                will be removed. This cannot be undone.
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
