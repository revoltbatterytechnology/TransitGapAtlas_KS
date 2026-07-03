"use client";

import { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import useSWR from "swr";
import { fetchAnomalyRules, fetchInsightRunDetail } from "@/lib/api";

const ROUTE_ANOMALY_RULES = new Set([
  "route_no_trips",
  "dwell_outlier",
]);

const RULE_LABELS: Record<string, string> = {
  schedule_gap: "Schedule gap",
  shape_discontinuity: "Shape discontinuity",
  orphan_shape: "Orphan shape",
  duplicate_stop_sequence: "Duplicate stop sequence",
  dwell_outlier: "Dwell time outlier (per route)",
  route_no_trips: "Routes with no trips",
  invalid_shape_geometry: "Invalid shape geometry",
  stop_without_trips: "Stops without trips",
};

const RULE_DESCRIPTIONS: Record<string, string> = {
  schedule_gap:
    "Calendar-day service with no stop_times scheduled for that day.",
  shape_discontinuity:
    "Shape segments exceed a configurable jump distance (possible geometry gaps).",
  orphan_shape: "Shape rows not referenced by any trip in the feed.",
  duplicate_stop_sequence:
    "Repeated stop_sequence values on the same trip_id.",
  dwell_outlier:
    "Stop_times dwell time deviates beyond N MAD from the route median.",
  route_no_trips: "Routes with zero trips in the feed.",
  invalid_shape_geometry: "Shape geometry fails validity checks.",
  stop_without_trips: "Stops not referenced by any stop_time row.",
};

function formatNumber(n: number | null | undefined): string {
  if (n == null) return "—";
  return n.toLocaleString(undefined, { maximumFractionDigits: 0 });
}

function ruleLabel(ruleId: string): string {
  return RULE_LABELS[ruleId] ?? ruleId.replace(/_/g, " ");
}

function AnomalyRulesModal({
  open,
  onClose,
  rules,
}: {
  open: boolean;
  onClose: () => void;
  rules: string[];
}) {
  const [mounted, setMounted] = useState(false);

  useEffect(() => {
    setMounted(true);
  }, []);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKey);
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = prev;
    };
  }, [open, onClose]);

  if (!open || !mounted) return null;

  return createPortal(
    <div
      className="fixed inset-0 z-[2000] flex items-center justify-center bg-black/40 p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="anomaly-rules-title"
      onClick={onClose}
    >
      <div
        className="max-h-[80vh] w-full max-w-lg overflow-y-auto rounded-lg border border-surface-border bg-white p-4 shadow-lg dark:bg-surface-raised"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3 border-b border-surface-border pb-3">
          <h3
            id="anomaly-rules-title"
            className="text-sm font-semibold text-fg"
          >
            GTFS anomaly detection rules
          </h3>
          <button
            type="button"
            onClick={onClose}
            className="rounded-md border border-surface-border px-2 py-1 text-[11px] text-fg-muted hover:text-fg-soft"
          >
            Close
          </button>
        </div>
        <ul className="mt-3 space-y-3 text-sm">
          {rules.map((ruleId) => (
            <li
              key={ruleId}
              className="rounded-md border border-surface-border/60 px-3 py-2"
            >
              <p className="font-medium text-fg-secondary">{ruleLabel(ruleId)}</p>
              <p className="mt-0.5 font-mono text-[10px] text-fg-muted">{ruleId}</p>
              <p className="mt-1 text-xs text-fg-muted">
                {RULE_DESCRIPTIONS[ruleId] ??
                  "GTFS quality check run during insight pipeline scan."}
              </p>
            </li>
          ))}
        </ul>
      </div>
    </div>,
    document.body,
  );
}

function RuleCountList({ rows }: { rows: [string, number][] }) {
  if (!rows.length) return null;
  return (
    <ul className="space-y-2">
      {rows.map(([rule, count]) => (
        <li
          key={rule}
          className="flex items-center justify-between gap-3 rounded-md border border-surface-border/60 px-3 py-2 text-sm"
        >
          <span className="text-fg-secondary">{ruleLabel(rule)}</span>
          <span className="font-mono tabular-nums text-fg">{formatNumber(count)}</span>
        </li>
      ))}
    </ul>
  );
}

export function AiInsightsAnomaliesPanel({
  runId,
  scoped = false,
}: {
  runId?: string | null;
  scoped?: boolean;
}) {
  const [rulesOpen, setRulesOpen] = useState(false);

  const { data: ruleIds } = useSWR(
    rulesOpen ? "anomaly-rules" : null,
    fetchAnomalyRules,
    { revalidateOnFocus: false },
  );

  const { data: runDetail } = useSWR(
    runId ? `insight-run-detail-anomalies-${runId}` : null,
    () => fetchInsightRunDetail(runId!),
    { revalidateOnFocus: false },
  );

  const anomalySummary = runDetail?.input_snapshot?.anomaly_summary as
    | Record<string, unknown>
    | undefined;

  const totalsByRule = useMemo(() => {
    const raw = anomalySummary?.totals_by_rule;
    if (!raw || typeof raw !== "object") return [];
    return Object.entries(raw as Record<string, number>).sort(
      ([, a], [, b]) => b - a,
    );
  }, [anomalySummary]);

  const routeRules = useMemo(
    () => totalsByRule.filter(([rule]) => ROUTE_ANOMALY_RULES.has(rule)),
    [totalsByRule],
  );

  const otherRules = useMemo(
    () => totalsByRule.filter(([rule]) => !ROUTE_ANOMALY_RULES.has(rule)),
    [totalsByRule],
  );

  const totalCount = useMemo(() => {
    const grand = anomalySummary?.grand_total;
    if (grand != null && !Number.isNaN(Number(grand))) {
      return Number(grand);
    }
    return totalsByRule.reduce((sum, [, n]) => sum + n, 0);
  }, [anomalySummary, totalsByRule]);

  const routeCount = routeRules.reduce((sum, [, n]) => sum + n, 0);
  const otherCount = otherRules.reduce((sum, [, n]) => sum + n, 0);

  return (
    <section className="space-y-4 rounded-lg border border-surface-border bg-white p-4 shadow-sm dark:bg-surface-raised">
      <header className="flex flex-wrap items-start justify-between gap-3 border-b border-surface-border pb-3">
        <div>
          <h2 className="text-xs font-semibold uppercase tracking-wider text-fg-muted">
            GTFS anomalies
          </h2>
          {scoped ? (
            <p className="mt-1 text-[11px] text-amber-700 dark:text-amber-300">
              Anomalies are scanned feed-wide and are not filtered by the selected
              geography.
            </p>
          ) : null}
        </div>
        <button
          type="button"
          onClick={() => setRulesOpen(true)}
          className="rounded-md border border-surface-border bg-surface-base px-2.5 py-1 text-[11px] font-medium text-fg-muted hover:border-accent/40 hover:text-fg-soft"
          title="View detection rules"
        >
          View rules
        </button>
      </header>

      <AnomalyRulesModal
        open={rulesOpen}
        onClose={() => setRulesOpen(false)}
        rules={ruleIds ?? Object.keys(RULE_LABELS)}
      />

      {!runId ? (
        <p className="text-sm text-fg-muted">Select an insight run to view counts.</p>
      ) : totalsByRule.length === 0 ? (
        <p className="text-sm text-fg-muted">
          No anomaly counts in this run
        </p>
      ) : (
        <>
          <p className="text-sm text-fg-soft">
            Total findings:{" "}
            <span className="font-semibold tabular-nums text-fg">
              {formatNumber(totalCount)}
            </span>
          </p>

          {routeRules.length ? (
            <div>
              <p className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
                Route-related ({formatNumber(routeCount)})
              </p>
              <div className="mt-2">
                <RuleCountList rows={routeRules} />
              </div>
            </div>
          ) : null}

          {otherRules.length ? (
            <div>
              <p className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
                Other types ({formatNumber(otherCount)})
              </p>
              <div className="mt-2">
                <RuleCountList rows={otherRules} />
              </div>
            </div>
          ) : null}
        </>
      )}
    </section>
  );
}
