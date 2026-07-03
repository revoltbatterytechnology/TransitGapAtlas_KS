"use client";

import { Fragment, useState } from "react";
import useSWR from "swr";
import {
  API_BASE_URL,
  apiDelete,
  apiPost,
  fetchEnergyLogs,
  fetchFastsimResources,
  type EnergyRun,
  type FastsimResources,
  type LogReadResponse,
} from "@/lib/api";
import { ConfirmDeleteModal } from "@/components/ConfirmDeleteModal";
import { FeedImportLogSection } from "@/components/FeedImportLogSection";
import {
  SettingsPanelSection,
  SettingsSectionTitle,
} from "@/components/SettingsSectionTitle";
import { useStateScope } from "@/lib/useStateScope";

const fetcher = (url: string) => fetch(url).then((r) => r.json());

type EnergyScopeKind = "statewide" | "feed_id" | "feed_import_id" | "route_ids";

const FILE_ROLE_LABELS: Record<string, string> = {
  diesel_bus: "Diesel bus (40 ft)",
  bev_bus: "BEV bus (40 ft)",
  drive_cycle: "Drive cycle",
};

const VISIBLE_FASTSIM_ROLES = new Set(["diesel_bus", "bev_bus", "drive_cycle"]);

function formatEnergyRunScope(run: EnergyRun): string {
  const snap = run.config_snapshot ?? {};
  if (run.feed_import_id) {
    return `feed_import_id: ${run.feed_import_id}`;
  }
  const af = snap.feed_id;
  if (af != null && String(af).length > 0) {
    return `feed_id: ${af}`;
  }
  const routes = snap.route_ids;
  if (Array.isArray(routes) && routes.length > 0) {
    const shown = routes.slice(0, 6).join(", ");
    const extra =
      routes.length > 6 ? ` (+${routes.length - 6} more)` : "";
    return `route_ids: ${shown}${extra}`;
  }
  return "—";
}

function parseRouteIds(text: string): string[] {
  return text
    .split(/[\s,]+/)
    .map((s) => s.trim())
    .filter(Boolean);
}

function statusClass(status: string): string {
  const s = status.toLowerCase();
  if (s === "succeeded") return "text-emerald-800 dark:text-emerald-400";
  if (s === "failed") return "text-rose-700 dark:text-rose-400";
  if (s === "running" || s === "queued") return "text-amber-800 dark:text-amber-300";
  return "text-fg-default";
}

function basename(path: string): string {
  const parts = path.split(/[/\\]/);
  return parts[parts.length - 1] || path;
}

function FastsimResourcesPanel({ data }: { data: FastsimResources | undefined }) {
  if (!data) {
    return (
      <p className="text-xs text-fg-muted">Loading FASTSim file paths…</p>
    );
  }

  const visibleFiles = data.files.filter((f) =>
    VISIBLE_FASTSIM_ROLES.has(f.role),
  );
  const warningNotes = data.notes.filter(
    (n) =>
      !n.includes("FASTSim will simulate both diesel and BEV") &&
      !n.includes("Drive cycle file is missing"),
  );

  return (
    <div className="rounded-lg border border-surface-border bg-surface-base/50 p-4">
      <p className="text-xs font-semibold uppercase tracking-wider text-fg-muted">
        FASTSim inputs
      </p>
      {warningNotes.length > 0 ? (
        <ul className="mt-2 list-inside list-disc space-y-0.5 text-xs text-amber-800 dark:text-amber-300">
          {warningNotes.map((n) => (
            <li key={n}>{n}</li>
          ))}
        </ul>
      ) : null}
      <div
        className={`overflow-x-auto rounded-md border border-surface-border ${
          warningNotes.length > 0 ? "mt-3" : "mt-2"
        }`}
      >
        <table className="w-full min-w-[520px] text-left text-xs">
          <thead className="border-b border-surface-border bg-surface-base/80 text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
            <tr>
              <th className="px-2 py-1.5">Resource</th>
              <th className="px-2 py-1.5">Configured</th>
              <th className="px-2 py-1.5">On disk</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-surface-border/80">
            {visibleFiles.map((f) => (
              <tr key={f.role} className="bg-surface-base/30">
                <td className="px-2 py-1.5 font-medium text-fg-secondary">
                  {FILE_ROLE_LABELS[f.role] ?? f.role}
                </td>
                <td
                  className="max-w-[14rem] truncate px-2 py-1.5 font-mono text-[10px] text-fg-muted"
                  title={f.path}
                >
                  {f.configured}
                </td>
                <td className="px-2 py-1.5">
                  {f.exists ? (
                    <span className="font-medium text-emerald-800 dark:text-emerald-400">
                      ✓ {basename(f.path)}
                    </span>
                  ) : (
                    <span className="font-medium text-rose-700 dark:text-rose-400">
                      ✗ missing
                    </span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export function EnergyRunsLog({ embedded = false }: { embedded?: boolean }) {
  const { fips: stateFips } = useStateScope();
  const listUrl = stateFips
    ? `${API_BASE_URL}/energy/runs?state_fips=${encodeURIComponent(stateFips)}`
    : `${API_BASE_URL}/energy/runs`;
  const { data, mutate, isLoading, isValidating } = useSWR<EnergyRun[]>(
    listUrl,
    fetcher,
  );
  const { data: fastsimResources, mutate: mutateFastsim } = useSWR(
    `${API_BASE_URL}/energy/fastsim-resources`,
    () => fetchFastsimResources(),
  );

  const [scopeKind, setScopeKind] = useState<EnergyScopeKind>("statewide");
  const [scopeValue, setScopeValue] = useState("");
  const [queueBusy, setQueueBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const [pendingDelete, setPendingDelete] = useState<EnergyRun | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteErr, setDeleteErr] = useState<string | null>(null);

  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [logCache, setLogCache] = useState<
    Record<string, LogReadResponse | null | undefined>
  >({});

  async function toggleExpand(runId: string) {
    if (expandedId === runId) {
      setExpandedId(null);
      return;
    }
    setExpandedId(runId);
    if (logCache[runId] === undefined) {
      try {
        const log = await fetchEnergyLogs(runId);
        setLogCache((prev) => ({ ...prev, [runId]: log }));
      } catch {
        setLogCache((prev) => ({ ...prev, [runId]: null }));
      }
    }
  }

  async function queueRun(e: React.FormEvent) {
    e.preventDefault();
    setErr(null);
    setQueueBusy(true);
    try {
      if (scopeKind === "statewide") {
        if (!stateFips) {
          setErr("No state selected. Choose a state first.");
          return;
        }
        await apiPost(
          `/energy/runs/statewide?state_fips=${encodeURIComponent(stateFips)}`,
          {},
        );
      } else {
        const raw = scopeValue.trim();
        if (!raw) {
          setErr("Enter a value.");
          return;
        }
        let body: Record<string, unknown>;
        if (scopeKind === "route_ids") {
          const ids = parseRouteIds(raw);
          if (!ids.length) {
            setErr("Enter one or more route IDs (comma or space separated).");
            return;
          }
          body = { route_ids: ids };
        } else if (scopeKind === "feed_id") {
          body = { feed_id: raw };
        } else {
          body = { feed_import_id: raw };
        }
        await apiPost("/energy/runs", body);
        setScopeValue("");
      }
      await mutate();
      await mutateFastsim();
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
      await apiDelete(`/energy/runs/${id}`);
      await mutate(
        (prev) => prev?.filter((r) => r.id !== id) ?? [],
        { revalidate: false },
      );
      setLogCache((prev) => {
        const next = { ...prev };
        delete next[id];
        return next;
      });
      if (expandedId === id) setExpandedId(null);
      setPendingDelete(null);
    } catch (e) {
      setDeleteErr((e as Error).message);
    } finally {
      setDeleteBusy(false);
    }
  }

  return (
    <div className={embedded ? "p-5" : "rounded-lg border border-surface-border bg-surface-raised p-5"}>
      {!embedded ? (
        <SettingsSectionTitle>Energy runs</SettingsSectionTitle>
      ) : null}

      <SettingsPanelSection
        title="FASTSim resources">
        <FastsimResourcesPanel data={fastsimResources} />
      </SettingsPanelSection>

      <SettingsPanelSection
        title="Queue run">
      <form
        onSubmit={queueRun}
        className="flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-end"
      >
        <label className="flex min-w-[200px] flex-col gap-1 text-xs font-medium text-fg-soft">
          Scope
          <select
            value={scopeKind}
            onChange={(e) => {
              setScopeKind(e.target.value as EnergyScopeKind);
              setScopeValue("");
              setErr(null);
            }}
            className="rounded-md border border-surface-border bg-surface-input px-3 py-2 text-sm text-fg-default"
          >
            <option value="statewide">Statewide (all agencies)</option>
            <option value="feed_id">feed_id</option>
            <option value="feed_import_id">feed_import_id</option>
            <option value="route_ids">route_ids</option>
          </select>
        </label>
        {scopeKind === "statewide" ? (
          <p className="flex-1 self-end pb-2 text-xs text-fg-muted">
            Queues one run per agency using the latest succeeded feed import for{" "}
            <span className="font-semibold text-fg-secondary">
              {stateFips ?? "the current state"}
            </span>
            .
          </p>
        ) : (
          <label className="flex min-w-[220px] flex-1 flex-col gap-1 text-xs font-medium text-fg-soft">
            {scopeKind === "route_ids"
              ? "Route IDs (comma or space separated)"
              : "UUID"}
            <input
              value={scopeValue}
              onChange={(e) => setScopeValue(e.target.value)}
              placeholder={
                scopeKind === "route_ids"
                  ? "e.g. 100, 200, BlueLine"
                  : "00000000-0000-0000-0000-000000000000"
              }
              className="rounded-md border border-surface-border bg-surface-input px-3 py-2 font-mono text-sm text-fg-default"
            />
          </label>
        )}
        <button
          type="submit"
          disabled={queueBusy}
          className="rounded-md bg-accent px-4 py-2 text-sm font-medium text-surface-base hover:bg-accent-muted disabled:opacity-50"
        >
          {queueBusy ? "Queueing…" : "Queue energy run"}
        </button>
        {err ? (
          <p className="w-full text-sm text-rose-400">{err}</p>
        ) : null}
      </form>
      </SettingsPanelSection>

      <SettingsPanelSection title="Simulation runs">
        {!isLoading ? (
          <div className="mb-3 flex flex-wrap items-center gap-2 border-b border-surface-border pb-3">
            <span className="text-sm font-semibold uppercase tracking-wider text-fg-soft">
              Recent runs
            </span>
            <button
              type="button"
              onClick={() => {
                void mutate();
                void mutateFastsim();
              }}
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
          <p className="text-sm text-fg-secondary">No energy runs yet.</p>
        ) : (
          <div className="overflow-x-auto rounded-lg border border-surface-border">
            <table className="w-full min-w-[900px] text-left text-sm">
              <thead className="sticky top-0 z-10 border-b border-surface-border bg-surface-base text-xs font-semibold uppercase tracking-wide text-fg-secondary dark:bg-surface-raised dark:text-fg-default">
                <tr>
                  <th className="px-3 py-2">Created</th>
                  <th className="px-3 py-2">Status</th>
                  <th className="px-3 py-2 text-right tabular-nums">Routes</th>
                  <th className="px-3 py-2">Scope</th>
                  <th className="min-w-[10rem] px-3 py-2">Error</th>
                  <th className="px-3 py-2 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-surface-border">
                {data.map((run) => {
                  const expanded = expandedId === run.id;
                  return (
                    <Fragment key={run.id}>
                      <tr className="bg-surface-base/40">
                        <td className="whitespace-nowrap px-3 py-2 text-xs tabular-nums text-fg-secondary">
                          {new Date(run.created_at).toLocaleString()}
                        </td>
                        <td className="px-3 py-2 text-xs font-medium">
                          <span className={statusClass(run.status)}>
                            {run.status}
                          </span>
                        </td>
                        <td className="px-3 py-2 text-right text-xs font-semibold tabular-nums text-fg-default">
                          {run.routes_count != null ? run.routes_count : "—"}
                        </td>
                        <td className="max-w-xs px-3 py-2 font-mono text-[11px] leading-snug text-fg-secondary">
                          {formatEnergyRunScope(run)}
                        </td>
                        <td className="max-w-[14rem] px-3 py-2 align-top">
                          <p
                            className="line-clamp-3 break-words font-mono text-[10px] leading-tight text-rose-700 dark:text-rose-300/90"
                            title={run.error_log ?? undefined}
                          >
                            {run.error_log ?? "—"}
                          </p>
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
                          <td colSpan={6} className="bg-surface-base/30 p-3">
                            <p className="mb-2 font-mono text-[10px] text-fg-dim">
                              {run.id}
                            </p>
                            <FeedImportLogSection
                              title={`energy_${run.id}.ndjson`}
                              data={logCache[run.id]}
                            />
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

      {pendingDelete ? (
        <ConfirmDeleteModal
          title="Delete this energy run?"
          description={
            <>
              <p className="font-mono text-[10px] text-fg-muted">
                {pendingDelete.id}
              </p>
              <p className="text-xs text-fg-muted">
                {formatEnergyRunScope(pendingDelete)}
              </p>
              <p className="mt-2 text-xs text-rose-300/90">
                Route energy results and the run log file will be removed. This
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
    </div>
  );
}
