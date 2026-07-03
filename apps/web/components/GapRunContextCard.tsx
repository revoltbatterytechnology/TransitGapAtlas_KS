"use client";

import { useState } from "react";
import type { AnalysisRun, GapAnalysisSummary, GapWeightsSnapshot } from "@/lib/api";

function formatNumber(n: number | null | undefined): string {
  if (n == null) return "—";
  return n.toLocaleString(undefined, { maximumFractionDigits: 0 });
}

function formatGapRunScope(run: AnalysisRun): string {
  const params = run.params as Record<string, unknown> | null;
  if (!params) return "Unknown scope";
  if (params.feed_import_id)
    return `Import ${String(params.feed_import_id).slice(0, 8)}…`;
  const feeds = params.feed_ids;
  if (Array.isArray(feeds) && feeds.length)
    return `Agency feed ${String(feeds[0]).slice(0, 8)}…`;
  return "Statewide";
}

function StatusPill({ status }: { status: string }) {
  const s = status.toLowerCase();
  const cls =
    s === "succeeded"
      ? "bg-emerald-500/15 text-emerald-800 dark:text-emerald-300"
      : s === "failed"
        ? "bg-rose-500/15 text-rose-800 dark:text-rose-300"
        : s === "running" || s === "queued"
          ? "bg-amber-500/15 text-amber-800 dark:text-amber-300"
          : "bg-surface-border/50 text-fg-muted";
  return (
    <span
      className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${cls}`}
    >
      {status}
    </span>
  );
}

const SEVERITY_ROWS = [
  {
    key: "high" as const,
    label: "High",
    bar: "bg-rose-500",
    text: "text-rose-700 dark:text-rose-300",
  },
  {
    key: "medium" as const,
    label: "Med",
    bar: "bg-amber-500",
    text: "text-amber-800 dark:text-amber-300",
  },
  {
    key: "low" as const,
    label: "Low",
    bar: "bg-emerald-500",
    text: "text-emerald-800 dark:text-emerald-300",
  },
];

const COVERED_ROW = {
  key: "covered" as const,
  label: "Covered",
  bar: "bg-slate-400",
  text: "text-slate-700 dark:text-slate-300",
};

function SeverityBreakdownCard({
  geography,
  total,
  gapCount,
  coveredCount,
  counts,
}: {
  geography: string;
  total: number;
  gapCount?: number;
  coveredCount?: number;
  counts: Record<string, number | undefined>;
}) {
  const severityRows = SEVERITY_ROWS.map((row) => ({
    ...row,
    value: counts[row.key] ?? 0,
  }));
  const covered = coveredCount ?? counts.covered ?? 0;
  const gaps =
    gapCount ?? severityRows.reduce((sum, row) => sum + row.value, 0);
  const gapBarTotal = severityRows.reduce((sum, row) => sum + row.value, 0) || 1;
  const displayRows =
    covered > 0
      ? [...severityRows, { ...COVERED_ROW, value: covered }]
      : severityRows;
  const gapSummary =
    covered > 0
      ? `${formatNumber(gaps)} gaps · ${formatNumber(covered)} covered`
      : gaps > 0
        ? `${formatNumber(gaps)} gaps`
        : null;

  return (
    <div className="rounded-md border border-surface-border bg-white px-3 py-2.5 dark:bg-surface-input">
      <p className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
        {geography} analyzed
      </p>
      <p className="mt-1 font-mono text-2xl font-semibold tabular-nums text-fg-display">
        {formatNumber(total)}
      </p>
      {gapSummary ? (
        <p className="mt-0.5 text-[11px] leading-tight text-fg-muted">{gapSummary}</p>
      ) : null}
      <ul className="mt-2.5 space-y-2">
        {displayRows.map((row) => {
          const denom = row.key === "covered" ? total || 1 : gapBarTotal;
          const pct = Math.round((row.value / denom) * 100);
          return (
            <li key={row.key}>
              <div className="flex items-baseline justify-between gap-3 text-[11px]">
                <span className={`font-semibold ${row.text}`}>{row.label}</span>
                <span className="font-mono tabular-nums text-fg-default">
                  {formatNumber(row.value)}
                </span>
              </div>
              <div
                className="mt-1 h-1 overflow-hidden rounded-full bg-surface-border/60"
                role="presentation"
              >
                <div
                  className={`h-full rounded-full ${row.bar} transition-[width]`}
                  style={{ width: `${pct}%` }}
                />
              </div>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

const SEVERITY_DETAIL = [
  {
    key: "high",
    label: "High",
    color: "bg-rose-500",
    text: "text-rose-700 dark:text-rose-300",
    rule: "score ≥ 0.65 or nearest stop > 5 km",
  },
  {
    key: "medium",
    label: "Medium",
    color: "bg-amber-400",
    text: "text-amber-800 dark:text-amber-300",
    rule: "score ≥ 0.35 or nearest stop > 3 km",
  },
  {
    key: "low",
    label: "Low",
    color: "bg-emerald-500",
    text: "text-emerald-800 dark:text-emerald-300",
    rule: "otherwise",
  },
  {
    key: "covered",
    label: "Covered",
    color: "bg-slate-400",
    text: "text-slate-600 dark:text-slate-300",
    rule: "within service buffer (no nearest stop)",
  },
] as const;

function SeverityDetailModal({ onClose }: { onClose: () => void }) {
  return (
    <div
      className="fixed inset-0 z-[900] flex items-center justify-center bg-black/50 px-4"
      onClick={onClose}
    >
      <div
        className="relative w-full max-w-sm rounded-2xl border border-surface-border bg-white p-5 shadow-2xl dark:bg-surface-raised"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="mb-4 flex items-center justify-between">
          <p className="text-sm font-semibold text-fg">Gap severity</p>
          <button
            type="button"
            onClick={onClose}
            className="rounded-md p-1 text-fg-muted hover:bg-surface-border/40 hover:text-fg"
            aria-label="Close"
          >
            ✕
          </button>
        </div>
        <ul className="space-y-3">
          {SEVERITY_DETAIL.map((item) => (
            <li key={item.key} className="flex items-start gap-3">
              <span className={`mt-1 h-3 w-3 shrink-0 rounded-full ${item.color}`} />
              <span>
                <span className={`text-sm font-semibold ${item.text}`}>{item.label}</span>
                <span className="mt-0.5 block text-[12px] text-fg-muted">{item.rule}</span>
              </span>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}

function WeightsRow({ weights }: { weights: GapWeightsSnapshot }) {
  const items = [
    { label: "Population", pct: weights.weight_population },
    { label: "Mobility need", pct: weights.weight_mobility_need },
    { label: "Distance", pct: weights.weight_distance },
  ];
  return (
    <div className="flex flex-wrap gap-2">
      {items.map((w) => (
        <span
          key={w.label}
          className="rounded-md border border-surface-border bg-white px-2 py-1 text-[11px] text-fg-soft dark:bg-surface-input"
        >
          {w.label}{" "}
          <span className="font-mono tabular-nums text-fg">
            {(w.pct * 100).toFixed(0)}%
          </span>
        </span>
      ))}
    </div>
  );
}

export function GapRunContextCard({
  run,
  summary,
  stateName,
  weights,
  countyCount,
  countySev,
}: {
  run: AnalysisRun;
  summary: GapAnalysisSummary | undefined;
  stateName?: string;
  weights?: GapWeightsSnapshot | null;
  countyCount?: number;
  countySev?: Record<string, number>;
}) {
  const [showDetail, setShowDetail] = useState(false);
  const params = run.params as Record<string, unknown> | null;
  const buffer =
    summary?.buffer_meters ??
    (typeof params?.buffer_meters === "number" ? params.buffer_meters : 400);
  const scope = formatGapRunScope(run);
  const created = new Date(run.created_at).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });

  if (run.status !== "succeeded" || !summary) {
    return (
      <div className="space-y-3 rounded-lg border border-surface-border bg-white p-3 dark:bg-surface-raised">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <StatusPill status={run.status} />
            {stateName ? <span className="text-xs text-fg-soft">{stateName}</span> : null}
            <span className="text-xs text-fg-muted">· {scope}</span>
          </div>
          <button
            type="button"
            onClick={() => setShowDetail(true)}
            className="rounded-full border border-surface-border bg-white px-2.5 py-0.5 text-[10px] font-medium text-fg-muted hover:text-fg-soft dark:bg-surface-input"
          >
            Detail
          </button>
        </div>
        <p className="mt-2 text-xs leading-relaxed text-fg-muted">
          {buffer} m stop buffer configured. Map and gap table appear when this
          run finishes successfully.
        </p>
        {showDetail && <SeverityDetailModal onClose={() => setShowDetail(false)} />}
      </div>
    );
  }

  const tractSev = summary.by_severity ?? {};
  const bgSev = summary.block_groups?.by_severity ?? {};
  const hasCounty = (countyCount ?? 0) > 0 || (countySev && Object.keys(countySev).length > 0);
  const countyGapCount = countySev
    ? Object.entries(countySev).filter(([k]) => k !== "covered").reduce((s, [, v]) => s + v, 0)
    : countyCount ?? 0;

  return (
    <div className="space-y-3 rounded-lg border border-surface-border bg-white p-3 dark:bg-surface-raised">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5">
          <StatusPill status={run.status} />
          {stateName ? (
            <span className="text-xs font-medium text-fg-soft">{stateName}</span>
          ) : null}
          <span className="text-xs text-fg-muted">{scope}</span>
          <span className="text-xs text-fg-muted">· {created}</span>
        </div>
        <button
          type="button"
          onClick={() => setShowDetail(true)}
          className="shrink-0 rounded-full border border-surface-border bg-white px-2.5 py-0.5 text-[10px] font-medium text-fg-muted hover:text-fg-soft dark:bg-surface-input"
        >
          Detail
        </button>
      </div>

      <div className={`grid gap-2 ${hasCounty ? "sm:grid-cols-3" : "sm:grid-cols-2"}`}>
        {hasCounty ? (
          <SeverityBreakdownCard
            geography="Counties"
            total={countyCount ?? countyGapCount}
            gapCount={countyGapCount}
            coveredCount={countySev?.covered}
            counts={countySev ?? {}}
          />
        ) : null}
        <SeverityBreakdownCard
          geography="Tracts"
          total={summary.tract_count ?? summary.gap_count + (summary.covered_count ?? 0)}
          gapCount={summary.gap_count}
          coveredCount={summary.covered_count}
          counts={tractSev}
        />
        {summary.block_groups ? (
          <SeverityBreakdownCard
            geography="Block groups"
            total={
              summary.block_groups.total_count ??
              summary.block_groups.gap_count +
                (summary.block_groups.by_severity?.covered ?? 0)
            }
            gapCount={summary.block_groups.gap_count}
            coveredCount={
              summary.block_groups.covered_count ??
              summary.block_groups.by_severity?.covered
            }
            counts={bgSev}
          />
        ) : (
          <div className="rounded-md border border-dashed border-surface-border/60 px-3 py-2 text-[11px] text-fg-muted">
            Block group step not in this run
          </div>
        )}
      </div>

      {weights ? <WeightsRow weights={weights} /> : null}

      {showDetail && <SeverityDetailModal onClose={() => setShowDetail(false)} />}
    </div>
  );
}
