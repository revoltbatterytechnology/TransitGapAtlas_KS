"use client";

import Link from "next/link";
import useSWR from "swr";
import { fetchCountyInsights, type CountyInsight } from "@/lib/api";
import {
  formatCount,
  formatDecimal,
  formatShare
} from "@/lib/formatMetrics";

function countyMetricFooter(metrics: Record<string, unknown>): string | null {
  const composite = metrics.composite_score;
  const connectivity = metrics.connectivity_score;
  const need = metrics.need_score;
  const atRisk =
    metrics.population_at_risk ?? metrics.population_uncovered;
  if (
    composite == null &&
    connectivity == null &&
    need == null &&
    atRisk == null
  ) {
    return null;
  }
  const parts: string[] = [];
  if (composite != null) {
    parts.push(`Composite ${formatDecimal(Number(composite))}`);
  }
  if (connectivity != null) {
    parts.push(`Connectivity ${formatDecimal(Number(connectivity))}`);
  }
  if (need != null) {
    parts.push(`Need ${formatDecimal(Number(need))}`);
  }
  if (atRisk != null) {
    parts.push(`${formatCount(Number(atRisk))} residents at risk`);
  }
  return parts.length ? `${parts.join(" · ")}.` : null;
}

function bodyLooksDeterministicKpi(body: string): boolean {
  return body.trimStart().startsWith("Composite score:");
}

export function CountyInsightsPanel({
  runId,
  countyFips,
  tractGeoid,
}: {
  runId?: string | null;
  countyFips?: string | null;
  tractGeoid?: string | null;
}) {
  const effectiveCountyFips = tractGeoid
    ? tractGeoid.slice(0, 5)
    : countyFips ?? null;

  const { data, error, isLoading } = useSWR<CountyInsight[]>(
    runId ? ["county-insights", runId, effectiveCountyFips ?? "", tractGeoid ?? ""] : null,
    () =>
      fetchCountyInsights(
        runId!,
        effectiveCountyFips
          ? { countyFips: effectiveCountyFips, tractGeoid: tractGeoid ?? undefined }
          : undefined,
      ),
    { refreshInterval: 30_000 },
  );

  const filtered = data ?? [];
  const scopeBanner = tractGeoid
    ? `Tract ${tractGeoid} selected — showing county insights for parent county ${effectiveCountyFips}`
    : effectiveCountyFips
      ? `County ${effectiveCountyFips} selected`
      : null;

  if (!runId) {
    return (
      <p className="text-sm text-fg-muted">
        Select an insight run to view county-level narratives.
      </p>
    );
  }
  if (isLoading) {
    return <p className="text-sm text-fg-muted">Loading county insights…</p>;
  }
  if (error) {
    return (
      <p className="text-sm text-rose-700 dark:text-rose-400">
        Failed to load county insights.
      </p>
    );
  }
  if (!filtered.length) {
    return (
      <>
        {scopeBanner ? (
          <p className="mb-2 text-[11px] text-yellow-500">{scopeBanner}</p>
        ) : null}
        <p className="text-sm text-fg-muted">
          {effectiveCountyFips
            ? tractGeoid
              ? `No county insights for parent county ${effectiveCountyFips} (tract ${tractGeoid}).`
              : `No narratives found for county ${effectiveCountyFips}.`
            : "No county narratives yet. Queue an insight run with the AI1 module linked to a gap analysis run."}
        </p>
      </>
    );
  }

  return (
    <>
      {scopeBanner ? (
        <p className="mb-2 text-[11px] text-yellow-500">{scopeBanner}</p>
      ) : null}
    <ul className="space-y-3">
      {filtered.map((item) => {
        const metrics = item.metrics ?? {};
        const footer = countyMetricFooter(metrics);
        const showFooter = footer != null && !bodyLooksDeterministicKpi(item.body);
        return (
          <li
            key={item.id}
            className="rounded-lg border border-surface-border bg-surface-raised p-4"
          >
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div>
                <h4 className="text-sm font-semibold text-fg">
                  {item.county_name ?? item.county_fips}
                </h4>
                {item.county_fips ? (
                  <p
                    className="font-mono text-[11px] text-fg-muted"
                    title={`County FIPS ${item.county_fips}`}
                  >
                    FIPS {item.county_fips}
                  </p>
                ) : null}
              </div>
            </div>
            <div className="mt-2 flex flex-wrap gap-2 text-[10px] text-fg-muted">
              {metrics.gap_count != null ? (
                <span>{formatCount(metrics.gap_count as number)} gap tracts</span>
              ) : null}
              {metrics.population_uncovered != null ? (
                <span>{formatCount(metrics.population_uncovered as number)} uncovered</span>
              ) : metrics.population_at_risk != null ? (
                <span>{formatCount(metrics.population_at_risk as number)} at risk</span>
              ) : null}
              {metrics.underserved_share != null ? (
                <span>
                  high-need pop {formatShare(metrics.underserved_share as number)}
                </span>
              ) : null}
              {metrics.average_composite_need != null ? (
                <span>
                  composite need{" "}
                  {formatDecimal(metrics.average_composite_need as number)}
                </span>
              ) : null}
              {metrics.average_health_burden != null ? (
                <span>
                  health burden {formatDecimal(metrics.average_health_burden as number)}
                </span>
              ) : null}
              {metrics.average_jobs_reachable_share != null ? (
                <span>
                  jobs reachable{" "}
                  {formatShare(metrics.average_jobs_reachable_share as number)}
                </span>
              ) : null}
              {metrics.avg_transit_travel_time_min != null ? (
                <span>
                  transit time{" "}
                  {formatDecimal(metrics.avg_transit_travel_time_min as number)} min
                </span>
              ) : null}
              {metrics.avg_walking_travel_time_min != null ? (
                <span>
                  walk time{" "}
                  {formatDecimal(metrics.avg_walking_travel_time_min as number)} min
                </span>
              ) : null}
            </div>
            <p className="mt-3 whitespace-pre-line text-sm text-fg-subtle">
              {item.body}
            </p>
            {showFooter ? (
              <p className="mt-2 text-xs text-fg-muted">{footer}</p>
            ) : null}
          </li>
        );
      })}
    </ul>
    </>
  );
}
