"use client";

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import useSWR, { mutate as globalMutate } from "swr";
import {
  API_BASE_URL,
  type AgencyCatalogEntry,
  type AgencyFeed,
  type AgencyImportSummary,
  type FeedRow,
  type FeedImportListItem,
  type ImportChainStatus,
  type LogReadResponse,
  apiDelete,
  apiPost,
  fetchImportAgencies,
  fetchImportLogs,
  reloadFeedImport,
  scopedPath,
  swrFetcher,
} from "@/lib/api";
import {
  feedInfoPublisherLabel,
  feedInfoVersionLabel,
  formatFeedValidity,
  formatGtfsDate,
  formatImportAgenciesLabel,
  importSourceUriLabel,
  metadataEnergyRunId,
  readFeedInfo,
} from "@/lib/feedInfo";
import { ConfirmDeleteModal } from "@/components/ConfirmDeleteModal";
import { FeedImportLogSection } from "@/components/FeedImportLogSection";
import {
  SettingsPanelSection,
  SettingsSectionTitle,
} from "@/components/SettingsSectionTitle";
import { useStateScope } from "@/lib/useStateScope";

const fetcher = swrFetcher;

function MetaDl({
  rows,
}: {
  rows: { label: string; value: ReactNode }[];
}) {
  return (
    <dl className="grid grid-cols-[minmax(7rem,auto)_1fr] gap-x-3 gap-y-1.5 text-xs">
      {rows.map(({ label, value }) => (
        <div key={label} className="contents">
          <dt className="text-fg-muted">{label}</dt>
          <dd className="min-w-0 break-words text-fg-secondary">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function FeedInfoPanel({ row }: { row: FeedImportListItem }) {
  const fi = readFeedInfo(row);
  if (!fi) {
    return (
      <p className="text-xs text-fg-muted">
        No <code className="text-fg-dim">feed_info.txt</code> on this import. Add
        the file to the GTFS ZIP and run a GTFS reload.
      </p>
    );
  }
  const publisherUrl = fi.feed_publisher_url?.trim();
  return (
    <MetaDl
      rows={[
        {
          label: "Publisher",
          value: fi.feed_publisher_name?.trim() || "—",
        },
        {
          label: "Publisher URL",
          value: publisherUrl ? (
            <a
              href={publisherUrl}
              target="_blank"
              rel="noreferrer"
              className="text-accent-muted hover:text-accent hover:underline"
            >
              {publisherUrl}
            </a>
          ) : (
            "—"
          ),
        },
        { label: "Language", value: fi.feed_lang?.trim() || "—" },
        { label: "Version", value: fi.feed_version?.trim() || "—" },
        {
          label: "Valid from",
          value:
            row.feed_start_date ??
            formatGtfsDate(fi.feed_start_date ?? null),
        },
        {
          label: "Valid to",
          value:
            row.feed_end_date ?? formatGtfsDate(fi.feed_end_date ?? null),
        },
      ]}
    />
  );
}

function ImportAgenciesPanel({
  importId,
  agencies: initialAgencies,
}: {
  importId: string;
  agencies?: AgencyImportSummary[];
}) {
  const { data, error, isLoading } = useSWR<AgencyImportSummary[]>(
    initialAgencies ? null : ["import-agencies", importId],
    () => fetchImportAgencies(importId),
  );
  const agencies = initialAgencies ?? data;

  if (!initialAgencies && isLoading) {
    return <p className="text-xs text-fg-muted">Loading agencies…</p>;
  }
  if (!initialAgencies && error) {
    return (
      <p className="text-xs text-rose-400">
        Failed to load agencies: {(error as Error).message}
      </p>
    );
  }
  if (!agencies?.length) {
    return (
      <p className="text-xs text-fg-muted">
        No agencies linked to this import yet (check{" "}
        <code className="text-fg-dim">agency.txt</code> and GTFS reload).
      </p>
    );
  }

  return (
    <div className="overflow-x-auto rounded-lg border border-surface-border">
      <table className="w-full min-w-[520px] text-left text-xs">
        <thead className="border-b border-surface-border bg-surface-base/80 text-[10px] font-medium uppercase tracking-wide text-fg-muted">
          <tr>
            <th className="px-2 py-1.5">Agency</th>
            <th className="px-2 py-1.5">GTFS id</th>
            <th className="px-2 py-1.5">Source</th>
            <th className="px-2 py-1.5 text-right">Routes</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-surface-border">
          {agencies.map((a) => (
            <tr key={a.id}>
              <td className="px-2 py-1.5">
                <span className="font-medium text-fg-soft">{a.name}</span>
                <p className="mt-0.5 break-all font-mono text-[10px] text-fg-dim">
                  {a.id}
                </p>
              </td>
              <td className="px-2 py-1.5 font-mono text-[10px] text-fg-muted">
                {a.gtfs_agency_id ?? "—"}
              </td>
              <td className="px-2 py-1.5 text-fg-muted">
                {a.data_source ?? "—"}
              </td>
              <td className="px-2 py-1.5 text-right tabular-nums font-semibold text-fg-secondary">
                {a.route_count}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function importSourceUriValue(row: FeedImportListItem): ReactNode {
  const label = importSourceUriLabel(row);
  if (label === "—") return "— (ZIP upload)";
  return (
    <a
      href={label}
      target="_blank"
      rel="noreferrer"
      className="break-all text-accent-muted hover:text-accent hover:underline"
    >
      {label}
    </a>
  );
}

function FeedImportReloadModal({
  row,
  scope,
  busy,
  error,
  onClose,
  onConfirm,
}: {
  row: FeedImportListItem;
  scope: "pipeline" | "gtfs";
  busy: boolean;
  error: string | null;
  onClose: () => void;
  onConfirm: () => void;
}) {
  const isPipeline = scope === "pipeline";
  const titleId = "feed-import-reload-title";

  return (
    <div
      className="fixed inset-0 z-50 flex items-end justify-center bg-black/75 p-4 sm:items-center"
      role="dialog"
      aria-modal
      aria-labelledby={titleId}
      onClick={onClose}
    >
      <div
        className="w-full max-w-md rounded-xl border border-surface-border bg-surface-raised p-5 shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <h3 id={titleId} className="text-sm font-semibold text-fg">
          {isPipeline ? "Re-run pipeline?" : "Re-load GTFS?"}
        </h3>
        <div className="mt-2 space-y-2 text-sm text-fg-soft">
          <p className="font-medium text-fg">{row.feed_name}</p>
          <p className="font-mono text-[10px] text-fg-muted">{row.id}</p>
          {isPipeline ? (
            <p className="text-xs leading-relaxed text-fg-muted">
              Runs post-ingest stages 2–4 (normalization, semantic enrichment,
              PostGIS writes) over the GTFS rows already in the database. Import
              status must be <strong className="text-fg-secondary">succeeded</strong>{" "}
              or <strong className="text-fg-secondary">pipeline_failed</strong>.
            </p>
          ) : (
            <p className="text-xs leading-relaxed text-fg-muted">
              Re-parses the stored GTFS ZIP: updates routes, stops, shapes,{" "}
              <code className="text-fg-dim">feed_info.txt</code>, and agency links.
              Pipeline stages are not run automatically — use Pipeline reload
              afterward if needed.
            </p>
          )}
        </div>
        {error ? <p className="mt-3 text-xs text-rose-400">{error}</p> : null}
        <div className="mt-5 flex justify-end gap-2">
          <button
            type="button"
            className="rounded-md border border-surface-border px-3 py-1.5 text-xs text-fg-soft hover:border-accent/40"
            onClick={onClose}
            disabled={busy}
          >
            Cancel
          </button>
          <button
            type="button"
            className="rounded-md bg-accent px-3 py-1.5 text-xs font-medium text-white hover:bg-accent-muted disabled:opacity-50"
            onClick={onConfirm}
            disabled={busy}
          >
            {busy
              ? "Queueing…"
              : isPipeline
                ? "Queue pipeline reload"
                : "Queue GTFS reload"}
          </button>
        </div>
      </div>
    </div>
  );
}

function FeedImportInspectDialog({
  row,
  onClose,
}: {
  row: FeedImportListItem;
  onClose: () => void;
}) {
  const [pipeline, setPipeline] = useState<
    LogReadResponse | null | undefined
  >(undefined);
  const [detail, setDetail] = useState<LogReadResponse | null | undefined>(
    undefined,
  );
  const [fetchErr, setFetchErr] = useState<string | null>(null);
  const [logsLoadBusy, setLogsLoadBusy] = useState(false);
  const logsLoaded = pipeline !== undefined || detail !== undefined;

  async function loadLogs() {
    setLogsLoadBusy(true);
    setFetchErr(null);
    setPipeline(undefined);
    setDetail(undefined);
    try {
      const [p, d] = await Promise.all([
        fetchImportLogs(row.id, "pipeline"),
        fetchImportLogs(row.id, "pipeline_detail"),
      ]);
      setPipeline(p ?? null);
      setDetail(d ?? null);
    } catch (e) {
      setFetchErr((e as Error).message);
      setPipeline(null);
      setDetail(null);
    } finally {
      setLogsLoadBusy(false);
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-end justify-center bg-black/75 p-4 sm:items-center"
      role="dialog"
      aria-modal
      onClick={onClose}
    >
      <div
        className="max-h-[85vh] w-full max-w-3xl overflow-y-auto rounded-xl border border-surface-border bg-surface-raised p-5 shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h3 className="text-sm font-semibold text-fg">
              Import details
            </h3>
            <p className="mt-1 font-mono text-[10px] text-fg-muted">{row.id}</p>
            <p className="mt-1 text-xs text-fg-subtle">
              {row.feed_name} · {row.status}
            </p>
          </div>
          <button
            type="button"
            className="rounded-md border border-surface-border px-3 py-1.5 text-xs text-fg-soft hover:border-accent/40"
            onClick={onClose}
          >
            Close
          </button>
        </div>
        <div className="mt-4 rounded-lg border border-surface-border bg-surface-base/40 p-3">
          <p className="text-xs font-medium uppercase tracking-wider text-fg-muted">
            Import summary
          </p>
          <div className="mt-2">
            <MetaDl
              rows={[
                {
                  label: "Source URI",
                  value: importSourceUriValue(row),
                },
                {
                  label: "Publisher",
                  value: feedInfoPublisherLabel(row),
                },
                {
                  label: "Version",
                  value: feedInfoVersionLabel(row),
                },
                {
                  label: "Valid",
                  value: formatFeedValidity(row),
                },
                {
                  label: "Agencies (routes)",
                  value: formatImportAgenciesLabel(row.agencies),
                },
              ]}
            />
          </div>
        </div>
        <div className="mt-4 space-y-4">
          <div>
            <p className="text-xs font-medium uppercase tracking-wider text-fg-muted">
              GTFS counts
            </p>
            <p className="mt-1 text-sm text-fg-soft">
              routes{" "}
              <span className="font-semibold text-fg">{row.routes_count ?? 0}</span>
              {" · stops "}
              <span className="font-semibold text-fg">{row.stops_count ?? 0}</span>
              {" · shapes "}
              <span className="font-semibold text-fg">{row.shapes_count ?? 0}</span>
            </p>
          </div>
          <div>
            <p className="text-xs font-medium uppercase tracking-wider text-fg-muted">
              Feed info (feed_info.txt)
            </p>
            <div className="mt-2 rounded-lg border border-surface-border bg-surface-base/40 p-3">
              <FeedInfoPanel row={row} />
            </div>
          </div>
          <div>
            <p className="text-xs font-medium uppercase tracking-wider text-fg-muted">
              Import metadata
            </p>
            <div className="mt-2 rounded-lg border border-surface-border bg-surface-base/40 p-3">
              <MetaDl
                rows={[
                  {
                    label: "Imported at",
                    value: row.imported_at
                      ? new Date(row.imported_at).toLocaleString()
                      : "—",
                  },
                  {
                    label: "Created",
                    value: new Date(row.created_at).toLocaleString(),
                  },
                  {
                    label: "Storage",
                    value: row.storage_uri?.trim() || "—",
                  },
                  {
                    label: "Checksum",
                    value: row.checksum ? (
                      <span className="break-all font-mono text-[10px]">
                        {row.checksum}
                      </span>
                    ) : (
                      "—"
                    ),
                  },
                  {
                    label: "Energy run",
                    value: metadataEnergyRunId(row) ?? "—",
                  },
                ]}
              />
            </div>
          </div>
          <div>
            <p className="text-xs font-medium uppercase tracking-wider text-fg-muted">
              Agencies (this import)
            </p>
            <div className="mt-2">
              <ImportAgenciesPanel importId={row.id} agencies={row.agencies} />
            </div>
          </div>
        </div>
        {row.error_log ? (
          <div className="mt-4">
            <p className="text-xs font-medium uppercase tracking-wider text-rose-400/90">
              Import error
            </p>
            <pre className="mt-2 max-h-40 overflow-auto whitespace-pre-wrap break-words rounded border border-rose-500/30 bg-rose-950/20 p-3 font-mono text-xs text-rose-100/90">
              {row.error_log}
            </pre>
          </div>
        ) : null}
        {fetchErr ? (
          <p className="mt-3 text-xs text-rose-400">{fetchErr}</p>
        ) : null}
        <div className="mt-5 space-y-5 border-t border-surface-border pt-5">
          <button
            type="button"
            onClick={() => void loadLogs()}
            disabled={logsLoadBusy}
            className="rounded-md border border-surface-border px-3 py-1.5 text-xs font-medium text-fg-soft hover:border-accent/40 disabled:opacity-50"
          >
            {logsLoadBusy ? "Loading…" : logsLoaded ? "Reload logs" : "Load logs"}
          </button>
          {logsLoaded ? (
            <>
              <FeedImportLogSection title="Pipeline log" data={pipeline} />
              <FeedImportLogSection title="Pipeline detail" data={detail} />
            </>
          ) : (
            <p className="text-xs text-fg-dim">
              Click Load logs to fetch pipeline logs for this import.
            </p>
          )}
        </div>
      </div>
    </div>
  );
}

export function AgencyCatalogSettingsCard({ embedded = false }: { embedded?: boolean }) {
  const { fips: stateFips } = useStateScope();
  const catalogUrl = `${API_BASE_URL}${scopedPath("/agencies?limit=500", stateFips)}`;
  const feedsUrl = `${API_BASE_URL}${scopedPath("/feeds", stateFips)}`;
  const { data: catalog, mutate: mutateCatalog } = useSWR<
    AgencyCatalogEntry[]
  >(catalogUrl, fetcher);
  const { data: feeds } = useSWR<FeedRow[]>(feedsUrl, fetcher);
  const feedNameById = useMemo(() => {
    const map = new Map<string, string>();
    for (const f of feeds ?? []) map.set(f.id, f.name);
    return map;
  }, [feeds]);
  const [catalogFile, setCatalogFile] = useState<File | null>(null);
  const [catalogBusy, setCatalogBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [formErr, setFormErr] = useState<string | null>(null);

  const [editingId, setEditingId] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [savingRename, setSavingRename] = useState(false);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const renameInputRef = useRef<HTMLInputElement>(null);

  function startRename(row: AgencyCatalogEntry) {
    setEditingId(row.id);
    setEditName(row.name);
    setTimeout(() => renameInputRef.current?.select(), 0);
  }

  function cancelRename() {
    setEditingId(null);
    setEditName("");
  }

  async function saveRename(row: AgencyCatalogEntry) {
    const trimmed = editName.trim();
    if (!trimmed || trimmed === row.name) { cancelRename(); return; }
    setSavingRename(true);
    try {
      const res = await fetch(`${API_BASE_URL}/agencies/${row.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: trimmed, feed_id: row.feed_id ?? null }),
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        alert((body as { detail?: string }).detail ?? "Failed to rename agency.");
        return;
      }
      await mutateCatalog();
      cancelRename();
    } finally {
      setSavingRename(false);
    }
  }

  async function deleteAgency(row: AgencyCatalogEntry) {
    if (!confirm(`Delete "${row.name}"? This cannot be undone.`)) return;
    setDeletingId(row.id);
    try {
      const res = await fetch(`${API_BASE_URL}/agencies/${row.id}`, { method: "DELETE" });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        alert((body as { detail?: string }).detail ?? "Failed to delete agency.");
        return;
      }
      await mutateCatalog();
    } finally {
      setDeletingId(null);
    }
  }

  async function submitCatalog(e: React.FormEvent) {
    e.preventDefault();
    setFormErr(null);
    setMsg(null);
    if (!catalogFile) {
      setFormErr("Choose a CSV file.");
      return;
    }
    setCatalogBusy(true);
    try {
      const fd = new FormData();
      fd.append("file", catalogFile);
      const res = await fetch(`${API_BASE_URL}/agencies/import`, {
        method: "POST",
        body: fd,
      });
      if (!res.ok) {
        const t = await res.text().catch(() => "");
        throw new Error(`${res.status}: ${t}`);
      }
      const report = (await res.json()) as {
        rows_read: number;
        rows_created: number;
        rows_updated: number;
        errors?: string[];
      };
      const errs = report.errors ?? [];
      let summary = `Catalog import: ${report.rows_created} created, ${report.rows_updated} updated (${report.rows_read} rows read).`;
      if (errs.length) {
        summary += ` Issues: ${errs.slice(0, 8).join("; ")}${errs.length > 8 ? " …" : ""}`;
      }
      setMsg(summary);
      if (
        report.rows_read > 0 &&
        report.rows_created === 0 &&
        report.rows_updated === 0
      ) {
        setFormErr(
          errs.length
            ? "No catalog rows were saved. Fix CSV columns or see issues above."
            : "No catalog rows were saved (check CSV format).",
        );
      } else {
        setFormErr(null);
      }
      setCatalogFile(null);
      await mutateCatalog();
    } catch (err) {
      setFormErr((err as Error).message);
    } finally {
      setCatalogBusy(false);
    }
  }

  return (
    <div className={embedded ? "w-full p-5" : "w-full rounded-lg border border-surface-border bg-surface-raised p-5"}>
      {!embedded ? (
        <SettingsSectionTitle className="text-fg-muted">
          Agency catalog
        </SettingsSectionTitle>
      ) : null}

      <SettingsPanelSection
        title="Import catalog">
      <form
        onSubmit={submitCatalog}
        className="flex flex-wrap items-end gap-3"
      >
        <label className="block text-xs text-fg-muted">
          CSV file
          <input
            type="file"
            accept=".csv,text/csv"
            onChange={(e) => setCatalogFile(e.target.files?.[0] ?? null)}
            className="mt-1 block w-full text-sm text-fg-subtle file:mr-2 file:rounded-md file:border-0 file:bg-surface-border file:px-3 file:py-1.5 file:text-fg-secondary"
          />
        </label>
        <button
          type="submit"
          disabled={catalogBusy || !catalogFile}
          className="rounded-md border border-surface-border bg-surface-base/60 px-4 py-2 text-sm font-medium text-fg-secondary hover:border-accent/40 disabled:opacity-50"
        >
          {catalogBusy ? "Importing…" : "Import catalog CSV"}
        </button>
      </form>
      {(msg || formErr) && (
        <div className="mt-4 flex flex-wrap gap-3 text-sm">
          {msg ? <span className="text-teal-600/90">{msg}</span> : null}
          {formErr ? (
            <span className="text-rose-400/90">{formErr}</span>
          ) : null}
        </div>
      )}
      </SettingsPanelSection>

      <SettingsPanelSection
        title="Agencies">
      {catalog?.length ? (
        <div className="max-h-72 overflow-auto rounded-lg border border-surface-border text-xs">
          <table className="w-full min-w-[720px] text-left">
            <thead className="sticky top-0 z-10 border-b border-surface-border bg-white text-[10px] font-medium uppercase tracking-wide text-fg-secondary shadow-[0_1px_0_0_var(--surface-border)] dark:bg-surface-raised dark:text-fg-muted">
                <tr>
                <th className="px-2 py-1.5">ID</th>
                <th className="px-2 py-1.5">Name</th>
                <th className="px-2 py-1.5">Catalog URL</th>
                <th className="px-2 py-1.5">Routes</th>
                <th className="px-2 py-1.5">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-surface-border text-fg-subtle">
              {catalog.slice(0, 80).map((row) => {
                const catalogHref = row.catalog_url?.trim();
                const isEditing = editingId === row.id;
                const isDeleting = deletingId === row.id;
                const canDelete = (row.route_count ?? 0) === 0;
                return (
                  <tr key={row.id}>
                    <td className="px-2 py-1.5 font-mono text-[10px] text-fg-muted">
                      {row.id}
                    </td>
                    <td className="px-2 py-1.5">
                      {isEditing ? (
                        <div className="flex items-center gap-1.5">
                          <input
                            ref={renameInputRef}
                            value={editName}
                            onChange={(e) => setEditName(e.target.value)}
                            onKeyDown={(e) => {
                              if (e.key === "Enter") saveRename(row);
                              if (e.key === "Escape") cancelRename();
                            }}
                            disabled={savingRename}
                            className="w-40 rounded border border-surface-border bg-surface-input px-1.5 py-0.5 text-xs text-fg-default focus:border-accent focus:outline-none"
                          />
                          <button
                            type="button"
                            onClick={() => saveRename(row)}
                            disabled={savingRename || !editName.trim()}
                            className="rounded bg-accent px-2 py-0.5 text-[10px] font-semibold text-white disabled:opacity-50"
                          >
                            Save
                          </button>
                          <button
                            type="button"
                            onClick={cancelRename}
                            disabled={savingRename}
                            className="rounded border border-surface-border px-2 py-0.5 text-[10px] text-fg-secondary hover:text-fg disabled:opacity-50"
                          >
                            Cancel
                          </button>
                        </div>
                      ) : (
                        <span className="font-medium text-fg-soft">{row.name}</span>
                      )}
                    </td>
                    <td className="max-w-none break-all px-2 py-1.5 font-mono text-[10px] text-fg-subtle">
                      {catalogHref ? (
                        <a
                          href={catalogHref}
                          target="_blank"
                          rel="noreferrer"
                          className="text-accent-muted hover:text-accent hover:underline"
                        >
                          {catalogHref}
                        </a>
                      ) : (
                        "—"
                      )}
                    </td>
                    <td className="px-2 py-1.5 text-center tabular-nums font-semibold text-fg-secondary">
                      {row.route_count ?? 0}
                    </td>
                    <td className="px-2 py-1.5">
                      {!isEditing ? (
                        <div className="flex items-center gap-1">
                          <button
                            type="button"
                            title="Rename"
                            onClick={() => startRename(row)}
                            className="rounded border border-surface-border p-1 text-fg-muted hover:border-accent/50 hover:text-accent"
                          >
                            <svg xmlns="http://www.w3.org/2000/svg" className="h-3 w-3" viewBox="0 0 20 20" fill="currentColor"><path d="M13.586 3.586a2 2 0 112.828 2.828l-.793.793-2.828-2.828.793-.793zM11.379 5.793L3 14.172V17h2.828l8.38-8.379-2.83-2.828z" /></svg>
                          </button>
                          {canDelete ? (
                            <button
                              type="button"
                              title="Delete"
                              onClick={() => deleteAgency(row)}
                              disabled={isDeleting}
                              className="rounded border border-surface-border p-1 text-fg-muted hover:border-rose-400 hover:text-rose-600 disabled:opacity-40 dark:hover:border-rose-600 dark:hover:text-rose-400"
                            >
                              <svg xmlns="http://www.w3.org/2000/svg" className="h-3 w-3" viewBox="0 0 20 20" fill="currentColor"><path fillRule="evenodd" d="M9 2a1 1 0 00-.894.553L7.382 4H4a1 1 0 000 2v10a2 2 0 002 2h8a2 2 0 002-2V6a1 1 0 100-2h-3.382l-.724-1.447A1 1 0 0011 2H9zM7 8a1 1 0 012 0v6a1 1 0 11-2 0V8zm5-1a1 1 0 00-1 1v6a1 1 0 102 0V8a1 1 0 00-1-1z" clipRule="evenodd" /></svg>
                            </button>
                          ) : null}
                        </div>
                      ) : null}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="text-xs text-fg-dim">No agencies yet. Import GTFS or upload a catalog CSV.</p>
      )}
      </SettingsPanelSection>
    </div>
  );
}

export function FeedsRegistrationSettingsCard({ embedded = false }: { embedded?: boolean }) {
  const { fips: stateFips } = useStateScope();
  const feedsUrl = `${API_BASE_URL}${scopedPath("/feeds", stateFips)}`;
  const importsUrl = `${API_BASE_URL}${scopedPath("/feeds/imports?limit=150", stateFips)}`;
  const { data: agencies, mutate } = useSWR<FeedRow[]>(feedsUrl, fetcher);
  const mutateAgencies = mutate;
  const { data: allImports, mutate: mutateAllImports } = useSWR<
    FeedImportListItem[]
  >(importsUrl, fetcher);

  const [name, setName] = useState("");
  const [shortName, setShortName] = useState("");
  const [gtfsUrl, setGtfsUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [formErr, setFormErr] = useState<string | null>(null);
  const [feedPendingDelete, setFeedPendingDelete] = useState<FeedRow | null>(
    null,
  );
  const [deleteFeedBusy, setDeleteFeedBusy] = useState(false);
  const [deleteFeedErr, setDeleteFeedErr] = useState<string | null>(null);

  const resetForm = useCallback(() => {
    setName("");
    setShortName("");
    setGtfsUrl("");
  }, []);

  async function addFeed(e: React.FormEvent) {
    e.preventDefault();
    setFormErr(null);
    setMsg(null);
    const n = name.trim();
    if (!n) {
      setFormErr("Name is required.");
      return;
    }
    setBusy(true);
    try {
      await apiPost<AgencyFeed>("/feeds", {
        name: n,
        short_name: shortName.trim() || null,
        gtfs_url: gtfsUrl.trim() || null,
        state_fips: stateFips,
      });
      resetForm();
      setFormErr(null);
      setMsg("Feed created.");
      await mutate();
      await mutateAgencies();
    } catch (err) {
      setFormErr((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function confirmDeleteFeed() {
    if (!feedPendingDelete) return;
    setDeleteFeedBusy(true);
    setDeleteFeedErr(null);
    try {
      await apiDelete(`/feeds/${feedPendingDelete.id}`);
      setFeedPendingDelete(null);
      setMsg(`Deleted feed “${feedPendingDelete.name}” and all imports.`);
      await Promise.all([mutate(), mutateAgencies(), mutateAllImports()]);
    } catch (err) {
      setDeleteFeedErr((err as Error).message);
    } finally {
      setDeleteFeedBusy(false);
    }
  }

  const feedImportCount =
    feedPendingDelete && allImports
      ? allImports.filter((im) => im.feed_id === feedPendingDelete.id)
          .length
      : 0;

  return (
    <div className={embedded ? "w-full p-5" : "w-full rounded-lg border border-surface-border bg-surface-raised p-5"}>
      {!embedded ? (
        <SettingsSectionTitle className="text-fg-muted">Feeds</SettingsSectionTitle>
      ) : null}

      <SettingsPanelSection
        title="Register GTFS feed">
      <form onSubmit={addFeed} className="space-y-3">
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="block text-xs text-fg-muted">
            Name *
            <input
              required
              value={name}
              onChange={(e) => setName(e.target.value)}
              className="mt-1 w-full rounded-md border border-surface-border bg-surface-input px-3 py-2 text-sm text-fg-secondary"
            />
          </label>
          <label className="block text-xs text-fg-muted">
            Short name
            <input
              value={shortName}
              onChange={(e) => setShortName(e.target.value)}
              className="mt-1 w-full rounded-md border border-surface-border bg-surface-input px-3 py-2 text-sm text-fg-secondary"
            />
          </label>
          <label className="block text-xs text-fg-muted sm:col-span-2">
            Default GTFS URL
            <input
              value={gtfsUrl}
              onChange={(e) => setGtfsUrl(e.target.value)}
              type="url"
              className="mt-1 w-full rounded-md border border-surface-border bg-surface-input px-3 py-2 text-sm text-fg-secondary"
            />
          </label>
        </div>
        <button
          type="submit"
          disabled={busy}
          className="rounded-md bg-accent/90 px-4 py-2 text-sm font-medium text-white hover:bg-accent disabled:opacity-50"
        >
          {busy ? "Saving…" : "Create feed"}
        </button>
      </form>
      {(msg || formErr) && (
        <div className="mt-4 flex flex-wrap gap-3 text-sm">
          {msg ? <span className="text-teal-600/90">{msg}</span> : null}
          {formErr ? (
            <span className="text-rose-400/90">{formErr}</span>
          ) : null}
        </div>
      )}
      </SettingsPanelSection>

      <SettingsPanelSection
        title="Registered feeds & routes">
        {!agencies?.length ? (
          <p className="text-sm text-fg-muted">No feeds registered.</p>
        ) : (
          <div className="overflow-x-auto rounded-lg border border-surface-border">
            <table className="w-full min-w-[720px] text-left text-sm">
              <thead className="sticky top-0 z-10 border-b border-surface-border bg-white text-xs font-medium uppercase tracking-wide text-fg-secondary dark:bg-surface-raised dark:text-fg-muted">
                <tr>
                  <th className="px-3 py-2">Feed ID</th>
                  <th className="px-3 py-2">Name</th>
                  <th className="px-3 py-2">Routes</th>
                  <th className="px-3 py-2">Latest import</th>
                  <th className="px-3 py-2">GTFS URL</th>
                  <th className="px-3 py-2 text-right">Delete</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-surface-border">
                {agencies.map((a) => (
                  <tr key={a.id} className="bg-surface-base/40">
                    <td className="px-3 py-2 font-mono text-[10px] leading-snug break-all text-fg-muted">
                      {a.id}
                    </td>
                    <td className="px-3 py-2">
                      <span className="font-medium text-fg-secondary">{a.name}</span>
                      <p className="text-[11px] text-fg-muted">
                        {a.short_name ?? "—"}
                      </p>
                    </td>
                    <td className="px-3 py-2 text-fg-subtle">
                      {a.route_count ?? 0}
                    </td>
                    <td className="px-3 py-2 text-xs text-fg-muted">
                      {a.latest_import_status ?? "—"}
                      {a.latest_import_at ? (
                        <span className="mt-0.5 block text-[10px] text-fg-dim">
                          {new Date(a.latest_import_at).toLocaleString()}
                        </span>
                      ) : null}
                    </td>
                    <td className="min-w-0 max-w-xl break-all px-3 py-2 font-mono text-[10px] leading-snug text-fg-muted">
                      {a.gtfs_url ?? "—"}
                    </td>
                    <td className="px-3 py-2 text-right">
                      <button
                        type="button"
                        onClick={() => {
                          setDeleteFeedErr(null);
                          setFeedPendingDelete(a);
                        }}
                        className="rounded border border-rose-600/35 px-2 py-1 text-[11px] font-medium text-rose-800 hover:border-rose-500/50 dark:border-rose-500/40 dark:text-rose-200 dark:hover:border-rose-400/60"
                      >
                        Delete
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </SettingsPanelSection>

      {feedPendingDelete ? (
        <ConfirmDeleteModal
          title="Delete this feed?"
          description={
            <>
              <p className="font-medium text-fg">{feedPendingDelete.name}</p>
              <p className="font-mono text-[10px] text-fg-muted">
                {feedPendingDelete.id}
              </p>
              <p className="mt-2 text-xs text-rose-300/90">
                {feedImportCount > 0
                  ? `All ${feedImportCount} import(s), GTFS data, pipeline logs, and related energy runs for this feed will be removed.`
                  : "This feed and any linked data will be removed."}{" "}
                This cannot be undone.
              </p>
            </>
          }
          confirmLabel="Delete feed"
          busy={deleteFeedBusy}
          error={deleteFeedErr}
          onClose={() => {
            if (deleteFeedBusy) return;
            setFeedPendingDelete(null);
            setDeleteFeedErr(null);
          }}
          onConfirm={() => void confirmDeleteFeed()}
        />
      ) : null}
    </div>
  );
}

export function FeedImportsSettingsCard({ embedded = false }: { embedded?: boolean }) {
  const { fips: stateFips } = useStateScope();
  const feedsUrl = `${API_BASE_URL}${scopedPath("/feeds", stateFips)}`;
  const importsUrl = `${API_BASE_URL}${scopedPath("/feeds/imports?limit=150", stateFips)}`;
  const { data, mutate } = useSWR<AgencyFeed[]>(feedsUrl, fetcher);
  const { data: allImports, mutate: mutateAllImports } = useSWR<
    FeedImportListItem[]
  >(importsUrl, fetcher);
  const mutateAgencies = mutate;

  const [importFeedId, setImportFeedId] = useState("");
  const [importUrl, setImportUrl] = useState("");
  const [importFile, setImportFile] = useState<File | null>(null);
  const [importBusy, setImportBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [formErr, setFormErr] = useState<string | null>(null);
  const [rerunBusy, setRerunBusy] = useState<string | null>(null);
  const [rerunPending, setRerunPending] = useState<{
    row: FeedImportListItem;
    scope: "pipeline" | "gtfs";
  } | null>(null);
  const [rerunErr, setRerunErr] = useState<string | null>(null);
  const [importsListRefreshing, setImportsListRefreshing] = useState(false);
  const [inspectImport, setInspectImport] = useState<FeedImportListItem | null>(
    null,
  );
  const [importPendingDelete, setImportPendingDelete] =
    useState<FeedImportListItem | null>(null);
  const [deleteImportBusy, setDeleteImportBusy] = useState(false);
  const [deleteImportErr, setDeleteImportErr] = useState<string | null>(null);

  const importsKey =
    importFeedId && data?.some((f) => f.id === importFeedId)
      ? `${API_BASE_URL}/feeds/${importFeedId}/imports`
      : null;
  const {
    data: imports,
    mutate: mutateImports,
    isLoading: importsLoading,
  } = useSWR<FeedImportListItem[]>(importsKey, fetcher);

  useEffect(() => {
    setImportFeedId("");
    setInspectImport(null);
    setImportPendingDelete(null);
    setRerunPending(null);
  }, [stateFips]);

  async function queueImport(e: React.FormEvent) {
    e.preventDefault();
    setFormErr(null);
    setMsg(null);
    if (!importFeedId) {
      setFormErr("Select a feed.");
      return;
    }
    if (importUrl.trim() && importFile) {
      setFormErr("Use either a URL or a file, not both.");
      return;
    }
    setImportBusy(true);
    try {
      let res: Response;
      if (importFile) {
        const fd = new FormData();
        fd.append("file", importFile);
        res = await fetch(`${API_BASE_URL}/feeds/${importFeedId}/imports`, {
          method: "POST",
          body: fd,
        });
      } else if (importUrl.trim()) {
        res = await fetch(`${API_BASE_URL}/feeds/${importFeedId}/imports`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ source_uri: importUrl.trim() }),
        });
      } else {
        res = await fetch(`${API_BASE_URL}/feeds/${importFeedId}/imports`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: "{}",
        });
      }
      if (!res.ok) {
        const t = await res.text().catch(() => "");
        throw new Error(`${res.status}: ${t}`);
      }
      const created = (await res.json()) as { id?: string; status?: string } | null;
      setMsg("Import queued.");
      setImportFile(null);
      const seedChain: ImportChainStatus | null = created?.id
        ? {
            import_id: String(created.id),
            feed_name: null,
            import_status: String(created.status ?? "queued"),
            started: true,
            active: true,
            dismissed: false,
            triggered_at: new Date().toISOString(),
            nodes: [
              {
                key: "import",
                label: "GTFS import & pipeline",
                status: "running",
                run_id: String(created.id),
              },
              { key: "gap_statewide", label: "Gap analysis + tract", status: "queued", run_id: null },
              { key: "accessibility", label: "Accessibility", status: "queued", run_id: null },
              { key: "ai_insights", label: "AI insights", status: "queued", run_id: null },
              { key: "energy", label: "Energy run (this import)", status: "queued", run_id: null },
            ],
          }
        : null;
      void globalMutate(["active-import-chain", stateFips ?? ""], seedChain, {
        revalidate: true,
      });
      await mutateImports();
      await mutateAllImports();
      await mutateAgencies();
    } catch (err) {
      setFormErr((err as Error).message);
    } finally {
      setImportBusy(false);
    }
  }

  async function confirmRerun() {
    if (!rerunPending) return;
    const { row, scope } = rerunPending;
    setRerunErr(null);
    setRerunBusy(`${row.id}:${scope}`);
    try {
      await reloadFeedImport(row.id, scope);
      setMsg(`Reload queued (${scope}).`);
      setRerunPending(null);
      await mutateAllImports();
      await mutateAgencies();
      if (importsKey) await mutateImports();
    } catch (err) {
      setRerunErr((err as Error).message);
    } finally {
      setRerunBusy(null);
    }
  }

  async function refreshImportsList() {
    setImportsListRefreshing(true);
    try {
      await Promise.all([
        mutateAllImports(),
        mutateAgencies(),
        ...(importsKey ? [mutateImports()] : []),
      ]);
    } finally {
      setImportsListRefreshing(false);
    }
  }

  async function confirmDeleteImport() {
    if (!importPendingDelete) return;
    setDeleteImportBusy(true);
    setDeleteImportErr(null);
    try {
      await apiDelete(`/feeds/imports/${importPendingDelete.id}`);
      if (inspectImport?.id === importPendingDelete.id) {
        setInspectImport(null);
      }
      setImportPendingDelete(null);
      await Promise.all([
        mutateAllImports(),
        mutateAgencies(),
        ...(importsKey ? [mutateImports()] : []),
      ]);
      await mutate();
    } catch (e) {
      setDeleteImportErr((e as Error).message);
    } finally {
      setDeleteImportBusy(false);
    }
  }

  return (
    <div className={embedded ? "w-full p-5" : "w-full rounded-lg border border-surface-border bg-surface-raised p-5"}>
      {!embedded ? (
        <SettingsSectionTitle className="text-fg-muted">
          Feed imports
        </SettingsSectionTitle>
      ) : null}

      <SettingsPanelSection
        title="Queue GTFS import">
      <form onSubmit={queueImport} className="space-y-3">
        <label className="block text-xs text-fg-muted">
          Feed
          <select
            value={importFeedId}
            onChange={(e) => setImportFeedId(e.target.value)}
            className="mt-1 w-full rounded-md border border-surface-border bg-surface-input px-3 py-2 text-sm text-fg-secondary"
          >
            <option value="">—</option>
            {data?.map((f) => (
              <option key={f.id} value={f.id}>
                {f.name}
              </option>
            ))}
          </select>
        </label>
        <label className="block text-xs text-fg-muted">
          Source URL (optional)
          <input
            value={importUrl}
            onChange={(e) => setImportUrl(e.target.value)}
            type="url"
            disabled={!!importFile}
            className="mt-1 w-full rounded-md border border-surface-border bg-surface-input px-3 py-2 text-sm text-fg-secondary disabled:opacity-50"
          />
        </label>
        <label className="block text-xs text-fg-muted">
          ZIP file (optional)
          <input
            type="file"
            accept=".zip,application/zip"
            disabled={!!importUrl.trim()}
            onChange={(e) => setImportFile(e.target.files?.[0] ?? null)}
            className="mt-1 w-full text-sm text-fg-subtle file:mr-2 file:rounded-md file:border-0 file:bg-surface-border file:px-3 file:py-1.5 file:text-fg-secondary"
          />
        </label>
        <button
          type="submit"
          disabled={importBusy || !importFeedId}
          className="rounded-md border border-surface-border bg-surface-base px-4 py-2 text-sm font-medium text-fg-secondary hover:border-accent/50 hover:text-fg disabled:opacity-50"
        >
          {importBusy ? "Queueing…" : "Queue import"}
        </button>
      </form>
      {(msg || formErr) && (
        <div className="mt-4 flex flex-wrap gap-3 text-sm">
          {msg ? <span className="text-teal-600/90">{msg}</span> : null}
          {formErr ? (
            <span className="text-rose-400/90">{formErr}</span>
          ) : null}
        </div>
      )}
      </SettingsPanelSection>

      <SettingsPanelSection
        title="Import runs">
        <div className="mb-3 flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => void refreshImportsList()}
            disabled={importsListRefreshing}
            className="rounded-md border border-surface-border bg-surface-base px-2.5 py-1 text-xs font-medium text-fg-soft hover:border-accent/40 hover:text-fg disabled:opacity-50"
          >
            {importsListRefreshing ? "Reloading…" : "Reload"}
          </button>
        </div>
        {!allImports?.length ? (
          <p className="text-sm text-fg-muted">No imports yet.</p>
        ) : (
          <div className="overflow-x-auto rounded-lg border border-surface-border">
            <table className="w-full min-w-[880px] text-left text-sm">
              <thead className="sticky top-0 z-10 border-b border-surface-border bg-white text-xs font-medium uppercase tracking-wide text-fg-secondary dark:bg-surface-raised dark:text-fg-muted">
                <tr>
                  <th className="px-3 py-2">Import ID</th>
                  <th className="px-3 py-2">Feed</th>
                  <th className="px-3 py-2">When</th>
                  <th className="px-3 py-2">Status</th>
                  <th className="px-3 py-2 text-right">Routes</th>
                  <th className="px-3 py-2 text-right">Stops</th>
                  <th className="px-3 py-2 text-right">Shapes</th>
                  <th className="px-3 py-2 text-center">Details</th>
                  <th className="px-3 py-2">Actions</th>
                  <th className="px-3 py-2 text-right">Delete</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-surface-border">
                {allImports.map((im) => (
                  <tr key={im.id} className="bg-surface-base/40">
                    <td className="px-3 py-2 font-mono text-[10px] leading-snug break-all text-fg-muted">
                      {im.id}
                    </td>
                    <td className="px-3 py-2 text-fg-secondary">{im.feed_name}</td>
                    <td className="whitespace-nowrap px-3 py-2 text-xs text-fg-muted">
                      {new Date(im.created_at).toLocaleString()}
                    </td>
                    <td className="px-3 py-2 text-xs">
                      <span
                        className={
                          im.status === "succeeded"
                            ? "text-teal-500"
                            : im.status === "pipeline_failed"
                              ? "text-amber-400"
                              : im.status === "failed"
                                ? "text-rose-400"
                                : "text-fg-subtle"
                        }
                      >
                        {im.status}
                      </span>
                    </td>
                    <td className="px-3 py-2 text-right text-xs font-semibold tabular-nums text-fg-secondary">
                      {im.routes_count ?? 0}
                    </td>
                    <td className="px-3 py-2 text-right text-xs text-fg-subtle">
                      {im.stops_count ?? 0}
                    </td>
                    <td className="px-3 py-2 text-right text-xs text-fg-subtle">
                      {im.shapes_count ?? 0}
                    </td>
                    <td className="whitespace-nowrap px-3 py-2 text-center">
                      <button
                        type="button"
                        onClick={() => setInspectImport(im)}
                        className="rounded border border-surface-border px-2 py-1 text-[11px] text-fg-soft hover:border-accent/40"
                      >
                        Details
                      </button>
                    </td>
                    <td className="max-w-[10rem] px-3 py-2">
                      <div className="flex flex-wrap gap-x-2 gap-y-1">
                        {im.status === "failed" ||
                        im.status === "pipeline_failed" ? (
                          <button
                            type="button"
                            onClick={() => setInspectImport(im)}
                            className="rounded border border-rose-500/40 px-2 py-1 text-[11px] text-rose-200 hover:border-rose-400/60"
                          >
                            Error
                          </button>
                        ) : null}
                        <button
                          type="button"
                          disabled={
                            (im.status !== "succeeded" &&
                              im.status !== "pipeline_failed") ||
                            rerunBusy === `${im.id}:pipeline`
                          }
                          onClick={() => {
                            setRerunErr(null);
                            setRerunPending({ row: im, scope: "pipeline" });
                          }}
                          className="rounded border border-surface-border px-2 py-1 text-[11px] text-fg-soft hover:border-accent/40 disabled:opacity-40"
                        >
                          Pipeline
                        </button>
                        <button
                          type="button"
                          disabled={
                            im.status === "running" ||
                            im.status === "queued" ||
                            im.status === "pending" ||
                            rerunBusy === `${im.id}:gtfs`
                          }
                          onClick={() => {
                            setRerunErr(null);
                            setRerunPending({ row: im, scope: "gtfs" });
                          }}
                          className="rounded border border-surface-border px-2 py-1 text-[11px] text-fg-soft hover:border-accent/40 disabled:opacity-40"
                        >
                          GTFS
                        </button>
                      </div>
                    </td>
                    <td className="px-3 py-2 text-right">
                      <button
                        type="button"
                        onClick={() => {
                          setDeleteImportErr(null);
                          setImportPendingDelete(im);
                        }}
                        className="rounded border border-rose-600/35 px-2 py-1 text-[11px] font-medium text-rose-800 hover:border-rose-500/50 hover:bg-rose-50 disabled:opacity-50 dark:border-rose-500/40 dark:text-rose-200 dark:hover:border-rose-400/60 dark:hover:bg-rose-950/40"
                      >
                        Delete
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </SettingsPanelSection>

      {inspectImport ? (
        <FeedImportInspectDialog
          row={inspectImport}
          onClose={() => setInspectImport(null)}
        />
      ) : null}
      {rerunPending ? (
        <FeedImportReloadModal
          row={rerunPending.row}
          scope={rerunPending.scope}
          busy={rerunBusy === `${rerunPending.row.id}:${rerunPending.scope}`}
          error={rerunErr}
          onClose={() => {
            if (rerunBusy) return;
            setRerunPending(null);
            setRerunErr(null);
          }}
          onConfirm={() => void confirmRerun()}
        />
      ) : null}
      {importPendingDelete ? (
        <ConfirmDeleteModal
          title="Delete this import?"
          description={
            <>
              <p>{importPendingDelete.feed_name}</p>
              <p className="font-mono text-[10px] text-fg-muted">
                {importPendingDelete.id}
              </p>
              <p className="mt-2 text-xs text-rose-300/90">
                GTFS, pipeline data, and any energy runs for this ingest will be
                removed. This cannot be undone.
              </p>
            </>
          }
          confirmLabel="Delete import"
          busy={deleteImportBusy}
          error={deleteImportErr}
          onClose={() => {
            if (deleteImportBusy) return;
            setImportPendingDelete(null);
            setDeleteImportErr(null);
          }}
          onConfirm={() => void confirmDeleteImport()}
        />
      ) : null}
    </div>
  );
}
