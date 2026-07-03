"use client";

import { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import useSWR from "swr";
import {
  fetchAccessibilityGeojson,
  fetchInsightRunScores,
  fetchRankingsGeojson,
  insightRunsApiUrl,
  type InsightRunScores,
  type InsightRunSummary,
  type ScoreSet,
} from "@/lib/api";
import { useStateScope } from "@/lib/useStateScope";

const fetcher = (url: string) => fetch(url).then((r) => r.json());

const SCORE_TILES: Array<{ key: keyof ScoreSet; label: string }> = [
  { key: "connectivity_score", label: "Connectivity" },
  { key: "need_score", label: "Need / Demand" },
  { key: "equity_score", label: "Equity" },
  { key: "frequency_score", label: "Frequency" },
  { key: "transit_travel_time_score", label: "Transit Travel Time" },
  { key: "transit_connectivity_score", label: "Accessibility" },
];

const KPI_DEFINITIONS: Array<{
  key: keyof ScoreSet;
  label: string;
  definition: string;
  formula: string;
  methodology: string;
  dataSource: string;
}> = [
  {
    key: "connectivity_score",
    label: "Connectivity",
    definition: "Transit connectivity from two factors only: stop coverage (population near a stop) and route availability (how many routes serve the area).",
    formula: "0.5 × stop_coverage × 100 + 0.5 × route_availability",
    methodology: "County/state use separate aggregate components: stop_coverage = SUM(population within 500 m of a stop) ÷ SUM(population); route_availability = SUM(routes_serving_tract_count) normalized 0–100 by a per-level cap. A tract blends its own coverage_500m_pct and route count. POI-neighborhood travel-time heuristics are no longer used for this score.",
    dataSource: "tract_metrics (coverage_500m_pct, routes_serving_tract_count, population_within_500m_count), GTFS routes/stops",
  },
  {
    key: "need_score",
    label: "Need / Demand",
    definition: "Population-weighted measure of socioeconomic transit need, blended with transportation access deficit.",
    formula: "100 × (0.3 × socioeconomic_need + 0.7 × access_deficit) where access_deficit = 1 − weighted_jobs_reachable_share",
    methodology: "Socioeconomic need uses ACS 5-year composite need index (mobility need + CDC PLACES health burden). Access deficit is derived from the r5py accessibility run if available, else from connectivity score. Tracts with no GTFS service force access_deficit to its maximum (1.0); a tract that DOES have GTFS service is capped below 50% (score × 0.5) since existing transit already meets part of the demand. The cap is applied per tract; county and state need is the population-weighted aggregation of the individual tract need scores (cap included), not a re-run of the formula on aggregate inputs.",
    dataSource: "ACS 5-year (census_indicators), CDC PLACES (health_indicators), accessibility_findings",
  },
  {
    key: "equity_score",
    label: "Equity",
    definition: "Measures how equally transit access is distributed between high-need and low-need tracts within a county (or statewide).",
    formula: "100 × (1 − |high_need_access − low_need_access| ÷ max(high_need_access, low_need_access, 0.01))",
    methodology: "Tracts in the county are split at the median need score into high-need (≥ median) and low-need (< median) halves. Population-weighted mean accessibility is computed for each half and compared as a relative disparity. Tracts have no equity of their own: at tract scope the lowest of County or State equity is shown (each divided by 5 when the tract has no transit service, since equal access to a non-existent network is not meaningful).",
    dataSource: "tract_metrics (need, accessibility), accessibility_findings, census_indicators",
  },
  {
    key: "frequency_score",
    label: "Frequency",
    definition: "GTFS schedule-based service frequency, aggregated bottom-up from stops to tracts to counties. NULL when a tract has no stops.",
    formula: "NULL if no stops; 10 if ≤ 2 weekday departures; else headway score (10 min→100, 120 min→0)",
    methodology: "A tract with no GTFS stops is NULL (no data, not zero). A tract with 1–2 weekday AM-peak departures gets a floor score of 10. Otherwise the population-weighted median AM-peak (6–9am) headway maps to a 0–100 score. County & state: population-weighted average over tracts with a non-null, positive frequency score only (null and zero tracts are excluded from the aggregate). At tract scope the tract value is shown with the parent County value as a subtitle; when the tract is NULL the County (then State) value is shown with a fallback badge.",
    dataSource: "GTFS stop_times, trips, calendar; tract_metrics (stops_in_tract_count, weekday_trip_departures_count)",
  },
  {
    key: "transit_travel_time_score",
    label: "Transit Travel Time",
    definition: "Percentage of all tracts where the transit travel time is within the budget. Tracts with no transit route contribute 0 to the numerator (penalising gaps in transit coverage).",
    formula: "100 × (tracts with 0 < transit_travel_time_min ≤ budget) ÷ total tracts",
    methodology: "Uses r5py accessibility run transit_travel_time_min per tract. A value of 0 means no transit route is available for that tract. Heuristic fallback uses walk→nearest GTFS stop→straight-line transit→walk estimates. Score reflects both travel speed and coverage gaps.",
    dataSource: "accessibility_findings.transit_travel_time_min (r5), or heuristic tract transit times",
  },
  {
    key: "walking_travel_time_score",
    label: "Walking Travel Time",
    definition: "Percentage of tracts where the straight-line walking time to destinations is within the budget. Always computed regardless of transit availability.",
    formula: "100 × (tracts with walking_travel_time_min ≤ budget) ÷ total tracts",
    methodology: "Walking time is the haversine distance from tract centroid to each destination divided by 4.5 km/h walk speed, then the per-tract median is taken. Computed fully independently from the transit calculation.",
    dataSource: "accessibility_findings.walking_travel_time_min (r5), or haversine walking estimates per tract",
  },
  {
    key: "accessibility_score",
    label: "Accessibility",
    definition: "Population-weighted mean POI reachability from the r5 accessibility run (connectivity_score per tract).",
    formula: "SUM(population × connectivity_score) ÷ SUM(population); null tracts count as 0",
    methodology: "Each tract's connectivity_score reflects how many destination POI categories are reachable within the travel budget. Aggregates all tracts in scope; null scores are treated as zero.",
    dataSource: "accessibility_findings.connectivity_score (r5)",
  },
  {
    key: "transit_connectivity_score",
    label: "Transit Connectivity",
    definition: "Share of county POI destinations reachable by transit within 60 minutes from each tract origin.",
    formula: "100 × (POIs reachable within 60 min ÷ total POIs in county)",
    methodology: "Uses r5py travel-time matrix results. Total POIs are all ingested destinations in the same county. Reachable POIs have transit travel time ≤ 60 min. Tracts with no transit service (transit_travel_time_min = 0) score 0. County and state scores are population-weighted averages over all tracts; null tract scores count as 0.",
    dataSource: "accessibility_findings (r5), destinations table",
  },
];

function scoreClass(score: number | null | undefined): string {
  if (score == null) return "text-fg-muted";
  if (score < 30) return "text-rose-700 dark:text-rose-400";
  if (score < 60) return "text-amber-800 dark:text-amber-300";
  return "text-emerald-600 dark:text-emerald-400";
}

function scoreLabel(value: number | null | undefined): string {
  if (value == null) return "00.0";
  return value.toFixed(2);
}

function KpiDetailsModal({ open, onClose }: { open: boolean; onClose: () => void }) {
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
      onClick={onClose}
    >
      <div
        className="max-h-[85vh] w-full max-w-2xl overflow-y-auto rounded-2xl border border-surface-border bg-white shadow-2xl dark:bg-surface-raised"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="sticky top-0 flex items-center justify-between border-b border-surface-border bg-white px-6 py-4 dark:bg-surface-raised">
          <h2 className="text-base font-semibold text-fg-display">KPI Definitions</h2>
          <button
            type="button"
            onClick={onClose}
            className="rounded-md px-2 py-1 text-xs text-fg-muted hover:bg-surface-border hover:text-fg-default"
          >
            ✕ Close
          </button>
        </div>
        <div className="divide-y divide-surface-border">
          {KPI_DEFINITIONS.map((kpi) => (
            <div key={kpi.key} className="px-6 py-5">
              <h3 className="mb-3 text-sm font-semibold text-fg">{kpi.label}</h3>
              <dl className="space-y-2 text-xs">
                <div>
                  <dt className="font-semibold uppercase tracking-wide text-fg-muted">Definition</dt>
                  <dd className="mt-0.5 text-fg-secondary">{kpi.definition}</dd>
                </div>
                <div>
                  <dt className="font-semibold uppercase tracking-wide text-fg-muted">Formula</dt>
                  <dd className="mt-0.5 font-mono text-fg-secondary">{kpi.formula}</dd>
                </div>
                <div>
                  <dt className="font-semibold uppercase tracking-wide text-fg-muted">Methodology</dt>
                  <dd className="mt-0.5 text-fg-secondary">{kpi.methodology}</dd>
                </div>
                <div>
                  <dt className="font-semibold uppercase tracking-wide text-fg-muted">Data Sources</dt>
                  <dd className="mt-0.5 text-fg-secondary">{kpi.dataSource}</dd>
                </div>
              </dl>
            </div>
          ))}
        </div>
      </div>
    </div>,
    document.body,
  );
}

export function KpiScorecard({
  runId,
  countyFips,
  tractGeoid,
  accessibilityRunId,
}: {
  runId?: string | null;
  countyFips?: string | null;
  tractGeoid?: string | null;
  accessibilityRunId?: string | null;
}) {
  const { fips: stateFips, state } = useStateScope();
  const runsUrl = insightRunsApiUrl(10, stateFips);
  const [showDetails, setShowDetails] = useState(false);
  const { data: runs } = useSWR<InsightRunSummary[]>(
    runId ? null : runsUrl,
    fetcher,
    { refreshInterval: 15_000 },
  );

  const fallbackRunId = useMemo(() => {
    if (!runs) return null;
    const succeeded = runs.find((r) => r.status === "succeeded");
    return succeeded?.id ?? runs[0]?.id ?? null;
  }, [runs]);

  const effectiveRunId = runId ?? fallbackRunId;

  const scopeKey = `${countyFips ?? ""}|${tractGeoid ?? ""}`;
  const { data: scoresResp, error } = useSWR<InsightRunScores>(
    effectiveRunId ? ["kpi-scores", effectiveRunId, scopeKey] : null,
    () =>
      fetchInsightRunScores(effectiveRunId as string, {
        countyFips: countyFips ?? undefined,
        tractGeoid: tractGeoid ?? undefined,
      }),
    { refreshInterval: 15_000 },
  );

  const accTractKey = accessibilityRunId && tractGeoid
    ? `kpi-acc-tract-${accessibilityRunId}-${tractGeoid}`
    : null;
  const { data: accessibilityTractProps } = useSWR<Record<string, unknown> | null>(
    accTractKey,
    async () => {
      const county = tractGeoid!.slice(0, 5);
      const data = await fetchAccessibilityGeojson(accessibilityRunId!, {
        layer: "findings",
        countyFips: county,
      });
      const feat = data.features.find(
        (f) => String((f.properties as Record<string, unknown>)?.geoid ?? "") === tractGeoid,
      );
      return (feat?.properties as Record<string, unknown>) ?? null;
    },
    { revalidateOnFocus: false },
  );

  const accCountyKey = accessibilityRunId && countyFips && !tractGeoid && stateFips
    ? `kpi-acc-county-${accessibilityRunId}-${countyFips}`
    : null;
  const { data: accessibilityCountyProps } = useSWR<Record<string, unknown> | null>(
    accCountyKey,
    async () => {
      const data = await fetchRankingsGeojson({
        accessibilityRunId: accessibilityRunId!,
        stateFips: stateFips!,
        metric: "transit_connectivity_score",
      });
      const feat = data.features.find(
        (f) => String((f.properties as Record<string, unknown>)?.county_fips ?? "") === countyFips,
      );
      return (feat?.properties as Record<string, unknown>) ?? null;
    },
    { revalidateOnFocus: false },
  );

  const accProps = accessibilityTractProps ?? accessibilityCountyProps ?? null;

  const scores = scoresResp?.scores;
  const scope = scoresResp?.scope;
  const isScoped = scoresResp?.is_scoped ?? false;
  const scopeLevel = scoresResp?.scope_level;
  const displayValues = scoresResp?.display_values ?? {};
  const fallbackDims = scoresResp?.fallback_dims ?? {};
  const scopedDims = scoresResp?.scoped_dims ?? [];
  const hasGtfsService = scoresResp?.has_gtfs_service ?? true;

  if (error) {
    return <p className="text-sm text-rose-700 p-5 dark:text-rose-400">Failed to load KPI snapshot.</p>;
  }
  if (!effectiveRunId) {
    return (
      <p className="text-sm text-fg-muted p-5">
        No insight runs yet. Trigger one with{" "}
        <span className="rounded bg-surface-border px-1 font-mono text-[11px]">Regenerate insights</span>.
      </p>
    );
  }
  if (!scores) {
    return (
      <p className="text-sm text-fg-muted p-5">
        Run <span className="font-mono">{effectiveRunId.slice(0, 8)}…</span> has no KPI snapshot yet ({scoresResp?.status ?? "pending"}).
      </p>
    );
  }

  const statewideLabel = state?.name ? `Statewide ${state.name}` : "Statewide";
  const scopeLabel = isScoped
    ? scopeLevel === "tract"
      ? `Tract ${tractGeoid ?? scoresResp?.geo_scope?.tract_geoid ?? ""}`
      : `County ${countyFips ?? scoresResp?.geo_scope?.county_fips ?? ""}`
    : scope?.study_area?.city_label ??
      (scope?.study_area?.center_lat != null
        ? `${scope.study_area.center_lat.toFixed(3)}, ${scope.study_area.center_lon?.toFixed(3)}`
        : statewideLabel);

  const transitDetails = (scores.details?.transit_travel_time ?? scores.details?.travel_time) as Record<string, unknown> | undefined;
  const walkingDetails = scores.details?.walking_travel_time as Record<string, unknown> | undefined;

  const accHasTransit =
    accProps && typeof accProps.has_transit_service === "boolean"
      ? (accProps.has_transit_service as boolean)
      : undefined;
  const accTransitMin =
    accProps && typeof accProps.transit_travel_time_min === "number"
      ? (accProps.transit_travel_time_min as number)
      : undefined;
  const transitNoService =
    hasGtfsService === false ||
    accHasTransit === false ||
    (accHasTransit === undefined && accTransitMin === 0);
  const transitActualMin =
    accTransitMin != null && accTransitMin > 0
      ? accTransitMin
      : (transitDetails?.actual_median_minutes as number | undefined);
  const budget =
    (transitDetails?.budget_minutes as number | undefined) ??
    (scores.details?.reachability_minutes as number | undefined);

  const tileBadge = (key: string): string | null => {
    if (!isScoped) {
      if (key === "transit_connectivity_score") return "State";
      return null;
    }
    if (scopedDims.includes(key)) {
      return scopeLevel === "tract" ? "Tract" : "County";
    }
    return "State fallback";
  };

  return (
    <>
      <KpiDetailsModal open={showDetails} onClose={() => setShowDetails(false)} />

      <div className="space-y-5 rounded-lg border border-surface-border bg-surface-raised p-5">
        <header className="flex flex-wrap items-baseline justify-between gap-3 border-b border-surface-border pb-3">
          <div>
            <h2 className="text-xs font-semibold uppercase tracking-wider text-fg-muted">
              KPI snapshot
            </h2>
            <p className="mt-1 text-sm text-fg-secondary">
              {scopeLabel}
            </p>
          </div>
          <div className="flex items-center gap-3">
            <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-fg-muted">
              <span>
                Run:{" "}
                <span className="font-mono text-fg-soft">{effectiveRunId.slice(0, 8)}</span>
              </span>
            </div>
            <button
              type="button"
              onClick={() => setShowDetails(true)}
              className="rounded-md border border-surface-border bg-white px-2.5 py-1 text-[11px] font-medium text-fg-secondary shadow-sm hover:border-accent/40 hover:text-fg-default dark:bg-surface-base"
            >
              Details
            </button>
          </div>
        </header>

        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {SCORE_TILES.map((tile) => {
            const isAccessibilityTile = tile.key === "transit_connectivity_score";
            const scoreKey: keyof ScoreSet = tile.key;
            const rawValue = scores[scoreKey];
            const rawNumeric = typeof rawValue === "number" ? rawValue : null;
            const numeric = (() => {
              if (isAccessibilityTile && isScoped && accProps) {
                const tcs = accProps.transit_connectivity_score;
                if (typeof tcs === "number") return tcs;
              }
              if (rawNumeric != null) return rawNumeric;
              if (!accProps) return rawNumeric;
              if (tile.key === "connectivity_score") {
                const v = accProps.connectivity_score;
                return typeof v === "number" ? v : rawNumeric;
              }
              if (isAccessibilityTile) {
                const tcs = accProps.transit_connectivity_score as number | undefined;
                if (tcs != null) return tcs;
              }
              if (tile.key === "need_score") {
                const needIndex = accProps.population_need_index as number | undefined;
                const jobs = accProps.jobs_reachable_share as number | undefined;
                if (needIndex != null || jobs != null) {
                  const socioeconomic = needIndex ?? 0;
                  const accessDeficit =
                    jobs == null ? 0 : Math.max(0, 1 - (jobs <= 1 ? jobs : jobs / 100));
                  const computed = 100 * (0.3 * socioeconomic + 0.7 * accessDeficit);
                  return computed > 0 ? computed : 25;
                }
              }
              return rawNumeric;
            })();

            const isFreqOrEquity =
              tile.key === "frequency_score" || tile.key === "equity_score";
            const dv = displayValues[tile.key as string];
            const fb = fallbackDims[tile.key as string];
            const noTransitDim =
              dv?.no_transit === true || fb?.no_transit === true;
            let levelValue: number | null = null;
            let countySubtitle: number | null = null;
            let dimBadge: string | null = null;
            if (isFreqOrEquity && isScoped && dv) {
              levelValue = dv.primary ?? null;
              if (levelValue == null && fb) {
                levelValue = fb.value;
              }
              if (
                dv.county != null &&
                dv.primary_level !== "county" &&
                (fb?.level ?? null) !== "county"
              ) {
                countySubtitle = dv.county;
              }
              const lvl =
                (dv.primary != null ? dv.primary_level : fb?.level) ?? null;
              if (noTransitDim && tile.key === "equity_score") {
                dimBadge = "County · no transit ÷5";
              } else if (lvl === "tract") {
                dimBadge = "Tract";
              } else if (lvl === "county") {
                dimBadge = "County fallback";
              } else if (lvl === "state") {
                dimBadge = "State fallback";
              }
            }
            const freqNoTransit =
              tile.key === "frequency_score" &&
              noTransitDim &&
              (levelValue == null || levelValue === 0);

            return (
              <div
                key={tile.key}
                className="min-w-0 rounded-lg border border-surface-border bg-surface-base/60 px-4 py-3 dark:bg-surface-base/30"
              >
                <p className="flex min-w-0 flex-wrap items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
                  <span className="break-words">{tile.label}</span>
                  {(() => {
                    const badge =
                      isFreqOrEquity ? dimBadge : tileBadge(tile.key as string);
                    if (!badge) return null;
                    return (
                      <span className="rounded bg-surface-border/70 px-1 py-0.5 text-[8px] font-medium normal-case tracking-normal text-fg-dim">
                        {badge}
                      </span>
                    );
                  })()}
                </p>
                {isFreqOrEquity && isScoped && dv ? (
                  freqNoTransit ? (
                    <div className="mt-1 font-mono tabular-nums">
                      <p className={`text-2xl tabular-nums ${scoreClass(0)}`}>
                        0.00<span className="ml-1 text-base text-fg-muted">%</span>
                      </p>
                      <p className="mt-0.5 text-[10px] text-fg-muted">
                        no transit in this tract
                      </p>
                    </div>
                  ) : (
                    <>
                      <p className={`mt-1 font-mono text-2xl tabular-nums ${scoreClass(levelValue)}`}>
                        {scoreLabel(levelValue)}
                        {levelValue != null ? <span className="ml-1 text-base text-fg-muted">%</span> : null}
                      </p>
                      {countySubtitle != null ? (
                        <p className="mt-0.5 text-[10px] text-fg-dim">
                          County {countySubtitle.toFixed(1)}%
                        </p>
                      ) : null}
                    </>
                  )
                ) : tile.key === "transit_travel_time_score" && transitNoService ? (
                  <div className="mt-1 font-mono tabular-nums">
                    <p className="text-2xl text-rose-600 dark:text-rose-400">no transit</p>
                    <p className="mt-0.5 text-[10px] text-fg-muted">
                      no GTFS stops or routes serve this area
                    </p>
                  </div>
                ) : tile.key === "transit_travel_time_score" && transitActualMin != null && budget != null ? (
                  (() => {
                    const actual = Number(transitActualMin);
                    const underBudget = actual <= budget;
                    const op = underBudget ? "<" : ">";
                    return (
                      <div className="mt-1 font-mono tabular-nums">
                        <p className="text-2xl text-fg-secondary">
                          <span className={underBudget ? "text-emerald-600 dark:text-emerald-400" : "text-rose-600 dark:text-rose-400"}>
                            {actual.toFixed(0)} min
                          </span>
                          <span className="mx-1 text-lg text-fg-muted">{op}</span>
                          <span className="text-fg-secondary">{String(budget)} min</span>
                        </p>
                        <p className="mt-0.5 flex gap-1 text-[10px] text-fg-muted">
                          <span>avg median travel time</span>
                          <span className="mx-0.5">{op}</span>
                          <span>budget time</span>
                        </p>
                      </div>
                    );
                  })()
                ) : tile.key === "walking_travel_time_score" && walkingDetails?.actual_median_minutes != null && budget != null ? (
                  <div className="mt-1 font-mono tabular-nums">
                    <p className="text-2xl text-fg-secondary">
                      <span className={walkingDetails.meets_budget ? "text-emerald-600 dark:text-emerald-400" : "text-rose-600 dark:text-rose-400"}>
                        {Number(walkingDetails.actual_median_minutes).toFixed(0)} min
                      </span>
                      <span className="mx-1 text-lg text-fg-muted">&lt;</span>
                      <span className="text-fg-secondary">{String(budget)} min</span>
                    </p>
                    <p className="mt-0.5 flex gap-1 text-[10px] text-fg-muted">
                      <span>avg median travel time</span>
                      <span className="mx-0.5">&lt;</span>
                      <span>budget time</span>
                    </p>
                  </div>
                ) : (
                  <>
                    <p className={`mt-1 font-mono text-2xl tabular-nums ${scoreClass(numeric)}`}>
                      {scoreLabel(numeric)}
                      {numeric != null ? <span className="ml-1 text-base text-fg-muted">%</span> : null}
                    </p>
                  </>
                )}
              </div>
            );
          })}
        </div>
      </div>
    </>
  );
}
