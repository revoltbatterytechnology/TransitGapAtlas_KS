"use client";

import { useMemo, useState } from "react";
import useSWR from "swr";
import {
  API_BASE_URL,
  fetchImportLogs,
  type FeedImportListItem,
  type LogReadResponse,
} from "@/lib/api";
import { FeedImportLogSection } from "@/components/FeedImportLogSection";
import {
  SettingsPanelSection,
  SettingsSectionTitle,
} from "@/components/SettingsSectionTitle";
import { useStateScope } from "@/lib/useStateScope";

const fetcher = (url: string) => fetch(url).then((r) => r.json());

type ImportLogsBundle = {
  pipeline: LogReadResponse | null;
  detail: LogReadResponse | null;
};

export function ImportLogsPanel({ embedded = false }: { embedded?: boolean }) {
  const { fips: stateFips } = useStateScope();
  const [importLogsPick, setImportLogsPick] = useState("");
  const [importLogsData, setImportLogsData] = useState<
    ImportLogsBundle | null | undefined
  >(undefined);
  const [importLogsError, setImportLogsError] = useState<string | null>(null);
  const [logsLoadBusy, setLogsLoadBusy] = useState(false);

  const importsUrl = stateFips
    ? `${API_BASE_URL}/feeds/imports?limit=150&state_fips=${encodeURIComponent(stateFips)}`
    : `${API_BASE_URL}/feeds/imports?limit=150`;
  const { data: allImports } = useSWR<FeedImportListItem[]>(
    importsUrl,
    fetcher,
  );

  const pickedImportRow = useMemo(
    () =>
      importLogsPick
        ? allImports?.find((im) => im.id === importLogsPick)
        : undefined,
    [allImports, importLogsPick],
  );

  async function loadImportLogs() {
    if (!importLogsPick) return;
    setLogsLoadBusy(true);
    setImportLogsError(null);
    setImportLogsData(undefined);
    try {
      const [pipeline, detail] = await Promise.all([
        fetchImportLogs(importLogsPick, "pipeline"),
        fetchImportLogs(importLogsPick, "pipeline_detail"),
      ]);
      setImportLogsData({ pipeline, detail });
    } catch (ex) {
      setImportLogsError(ex instanceof Error ? ex.message : "Failed to load logs");
      setImportLogsData(null);
    } finally {
      setLogsLoadBusy(false);
    }
  }

  function handleImportPickChange(id: string) {
    setImportLogsPick(id);
    setImportLogsData(undefined);
    setImportLogsError(null);
  }

  return (
    <div className={embedded ? "w-full p-5" : "w-full rounded-lg border border-surface-border bg-surface-raised p-5"}>
      <div className="flex flex-wrap items-center gap-2">
        {!embedded ? (
          <SettingsSectionTitle className="text-fg-muted">
            Import logs
          </SettingsSectionTitle>
        ) : null}
      </div>

      {!allImports?.length ? (
        <p className="mt-4 text-sm text-fg-muted">No imports to inspect yet.</p>
      ) : (
        <>
          <SettingsPanelSection
            title="Select import">
            <label className="block max-w-xl">
              <span className="text-xs font-medium text-fg-muted">Import</span>
              <select
                className="mt-1 w-full rounded-md border border-surface-border bg-surface-input px-3 py-2 text-sm text-fg-secondary"
                value={importLogsPick}
                onChange={(e) => handleImportPickChange(e.target.value)}
              >
                <option value="">Select import…</option>
                {[...allImports]
                  .sort(
                    (a, b) =>
                      new Date(b.created_at).getTime() -
                      new Date(a.created_at).getTime(),
                  )
                  .map((im) => (
                    <option key={im.id} value={im.id}>
                      {im.feed_name} · {im.status} ·{" "}
                      {new Date(im.created_at).toLocaleString()}
                    </option>
                  ))}
              </select>
            </label>
          </SettingsPanelSection>

          {importLogsPick ? (
            <SettingsPanelSection title="Pipeline logs">
              <div className="space-y-3 rounded-md border border-surface-border bg-surface-base/50 p-4">
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    onClick={() => void loadImportLogs()}
                    disabled={logsLoadBusy}
                    className="rounded-md border border-surface-border bg-surface-base px-2.5 py-1 text-xs font-medium text-fg-soft hover:border-accent/40 hover:text-fg disabled:opacity-50"
                  >
                    {logsLoadBusy ? "Loading…" : "Load logs"}
                  </button>
                </div>
                {pickedImportRow ? (
                  <>
                    <div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-surface-border pb-3">
                      <div>
                        <p className="text-sm font-medium text-fg-secondary">
                          {pickedImportRow.feed_name}
                        </p>
                        <p className="mt-1 font-mono text-[10px] text-fg-muted">
                          {pickedImportRow.id}
                        </p>
                        <p className="mt-1 text-xs text-fg-subtle">
                          Status:{" "}
                          <span
                            className={
                              pickedImportRow.status === "succeeded"
                                ? "text-teal-500"
                                : pickedImportRow.status === "pipeline_failed"
                                  ? "text-amber-400"
                                  : pickedImportRow.status === "failed"
                                    ? "text-rose-400"
                                    : "text-fg-subtle"
                            }
                          >
                            {pickedImportRow.status}
                          </span>
                          {" · "}
                          {new Date(
                            pickedImportRow.created_at,
                          ).toLocaleString()}
                        </p>
                      </div>
                    </div>
                    {pickedImportRow.error_log ? (
                      <div>
                        <p className="text-xs font-medium uppercase tracking-wider text-rose-400/90">
                          Import error (server)
                        </p>
                        <pre className="mt-2 max-h-36 overflow-auto whitespace-pre-wrap break-words rounded border border-rose-500/25 bg-rose-950/15 p-3 font-mono text-xs text-rose-100/90">
                          {pickedImportRow.error_log}
                        </pre>
                      </div>
                    ) : null}
                  </>
                ) : (
                  <p className="border-b border-surface-border pb-3 text-xs text-fg-muted">
                    This import isn&apos;t in the current list anymore. Pick
                    another import or reload feeds in Feed imports above.
                  </p>
                )}
                {importLogsError ? (
                  <p className="text-xs text-rose-400">{importLogsError}</p>
                ) : null}
                {importLogsData !== undefined ? (
                  <>
                    <FeedImportLogSection
                      title="Pipeline log"
                      data={importLogsData?.pipeline}
                    />
                    <FeedImportLogSection
                      title="Pipeline detail"
                      data={importLogsData?.detail}
                    />
                  </>
                ) : (
                  <p className="text-xs text-fg-dim">
                    Select an import and click Load logs to fetch pipeline logs.
                  </p>
                )}
              </div>
            </SettingsPanelSection>
          ) : null}
        </>
      )}
    </div>
  );
}
