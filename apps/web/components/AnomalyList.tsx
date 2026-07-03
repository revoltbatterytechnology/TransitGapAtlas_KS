"use client";

import { useMemo, useState } from "react";
import useSWR from "swr";
import {
  API_BASE_URL,
  apiPost,
  type FeedRow,
  type Anomaly,
  type AnomalyScanResult,
} from "@/lib/api";
import { useStateScope } from "@/lib/useStateScope";

const fetcher = (url: string) => fetch(url).then((r) => r.json());

const SEVERITIES = ["info", "warn", "error"] as const;

function severityClass(severity: string): string {
  if (severity === "error") {
    return "bg-rose-500/15 text-rose-700 dark:text-rose-300";
  }
  if (severity === "warn") {
    return "bg-amber-500/15 text-amber-800 dark:text-amber-300";
  }
  return "bg-surface-border text-fg-subtle";
}

function AnomalyDetailDrawer({
  row,
  onClose,
}: {
  row: Anomaly;
  onClose: () => void;
}) {
  return (
    <div
      className="fixed inset-0 z-50 flex items-end justify-center bg-black/75 p-4 sm:items-center"
      role="dialog"
      aria-modal
      onClick={onClose}
    >
      <div
        className="max-h-[85vh] w-full max-w-xl overflow-y-auto rounded-xl border border-surface-border bg-surface-raised p-5 shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex flex-wrap items-start justify-between gap-3 border-b border-surface-border pb-3">
          <div>
            <h3 className="text-sm font-semibold text-fg">
              {row.rule}
              <span
                className={`ml-2 rounded-full px-2 py-0.5 text-[10px] uppercase tracking-wide ${severityClass(row.severity)}`}
              >
                {row.severity}
              </span>
            </h3>
            <p className="mt-1 font-mono text-[10px] text-fg-muted">{row.id}</p>
            <p className="mt-1 text-xs text-fg-subtle">
              {row.entity_type} · {row.entity_id ?? "—"}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-md border border-surface-border bg-surface-base px-3 py-1 text-xs text-fg-secondary hover:border-accent hover:text-accent"
          >
            Close
          </button>
        </div>
        <dl className="mt-3 grid gap-2 text-xs">
          <div className="grid grid-cols-[120px_1fr] gap-2">
            <dt className="text-fg-muted">feed_import_id</dt>
            <dd className="break-all font-mono text-fg-soft">
              {row.feed_import_id ?? "—"}
            </dd>
          </div>
          <div className="grid grid-cols-[120px_1fr] gap-2">
            <dt className="text-fg-muted">score</dt>
            <dd className="font-mono text-fg-soft">{row.score ?? "—"}</dd>
          </div>
          <div className="grid grid-cols-[120px_1fr] gap-2">
            <dt className="text-fg-muted">detected_at</dt>
            <dd className="font-mono text-fg-soft">
              {new Date(row.detected_at).toLocaleString()}
            </dd>
          </div>
        </dl>
        <h4 className="mt-4 text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
          Details
        </h4>
        <pre className="mt-1 max-h-72 overflow-auto rounded-md border border-surface-border bg-surface-base p-3 font-mono text-[11px] text-fg-soft">
          {JSON.stringify(row.details, null, 2)}
        </pre>
      </div>
    </div>
  );
}

export function AnomalyList() {
  const { fips: stateFips } = useStateScope();
  const agenciesUrl = stateFips
    ? `${API_BASE_URL}/feeds?state_fips=${encodeURIComponent(stateFips)}`
    : `${API_BASE_URL}/feeds`;
  const { data: agencies } = useSWR<FeedRow[]>(agenciesUrl, fetcher);
  const { data: rules } = useSWR<string[]>(
    `${API_BASE_URL}/anomalies/rules`,
    fetcher,
  );

  const [agencyId, setAgencyId] = useState<string>("");
  const [ruleFilter, setRuleFilter] = useState<string>("");
  const [severityFilter, setSeverityFilter] = useState<string>("");
  const [scanBusy, setScanBusy] = useState(false);
  const [scanMsg, setScanMsg] = useState<string | null>(null);
  const [scanErr, setScanErr] = useState<string | null>(null);
  const [selected, setSelected] = useState<Anomaly | null>(null);

  const listUrl = useMemo(() => {
    const qs = new URLSearchParams({ limit: "200" });
    if (agencyId) qs.set("feed_id", agencyId);
    else if (stateFips) qs.set("state_fips", stateFips);
    if (ruleFilter) qs.set("rule", ruleFilter);
    if (severityFilter) qs.set("severity", severityFilter);
    return `${API_BASE_URL}/anomalies?${qs.toString()}`;
  }, [agencyId, ruleFilter, severityFilter, stateFips]);

  const { data, isLoading, mutate, error } = useSWR<Anomaly[]>(
    listUrl,
    fetcher,
    { refreshInterval: 30_000 },
  );

  async function runScan() {
    if (!agencyId) {
      setScanErr("Pick an agency feed before scanning.");
      return;
    }
    setScanBusy(true);
    setScanErr(null);
    setScanMsg(null);
    try {
      const result = await apiPost<AnomalyScanResult>("/anomalies/scan", {
        feed_id: agencyId,
      });
      setScanMsg(
        `Scanned ${result.rules_run.length} rules · ${result.total} findings.`,
      );
      await mutate();
    } catch (e) {
      setScanErr((e as Error).message);
    } finally {
      setScanBusy(false);
    }
  }

  return (
    <div className="space-y-4 rounded-lg border border-surface-border bg-surface-raised p-5">
      <header className="flex flex-wrap items-baseline justify-between gap-3 border-b border-surface-border pb-3">
        <h2 className="text-xs font-semibold uppercase tracking-wider text-fg-muted">
          GTFS anomalies
        </h2>
        <span className="text-[11px] text-fg-muted">
          {data ? `${data.length} loaded` : ""}
        </span>
      </header>

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <label className="flex flex-col text-[11px] text-fg-muted">
          Agency feed
          <select
            value={agencyId}
            onChange={(e) => setAgencyId(e.target.value)}
            className="mt-1 rounded-md border border-surface-border bg-surface-base px-2 py-1.5 text-sm text-fg-secondary"
          >
            <option value="">All</option>
            {(agencies ?? []).map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col text-[11px] text-fg-muted">
          Rule
          <select
            value={ruleFilter}
            onChange={(e) => setRuleFilter(e.target.value)}
            className="mt-1 rounded-md border border-surface-border bg-surface-base px-2 py-1.5 text-sm text-fg-secondary"
          >
            <option value="">All rules</option>
            {(rules ?? []).map((r) => (
              <option key={r} value={r}>
                {r}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col text-[11px] text-fg-muted">
          Severity
          <select
            value={severityFilter}
            onChange={(e) => setSeverityFilter(e.target.value)}
            className="mt-1 rounded-md border border-surface-border bg-surface-base px-2 py-1.5 text-sm text-fg-secondary"
          >
            <option value="">All severities</option>
            {SEVERITIES.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </label>
        <div className="flex items-end gap-2">
          <button
            type="button"
            onClick={runScan}
            disabled={scanBusy || !agencyId}
            className="rounded-md border border-surface-border bg-surface-base px-3 py-1.5 text-sm font-medium text-fg-secondary hover:border-accent hover:text-accent disabled:opacity-50"
          >
            {scanBusy ? "Scanning…" : "Run scan"}
          </button>
          <button
            type="button"
            onClick={() => mutate()}
            className="rounded-md border border-surface-border bg-surface-base px-3 py-1.5 text-sm text-fg-secondary hover:border-accent hover:text-accent"
          >
            Refresh
          </button>
        </div>
      </div>

      {scanMsg ? <p className="text-xs text-accent-muted">{scanMsg}</p> : null}
      {scanErr ? (
        <p className="text-xs text-rose-700 dark:text-rose-400">{scanErr}</p>
      ) : null}

      {error ? (
        <p className="text-sm text-rose-700 dark:text-rose-400">
          Failed to load anomalies.
        </p>
      ) : isLoading ? (
        <p className="text-sm text-fg-muted">Loading anomalies…</p>
      ) : !data || data.length === 0 ? (
        <p className="text-sm text-fg-muted">
          No anomalies match these filters. Try running a scan on a selected
          agency feed.
        </p>
      ) : (
        <div className="overflow-x-auto rounded-md border border-surface-border">
          <table className="w-full min-w-[640px] text-left text-xs">
            <thead className="border-b border-surface-border bg-surface-base/60 text-[10px] uppercase tracking-wide text-fg-muted">
              <tr>
                <th className="px-3 py-2">Rule</th>
                <th className="px-3 py-2">Severity</th>
                <th className="px-3 py-2">Entity</th>
                <th className="px-3 py-2 text-right">Score</th>
                <th className="px-3 py-2">Detected</th>
                <th className="px-3 py-2">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-surface-border">
              {data.map((row) => (
                <tr key={row.id} className="hover:bg-surface-base/40">
                  <td className="px-3 py-2 font-mono text-fg-soft">
                    {row.rule}
                  </td>
                  <td className="px-3 py-2">
                    <span
                      className={`rounded-full px-2 py-0.5 text-[10px] uppercase tracking-wide ${severityClass(row.severity)}`}
                    >
                      {row.severity}
                    </span>
                  </td>
                  <td className="px-3 py-2 text-fg-secondary">
                    <span className="text-fg-muted">{row.entity_type}</span>{" "}
                    <span className="font-mono">{row.entity_id ?? "—"}</span>
                  </td>
                  <td className="px-3 py-2 text-right font-mono tabular-nums text-fg-soft">
                    {row.score == null ? "—" : row.score.toFixed(2)}
                  </td>
                  <td className="px-3 py-2 font-mono text-[10px] text-fg-muted">
                    {new Date(row.detected_at).toLocaleString()}
                  </td>
                  <td className="px-3 py-2">
                    <button
                      type="button"
                      onClick={() => setSelected(row)}
                      className="rounded border border-surface-border bg-surface-base px-2 py-0.5 text-[11px] text-fg-secondary hover:border-accent hover:text-accent"
                    >
                      Details
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {selected ? (
        <AnomalyDetailDrawer row={selected} onClose={() => setSelected(null)} />
      ) : null}
    </div>
  );
}
