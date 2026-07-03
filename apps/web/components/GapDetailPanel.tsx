"use client";

import { useEffect, useState } from "react";
import useSWR from "swr";
import {
  DemographicsCategoriesPanel,
  demographicsFromCounty,
  demographicsFromGeography,
} from "@/components/DemographicsCategoriesPanel";
import {
  fetchCountyDemographics,
  fetchCountyInsights,
  fetchGeographyDemographics,
} from "@/lib/api";
import { formatNearestStopDistance } from "@/lib/formatNearestStop";
import {
  formatHighMobilityNeed,
  underservedLabel,
  formatPopulation,
} from "@/lib/formatMetrics";

const INSIGHT_SELECTED_RUN_KEY = "ks-transit.insight-selected-run.v1";

function readStoredInsightRunId(): string | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(INSIGHT_SELECTED_RUN_KEY);
    return raw?.trim() || null;
  } catch {
    return null;
  }
}

const SEVERITY_STYLES: Record<string, string> = {
  high: "bg-rose-500/20 text-rose-700 dark:text-rose-300 ring-rose-500/30",
  medium: "bg-amber-500/20 text-amber-800 dark:text-amber-300 ring-amber-500/30",
  low: "bg-emerald-500/20 text-emerald-800 dark:text-emerald-300 ring-emerald-500/30",
  covered: "bg-slate-500/20 text-slate-700 dark:text-slate-300 ring-slate-500/30",
};

const TABS = ["Gap", "Demographics"] as const;
type TabId = (typeof TABS)[number];

type GapMetrics = Record<string, unknown> | undefined;

function formatNumber(n: number | null | undefined): string {
  if (n == null) return "—";
  return n.toLocaleString(undefined, { maximumFractionDigits: 0 });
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
      <dd className={`mt-0.5 text-sm text-fg ${mono ? "font-mono tabular-nums" : ""}`}>
        {value}
      </dd>
    </div>
  );
}

export function GapDetailPanel({
  properties,
  geographyLabel,
  demographicsVintage,
  censusGeoType,
  stateFips,
  onClear,
}: {
  properties: Record<string, unknown> | null;
  geographyLabel: string;
  demographicsVintage?: number | null;
  censusGeoType?: "tract" | "block group" | null;
  stateFips?: string;
  onClear?: () => void;
}) {
  const metrics = properties?.metrics as GapMetrics | undefined;
  const geoid =
    (typeof properties?.geoid === "string" ? properties.geoid : null) ??
    (metrics && typeof metrics.geoid === "string" ? metrics.geoid : null);
  const countyFips =
    (typeof properties?.county_fips === "string"
      ? properties.county_fips
      : null) ??
    (metrics && typeof metrics.county_fips === "string"
      ? metrics.county_fips
      : null);
  const countyNameProp =
    typeof properties?.county_name === "string" ? properties.county_name : null;
  const gapCount =
    typeof properties?.gap_count === "number" ? properties.gap_count : null;
  const isCounty =
    properties != null &&
    countyFips != null &&
    geoid == null &&
    gapCount != null;
  const isBlockGroup =
    !isCounty && geoid != null && censusGeoType === "block group";

  const resolvedStateFips =
    stateFips ??
    (metrics && typeof metrics.state_fips === "string"
      ? metrics.state_fips
      : geoid && geoid.length >= 2
        ? geoid.slice(0, 2)
        : null);

  const censusKey =
    isBlockGroup && geoid && demographicsVintage && resolvedStateFips
      ? `census-geo-${geoid}-block group-${demographicsVintage}-${resolvedStateFips}`
      : null;
  const {
    data: census,
    error: censusError,
    isLoading: censusLoading,
  } = useSWR(
    censusKey,
    () =>
      fetchGeographyDemographics(geoid!, {
        vintage: demographicsVintage ?? undefined,
        geoType: "block group",
        stateFips: resolvedStateFips ?? undefined,
      }),
    { revalidateOnFocus: false },
  );

  const countyDemoKey =
    isCounty && countyFips ? `county-demo-${countyFips}-${demographicsVintage ?? ""}` : null;
  const {
    data: countyDemo,
    error: countyDemoError,
    isLoading: countyDemoLoading,
  } = useSWR(
    countyDemoKey,
    () => fetchCountyDemographics(countyFips!, demographicsVintage ?? undefined),
    { revalidateOnFocus: false },
  );

  const [insightRunId, setInsightRunId] = useState<string | null>(null);
  useEffect(() => {
    setInsightRunId(readStoredInsightRunId());
  }, []);

  const countyInsightKey =
    isCounty && insightRunId && countyFips
      ? `county-insight-${insightRunId}-${countyFips}`
      : null;
  const { data: countyInsights } = useSWR(
    countyInsightKey,
    async () => {
      const rows = await fetchCountyInsights(insightRunId!);
      return rows.find((r) => r.county_fips === countyFips) ?? null;
    },
    { revalidateOnFocus: false },
  );

  const [tab, setTab] = useState<TabId>("Gap");
  const hasDemographics = isCounty || isBlockGroup;

  if (!properties) {
    return (
      <div className="rounded-lg border border-dashed border-surface-border bg-surface-raised px-4 py-6 text-center">
        <p className="text-sm font-medium text-fg-soft">No gap selected</p>
        <p className="mt-1 text-xs text-fg-muted">
          Tap a colored polygon on the map or a row in the table below.
        </p>
      </div>
    );
  }

  const severity = String(properties.severity ?? "");
  const severityClass =
    SEVERITY_STYLES[severity] ??
    "bg-surface-border/50 text-fg-muted ring-surface-border";

  const nearestStopM =
    metrics && typeof metrics.nearest_stop_m === "number"
      ? metrics.nearest_stop_m
      : null;
  const nearestStopKm =
    metrics && typeof metrics.nearest_stop_km === "number"
      ? metrics.nearest_stop_km
      : nearestStopM != null
        ? nearestStopM / 1000
        : null;
  const nearestStopId =
    metrics && typeof metrics.nearest_stop_id === "string"
      ? metrics.nearest_stop_id
      : null;
  const tractName =
    metrics && typeof metrics.name === "string" ? metrics.name : null;
  const withinBuffer =
    severity === "covered" ||
    (metrics && metrics.within_service_buffer === true);
  const priorityCommunity =
    metrics?.priority_community === true
      ? "Yes"
      : metrics?.priority_community === false
        ? "No"
        : "—";
  const mobilityNeedScore =
    metrics && typeof metrics.mobility_need_score === "number"
      ? metrics.mobility_need_score
      : null;

  const countyName = countyDemo?.name ?? countyNameProp;
  const title = isCounty
    ? countyName
      ? `${countyName} County`
      : `County ${countyFips}`
    : tractName
      ? tractName
      : geoid
        ? geoid
        : geographyLabel;

  const gapContent = (
    <div className="space-y-4">
      <div>
        <h4 className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
          Gap analysis
        </h4>
        <dl className="mt-2 grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
          {isCounty ? (
            <>
              <DetailItem label="County FIPS" value={countyFips ?? "—"} mono />
              <DetailItem label="Underserved" value={underservedLabel(severity)} />
              <DetailItem
                label="Tract gaps in county"
                value={gapCount != null ? formatNumber(gapCount) : "—"}
              />
              <DetailItem
                label="Avg gap score"
                value={
                  properties.score != null || properties.avg_score != null
                    ? Number(properties.score ?? properties.avg_score).toFixed(3)
                    : "—"
                }
                mono
              />
              {properties.average_composite_need != null ? (
                <DetailItem
                  label="Composite need"
                  value={Number(properties.average_composite_need).toFixed(3)}
                  mono
                />
              ) : null}
              {/* Health burden lives in the Demographics tab (CDC PLACES). */}
              {properties.average_jobs_reachable_share != null ? (
                <DetailItem
                  label="Jobs reachable share"
                  value={`${(Number(properties.average_jobs_reachable_share) * 100).toFixed(1)}%`}
                />
              ) : null}
            </>
          ) : (
            <>
              {countyFips ? (
                <DetailItem label="County FIPS" value={countyFips} mono />
              ) : null}
              {/* Mobility need is a demographic field — when a block group has a
                  Demographics tab it lives there; plain tracts show it here. */}
              {!isBlockGroup ? (
                <DetailItem
                  label="High mobility need"
                  value={formatHighMobilityNeed(mobilityNeedScore)}
                  mono
                />
              ) : null}
              <DetailItem label="Priority area" value={priorityCommunity} />
              <DetailItem label="Underserved" value={underservedLabel(severity)} />
            </>
          )}
          {!withinBuffer ? (
            <DetailItem
              label="Score"
              value={
                properties.score != null
                  ? Number(properties.score).toFixed(3)
                  : properties.avg_score != null
                    ? Number(properties.avg_score).toFixed(3)
                    : "—"
              }
              mono
            />
          ) : null}
          {metrics?.population_count != null ? (
            <DetailItem
              label="Total Population"
              value={formatPopulation(metrics.population_count as number)}
            />
          ) : null}
          {!withinBuffer && properties.population_uncovered != null && Number(properties.population_uncovered) > 0 ? (
            <DetailItem
              label="Uncovered Population"
              value={formatNumber(properties.population_uncovered as number)}
            />
          ) : null}
          {/* Total population is a demographic field — only shown here when there
              is no Demographics tab to carry it. */}
          {!hasDemographics &&
          (properties as Record<string, unknown>).population != null ? (
            <DetailItem
              label="Total Population"
              value={formatPopulation((properties as Record<string, unknown>).population as number)}
            />
          ) : null}
          {!isCounty ? (
            withinBuffer ? (
              <DetailItem
                label="Service access"
                value="Within stop buffer — no nearest-stop gap metric"
              />
            ) : (
              <>
                <DetailItem
                  label="Nearest stop"
                  value={formatNearestStopDistance(nearestStopM, nearestStopKm)}
                  mono
                />
                <DetailItem
                  label="Nearest stop ID"
                  value={nearestStopId ?? "—"}
                  mono
                />
              </>
            )
          ) : null}
        </dl>
      </div>
    </div>
  );

  const demographicsContent = isCounty ? (
    countyDemoLoading ? (
      <p className="text-sm text-fg-muted">Loading Census ACS data…</p>
    ) : countyDemoError || !countyDemo ? (
      <p className="text-sm text-fg-muted">
        Census ACS data not available for this county. Run census ingest for the
        matching vintage.
      </p>
    ) : (
      <DemographicsCategoriesPanel data={demographicsFromCounty(countyDemo)} />
    )
  ) : censusLoading ? (
    <p className="text-sm text-fg-muted">Loading Census ACS data…</p>
  ) : censusError || !census ? (
    <p className="text-sm text-fg-muted">
      Census ACS data not available for this geography. Run census ingest for the
      matching vintage.
    </p>
  ) : (
    <DemographicsCategoriesPanel data={demographicsFromGeography(census)} />
  );

  return (
    <section className="rounded-lg border border-surface-border bg-surface-raised shadow-sm">
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-surface-border px-4 py-3">
        <div>
          <p className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
            Selected {geographyLabel.toLowerCase()}
          </p>
          <h3 className="mt-0.5 font-mono text-base font-semibold text-fg-display">
            {title}
          </h3>
          {!isCounty && geoid ? (
            <p className="mt-0.5 font-mono text-[11px] text-fg-muted">{geoid}</p>
          ) : isCounty && countyName ? (
            <p className="mt-0.5 font-mono text-[11px] text-fg-muted">{countyFips}</p>
          ) : null}
        </div>
        <div className="flex items-center gap-2">
          {severity ? (
            <span
              className={`rounded-full px-2.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide ring-1 ring-inset ${severityClass}`}
            >
              {severity}
            </span>
          ) : null}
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
      </div>

      {hasDemographics ? (
        <div className="border-b border-surface-border px-4">
          <nav className="-mb-px flex gap-4 overflow-x-auto">
            {TABS.map((t) => (
              <button
                key={t}
                type="button"
                onClick={() => setTab(t)}
                className={`whitespace-nowrap border-b-2 px-1 py-2.5 text-xs font-medium transition-colors ${
                  tab === t
                    ? "border-accent text-fg-default"
                    : "border-transparent text-fg-muted hover:text-fg-soft"
                }`}
              >
                {t}
              </button>
            ))}
          </nav>
        </div>
      ) : null}

      <div className="p-4">
        {!hasDemographics || tab === "Gap" ? gapContent : demographicsContent}
      </div>
    </section>
  );
}
