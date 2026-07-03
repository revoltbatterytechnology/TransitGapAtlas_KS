"use client";

import { useMemo } from "react";
import useSWR from "swr";
import {
  API_BASE_URL,
  fetchAnomalies,
  fetchEmploymentSummary,
  fetchGapAnalysisSummary,
  fetchInsightRunDetail,
  fetchPlacesInfo,
  swrFetcher,
  type Insight,
} from "@/lib/api";
import { useStateScope } from "@/lib/useStateScope";

function severityClass(severity: string): string {
  if (severity === "error") return "bg-rose-500/15 text-rose-700 dark:text-rose-300";
  if (severity === "warn") return "bg-amber-500/15 text-amber-800 dark:text-amber-300";
  return "bg-surface-border text-fg-subtle";
}

function formatNumber(n: number | null | undefined): string {
  if (n == null) return "—";
  return n.toLocaleString(undefined, { maximumFractionDigits: 0 });
}

function formatDecimal(n: number | null | undefined, digits = 3): string {
  if (n == null) return "—";
  return n.toFixed(digits);
}

function formatPctFraction(n: number | null | undefined): string {
  if (n == null) return "—";
  const pct = n <= 1 ? n * 100 : n;
  return `${pct.toFixed(1)}%`;
}

function StatCard({
  label,
  value,
  hint,
}: {
  label: string;
  value: string;
  hint?: string;
}) {
  return (
    <div className="rounded-md border border-surface-border bg-surface-base/40 px-3 py-2">
      <p className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
        {label}
      </p>
      <p className="mt-0.5 text-sm font-semibold tabular-nums text-fg">{value}</p>
      {hint ? <p className="mt-0.5 text-[10px] text-fg-muted">{hint}</p> : null}
    </div>
  );
}

export function AiInsightsDataPanel({
  runId,
  analysisRunId,
}: {
  runId?: string | null;
  analysisRunId?: string | null;
}) {
  const { fips: stateFips } = useStateScope();

  const { data: runDetail } = useSWR(
    runId ? `insight-run-detail-${runId}` : null,
    () => fetchInsightRunDetail(runId!),
    { revalidateOnFocus: false },
  );

  const { data: placesInfo } = useSWR(
    stateFips ? `places-info-${stateFips}` : null,
    () => fetchPlacesInfo(stateFips!),
    { revalidateOnFocus: false },
  );

  const { data: employment } = useSWR(
    stateFips ? `employment-summary-${stateFips}` : null,
    () => fetchEmploymentSummary(stateFips!),
    { revalidateOnFocus: false },
  );

  const effectiveGapId = analysisRunId ?? runDetail?.analysis_run_id ?? null;

  const { data: gapSummary } = useSWR(
    effectiveGapId ? `gap-summary-${effectiveGapId}` : null,
    () => fetchGapAnalysisSummary(effectiveGapId!),
    { revalidateOnFocus: false },
  );

  const { data: anomalies } = useSWR(
    stateFips ? `anomalies-${stateFips}` : null,
    () => fetchAnomalies({ stateFips: stateFips!, limit: 25 }),
    { refreshInterval: 60_000 },
  );

  const { data: ai2Insights } = useSWR<Insight[]>(
    runId
      ? `${API_BASE_URL}/insights?limit=10&llm_run_id=${encodeURIComponent(runId)}`
      : null,
    swrFetcher,
    { revalidateOnFocus: false },
  );

  const anomalyInsight = useMemo(
    () =>
      (ai2Insights ?? []).find(
        (row) =>
          (row.citations as { module?: string } | undefined)?.module === "ai2",
      ) ?? null,
    [ai2Insights],
  );

  const anomalySummary = runDetail?.input_snapshot?.anomaly_summary as
    | Record<string, unknown>
    | undefined;

  const topHealthCounties = useMemo(() => {
    return [...(gapSummary?.counties ?? [])]
      .filter((c) => c.average_health_burden != null)
      .sort(
        (a, b) =>
          (b.average_health_burden ?? 0) - (a.average_health_burden ?? 0),
      )
      .slice(0, 5);
  }, [gapSummary?.counties]);

  const topJobsCounties = useMemo(() => {
    return [...(gapSummary?.counties ?? [])]
      .filter((c) => c.average_jobs_reachable_share != null)
      .sort(
        (a, b) =>
          (b.average_jobs_reachable_share ?? 0) -
          (a.average_jobs_reachable_share ?? 0),
      )
      .slice(0, 5);
  }, [gapSummary?.counties]);

  return (
    <div className="space-y-4 rounded-lg border border-surface-border bg-white p-4 shadow-sm dark:bg-surface-raised">
      <header className="border-b border-surface-border pb-3">
        <h2 className="text-xs font-semibold uppercase tracking-wider text-fg-muted">
          Anomalies, CDC PLACES & LEHD
        </h2>
        <p className="mt-1 text-xs text-fg-muted">
          GTFS anomaly scan results plus health and employment context for the
          linked gap analysis run.
        </p>
      </header>

      <div className="space-y-4">
          <div>
            <h3 className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
              GTFS anomalies
            </h3>
            {anomalySummary?.grand_total != null ? (
              <p className="mt-1 text-sm text-fg-soft">
                Insight run scan:{" "}
                <span className="font-semibold tabular-nums text-fg">
                  {formatNumber(Number(anomalySummary.grand_total))}
                </span>{" "}
                findings
              </p>
            ) : null}
            {anomalyInsight ? (
              <p className="mt-2 whitespace-pre-line text-sm text-fg-subtle">
                {anomalyInsight.body}
              </p>
            ) : null}
            {!anomalies?.length ? (
              <p className="mt-2 text-sm text-fg-muted">
                No anomalies loaded for this state. Run a scan from Settings →
                Agencies.
              </p>
            ) : (
              <ul className="mt-2 max-h-40 space-y-1 overflow-y-auto text-xs">
                {anomalies.slice(0, 8).map((row) => (
                  <li
                    key={row.id}
                    className="flex items-center justify-between gap-2 rounded border border-surface-border/60 px-2 py-1"
                  >
                    <span className="font-mono text-fg-soft">{row.rule}</span>
                    <span
                      className={`rounded-full px-1.5 py-0.5 text-[9px] uppercase ${severityClass(row.severity)}`}
                    >
                      {row.severity}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="grid gap-2 sm:grid-cols-2">
            <StatCard
              label="CDC PLACES tracts"
              value={formatNumber(placesInfo?.tract_count)}
              hint={
                placesInfo?.latest_release_year
                  ? `Release ${placesInfo.latest_release_year} · ${formatNumber(placesInfo.indicator_count)} indicators`
                  : "Run PLACES ingest in Settings"
              }
            />
            <StatCard
              label="LEHD jobs (state)"
              value={formatNumber(employment?.total_jobs)}
              hint={
                employment?.latest_vintage
                  ? `Vintage ${employment.latest_vintage} · ${formatNumber(employment.rows)} workplaces`
                  : "Run LEHD ingest in Settings"
              }
            />
          </div>

          {topHealthCounties.length ? (
            <div>
              <h3 className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
                Highest health burden (counties)
              </h3>
              <ul className="mt-2 space-y-1 text-xs">
                {topHealthCounties.map((c) => (
                  <li
                    key={c.county_fips}
                    className="flex justify-between gap-2 font-mono text-fg-soft"
                  >
                    <span>{c.county_name ?? c.county_fips}</span>
                    <span>{formatDecimal(c.average_health_burden)}</span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          {topJobsCounties.length ? (
            <div>
              <h3 className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
                Highest jobs reachable share (counties)
              </h3>
              <ul className="mt-2 space-y-1 text-xs">
                {topJobsCounties.map((c) => (
                  <li
                    key={c.county_fips}
                    className="flex justify-between gap-2 font-mono text-fg-soft"
                  >
                    <span>{c.county_name ?? c.county_fips}</span>
                    <span>
                      {formatPctFraction(c.average_jobs_reachable_share)}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
      </div>
    </div>
  );
}
