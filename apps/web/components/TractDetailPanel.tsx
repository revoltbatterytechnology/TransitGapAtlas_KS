"use client";

import { useState } from "react";
import useSWR from "swr";
import {
  DemographicsCategoriesPanel,
  demographicsFromTractProfile,
} from "@/components/DemographicsCategoriesPanel";
import { fetchTractProfile, type TractProfile } from "@/lib/api";
import {
  formatCount,
  formatDecimal,
  formatPct,
  formatPopulation,
  shortId,
} from "@/lib/formatMetrics";
import { formatNearestStopDistance } from "@/lib/formatNearestStop";

const TABS = ["Overview", "Demographics"] as const;
type TabId = (typeof TABS)[number];

const OPERATIONAL_SCORE_LABELS: Record<string, string> = {
  coverage_score: "Coverage (jobs)",
  connectivity_score: "Connectivity",
  population_need_index: "Composite need (ACS + PLACES)",
  jobs_reachable_share: "Jobs reachable share",
  avg_headway_min: "Avg headway (min)",
  first_last_mile_km: "First/last mile (km)",
};

function formatNumber(n: number | null | undefined): string {
  return formatCount(n);
}

function metricNumber(
  obj: Record<string, unknown> | undefined,
  key: string,
): number | null {
  if (!obj) return null;
  const v = obj[key];
  return typeof v === "number" && !Number.isNaN(v) ? v : null;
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

function GapAnalysisSection({
  gapProperties,
}: {
  gapProperties: Record<string, unknown>;
}) {
  const metrics = gapProperties.metrics as Record<string, unknown> | undefined;
  const severity = String(gapProperties.severity ?? "");
  const withinBuffer =
    severity === "covered" ||
    (metrics && metrics.within_service_buffer === true);
  const nearestStopM = metricNumber(metrics, "nearest_stop_m");
  const nearestStopKm =
    metricNumber(metrics, "nearest_stop_km") ??
    (nearestStopM != null ? nearestStopM / 1000 : null);
  const nearestStopId =
    metrics && typeof metrics.nearest_stop_id === "string"
      ? metrics.nearest_stop_id
      : null;
  const priorityCommunity =
    metrics?.priority_community === true
      ? "Yes"
      : metrics?.priority_community === false
        ? "No"
        : "—";
  const score =
    gapProperties.score != null
      ? Number(gapProperties.score).toFixed(3)
      : gapProperties.avg_score != null
        ? Number(gapProperties.avg_score).toFixed(3)
        : "—";

  return (
    <div className="border-b border-surface-border px-4 py-3">
      <h4 className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
        Gap analysis
      </h4>
      <dl className="mt-2 grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
        <DetailItem label="Priority area" value={priorityCommunity} />
        {!withinBuffer ? (
          <DetailItem label="Score" value={score} mono />
        ) : null}
        <DetailItem
          label="Total Population"
          value={formatPopulation(
            (metrics?.population_count as number | null | undefined) ??
              (gapProperties.population_count as number | null | undefined),
          )}
        />
        {gapProperties.population_uncovered != null && Number(gapProperties.population_uncovered) > 0 ? (
        <DetailItem
          label="Uncovered Population"
          value={(() => {
            const v = gapProperties.population_uncovered != null ? Number(gapProperties.population_uncovered) : null;
            return withinBuffer && (!v || v === 0) ? "—" : formatNumber(v);
          })()}
        />
        ) : null}
        {withinBuffer ? (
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
        )}
      </dl>
    </div>
  );
}

function ScoreCard({
  label,
  value,
  format = "decimal",
}: {
  label: string;
  value: number | null;
  format?: "count" | "pct" | "decimal" | "headway";
}) {
  const display =
    value == null
      ? "—"
      : format === "count"
        ? formatNumber(value)
        : format === "pct"
          ? formatPct(value)
          : format === "headway"
            ? `${formatDecimal(value, 1)} min`
            : label.includes("Coverage")
              ? `${formatDecimal(value, 1)}%`
              : formatDecimal(value, 2);
  return (
    <div className="rounded-lg border border-surface-border bg-surface-base/60 px-4 py-3 dark:bg-surface-base/30">
      <p className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
        {label}
      </p>
      <p className="mt-1 font-mono text-2xl tabular-nums text-fg-default">
        {display}
      </p>
    </div>
  );
}

type OperationalMetric = {
  key: string;
  label: string;
  value: number | null;
  format: "count" | "pct" | "decimal" | "headway";
};

function OverviewTab({ profile }: { profile: TractProfile }) {
  const opSource = profile.operational.source;
  const opDerived = profile.operational.derived;

  const scoreKeys = [
    "population_need_index",
    "avg_headway_min",
    "first_last_mile_km",
  ] as const;

  const derivedMetrics: OperationalMetric[] = scoreKeys.flatMap((key) => {
    const value = metricNumber(opDerived, key);
    if (value == null) return [];
    return [
      {
        key,
        label: OPERATIONAL_SCORE_LABELS[key] ?? key,
        value,
        format: key === "avg_headway_min" ? ("headway" as const) : ("decimal" as const),
      },
    ];
  });

  const operationalMetrics: OperationalMetric[] = [
    ...(metricNumber(opSource, "stops_in_tract_count") != null
      ? [
          {
            key: "stops_in_tract_count",
            label: "Stops in tract",
            value: metricNumber(opSource, "stops_in_tract_count"),
            format: "count" as const,
          },
        ]
      : []),
    ...(metricNumber(opDerived, "coverage_500m_pct") != null
      ? [
          {
            key: "coverage_500m_pct",
            label: "500 m coverage",
            value: metricNumber(opDerived, "coverage_500m_pct"),
            format: "pct" as const,
          },
        ]
      : []),
    ...derivedMetrics,
  ];

  return (
    <div className="space-y-4">
      {operationalMetrics.length ? (
        <div>
          <h5 className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
            Operational scores
          </h5>
          <div className="mt-2 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {operationalMetrics.map((item) => (
              <ScoreCard
                key={item.key}
                label={item.label}
                value={item.value}
                format={item.format}
              />
            ))}
          </div>
        </div>
      ) : (
        <p className="text-sm text-fg-muted">No operational metrics available yet.</p>
      )}
    </div>
  );
}

export function TractDetailPanel({
  geoid,
  stateFips,
  analysisRunId,
  demographicsVintage,
  gapProperties,
  onClear,
}: {
  geoid: string | null;
  stateFips: string;
  analysisRunId?: string | null;
  demographicsVintage?: number | null;
  gapProperties?: Record<string, unknown> | null;
  onClear?: () => void;
}) {
  const [tab, setTab] = useState<TabId>("Overview");

  const swrKey =
    geoid && stateFips
      ? `tract-profile-${geoid}-${stateFips}-${analysisRunId ?? ""}-${demographicsVintage ?? ""}`
      : null;

  const {
    data: profile,
    error,
    isLoading,
  } = useSWR<TractProfile>(
    swrKey,
    () =>
      fetchTractProfile(geoid!, {
        stateFips,
        analysisRunId: analysisRunId ?? undefined,
        demographicsVintage: demographicsVintage ?? undefined,
      }),
    { revalidateOnFocus: false },
  );

  if (!geoid) {
    return (
      <div className="rounded-lg border border-dashed border-surface-border bg-surface-raised px-4 py-6 text-center">
        <p className="text-sm font-medium text-fg-soft">No tract selected</p>
        <p className="mt-1 text-xs text-fg-muted">
          Tap a tract polygon on the map or a row in the table below.
        </p>
      </div>
    );
  }

  const title = profile?.name ?? geoid;
  const gapSeverity =
    gapProperties?.severity != null ? String(gapProperties.severity) : null;

  return (
    <section className="rounded-lg border border-surface-border bg-surface-raised shadow-sm">
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-surface-border px-4 py-3">
        <div>
          <p className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
            Selected tract
          </p>
          <h3 className="mt-0.5 text-base font-semibold text-fg-display">
            {title}
          </h3>
          <p className="mt-0.5 font-mono text-[11px] text-fg-muted" title={geoid}>
            Tract {shortId(geoid)}
          </p>
          {isLoading ? (
            <p className="mt-1 text-xs text-fg-muted">Loading profile…</p>
          ) : null}
        </div>
        <div className="flex items-center gap-2">
          {gapSeverity ? (
            <span className="rounded-full bg-surface-border/50 px-2.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-fg-muted ring-1 ring-inset ring-surface-border">
              {gapSeverity}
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

      {gapProperties ? (
        <GapAnalysisSection gapProperties={gapProperties} />
      ) : null}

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

      <div className="p-4">
        {isLoading ? (
          <p className="text-sm text-fg-muted">Loading tract profile…</p>
        ) : error || !profile ? (
          <p className="text-sm text-fg-muted">
            Tract profile not available. Ensure census ingest has been run
          </p>
        ) : tab === "Overview" ? (
          <OverviewTab profile={profile} />
        ) : (
          <DemographicsCategoriesPanel data={demographicsFromTractProfile(profile)} />
        )}
      </div>
    </section>
  );
}
