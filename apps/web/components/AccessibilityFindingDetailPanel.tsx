"use client";

import { formatPopulation } from "@/lib/formatMetrics";

function formatNumber(n: number | null | undefined): string {
  if (n == null) return "—";
  return n.toLocaleString(undefined, { maximumFractionDigits: 0 });
}

function formatDecimal(n: number | null | undefined, digits = 1): string {
  if (n == null) return "—";
  return n.toFixed(digits);
}

/** Jobs reachable share, scaled ×10 for display. */
function formatJobsShareScaled(fraction: number | null | undefined): string {
  if (fraction == null || Number.isNaN(fraction)) return "—";
  const pct = (fraction <= 1 ? fraction * 100 : fraction) * 10;
  const digits = pct > 0 && pct < 10 ? 2 : 1;
  return `${pct.toFixed(digits)}%`;
}

function metricNumber(
  props: Record<string, unknown>,
  key: string,
): number | null {
  const v = props[key];
  const n = typeof v === "number" ? v : Number(v);
  return Number.isFinite(n) ? n : null;
}

function getConnectivityTips(props: Record<string, unknown>): string[] {
  const tips: string[] = [];
  const connectivity = metricNumber(props, "connectivity_score");
  const transitMin = metricNumber(props, "transit_travel_time_min");
  const walkingMin = metricNumber(props, "walking_travel_time_min");
  const jobsShare = metricNumber(props, "jobs_reachable_share");
  const medianMin = metricNumber(props, "median_travel_time_min");

  if (transitMin === 0) {
    tips.push("No transit coverage — introduce at least one route stop within 800 m.");
  } else if (transitMin != null && transitMin > 45) {
    tips.push(`Transit time ${transitMin.toFixed(0)} min — add a direct connection to the nearest hub to cut travel under 30 min.`);
  }
  if (walkingMin != null && walkingMin > 15) {
    tips.push(`Walking to stop takes ${walkingMin.toFixed(0)} min — place a stop within 400 m to meet the 10 min walk standard.`);
  }
  if (connectivity != null && connectivity < 30) {
    tips.push("Connectivity < 30 — focus on first-mile connections: bike lanes or feeder shuttles to the nearest corridor.");
  } else if (connectivity != null && connectivity < 60) {
    tips.push("Connectivity 30–60 — adding off-peak or weekend service on existing routes can raise this score significantly.");
  }
  if (jobsShare != null && jobsShare * 100 < 5) {
    tips.push("< 5% of regional jobs reachable — an express route to a major employment center would expand economic access.");
  }
  if (medianMin != null && medianMin > 50) {
    tips.push(`Median trip ${medianMin.toFixed(0)} min — schedule optimization or reduced transfer wait times could cut this by 20–30%.`);
  }
  return tips;
}

function DetailItem({
  label,
  value,
  mono,
}: {
  label: string;
  value: string;
  mono?: boolean;
}) {
  return (
    <div className="rounded-md border border-surface-border bg-surface-input px-3 py-2">
      <dt className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
        {label}
      </dt>
      <dd
        className={`mt-0.5 text-sm text-fg-secondary ${mono ? "font-mono tabular-nums" : ""}`}
      >
        {value}
      </dd>
    </div>
  );
}

export function AccessibilityFindingDetailPanel({
  properties,
  countyFips,
  onClear,
}: {
  properties: Record<string, unknown> | null;
  countyFips?: string | null;
  onClear?: () => void;
}) {
  if (!properties) {
    return null;
  }

  const geoid = String(properties.geoid ?? "—");
  const geoType = String(properties.geo_type ?? "—");
  const derivedCountyFips = countyFips ?? (geoid.length >= 11 ? geoid.slice(0, 5) : null);
  const population = metricNumber(properties, "population");
  const jobsReachable = metricNumber(properties, "jobs_reachable");
  const jobsShare = metricNumber(properties, "jobs_reachable_share");
  const medianMin = metricNumber(properties, "median_travel_time_min");
  const transitMin = metricNumber(properties, "transit_travel_time_min");
  const walkingMin = metricNumber(properties, "walking_travel_time_min");

  // has_transit_service lives inside the metrics JSONB blob; fall back to the
  // old sentinel (transitMin === 0) for findings produced before this column existed.
  const metricsData = properties.metrics as Record<string, unknown> | undefined;
  const hasTransitInMetrics = metricsData?.has_transit_service;
  const hasTransitFlag =
    typeof hasTransitInMetrics === "boolean" ? hasTransitInMetrics :
    typeof properties.has_transit_service === "boolean" ? (properties.has_transit_service as boolean) :
    undefined;
  const noTransit =
    hasTransitFlag === false || (hasTransitFlag === undefined && transitMin === 0);

  return (
    <div className="rounded-md border border-surface-border bg-white p-3 dark:bg-surface-raised">
      <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
        <div>
          <p className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
            Selected origin
          </p>
          <p className="font-mono text-sm font-semibold text-fg">{geoid}</p>
          <p className="text-[11px] capitalize text-fg-muted">{geoType}</p>
          {derivedCountyFips ? (
            <p className="text-[11px] text-fg-muted">
              County <span className="font-mono">{derivedCountyFips}</span>
            </p>
          ) : null}
        </div>
        {onClear ? (
          <button
            type="button"
            onClick={onClear}
            className="rounded-md border border-surface-border px-2 py-1 text-[11px] text-fg-muted hover:border-accent/40 hover:text-fg-soft"
          >
            Clear
          </button>
        ) : null}
      </div>
      <dl className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
        <DetailItem label="Total Population" value={formatPopulation(population)} mono />
        {geoType !== "state" ? (
          <>
            <DetailItem
              label="Jobs reachable"
              value={noTransit ? "—" : formatNumber(jobsReachable)}
              mono
            />
            <DetailItem
              label="Jobs reachable share"
              value={noTransit ? "—" : formatJobsShareScaled(jobsShare)}
              mono
            />
            <DetailItem
              label="Median travel time"
              value={
                noTransit
                  ? "no transit time"
                  : medianMin != null
                    ? `${formatDecimal(medianMin, 1)} min`
                    : "—"
              }
              mono
            />
            <DetailItem
              label="Transit travel time"
              value={
                noTransit
                  ? "no transit time"
                  : transitMin != null && transitMin > 0
                    ? `${formatDecimal(transitMin, 1)} min`
                    : "—"
              }
              mono
            />
            <DetailItem
              label="Walking travel time"
              value={walkingMin != null ? `${formatDecimal(walkingMin, 1)} min` : "—"}
              mono
            />
          </>
        ) : null}
      </dl>
    </div>
  );
}
