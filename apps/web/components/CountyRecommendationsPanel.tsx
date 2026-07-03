"use client";

import useSWR from "swr";
import { fetchCountyRecommendations, type Insight } from "@/lib/api";

function severityClass(severity: string): string {
  if (severity === "error" || severity === "critical") {
    return "border-rose-500/40 bg-rose-500/5";
  }
  if (severity === "warn" || severity === "elevated") {
    return "border-amber-500/40 bg-amber-500/5";
  }
  return "border-surface-border bg-surface-raised";
}

function actionLabel(citations: Record<string, unknown>): string | null {
  const action = citations.action;
  if (typeof action === "string" && action.trim()) {
    return action.replace(/_/g, " ");
  }
  const kind = citations.kind;
  if (kind === "route_recommendation_llm") return "LLM intervention";
  if (kind === "systemic_recommendation") return "Systemic";
  if (kind === "route_recommendation") return "Route intervention";
  return null;
}

function RecommendationCard({ insight }: { insight: Insight }) {
  const citations = (insight.citations ?? {}) as Record<string, unknown>;
  const action = actionLabel(citations);
  const destination =
    typeof citations.destination_name === "string"
      ? citations.destination_name
      : null;
  const nearestRouteId =
    typeof citations.nearest_route_id === "string"
      ? citations.nearest_route_id
      : citations.nearest_route_id != null
        ? String(citations.nearest_route_id)
        : null;
  const anchorRouteId =
    typeof citations.anchor_route_id === "string"
      ? citations.anchor_route_id
      : citations.anchor_route_id != null
        ? String(citations.anchor_route_id)
        : null;
  const showMeta = Boolean(destination || nearestRouteId || anchorRouteId);

  return (
    <li
      className={`rounded-lg border p-4 ${severityClass(insight.severity)}`}
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <h4 className="text-sm font-semibold text-fg">{insight.title}</h4>
        {action ? (
          <span className="shrink-0 rounded-full bg-surface-base px-2 py-0.5 text-[10px] font-medium uppercase tracking-wide text-fg-muted dark:bg-surface-input">
            {action}
          </span>
        ) : null}
      </div>
      {showMeta ? (
        <div className="mt-2 flex flex-wrap gap-2 text-[10px] text-fg-muted">
          {destination ? <span>{destination}</span> : null}
          {nearestRouteId ? (
            <span className="font-mono">
              route {nearestRouteId.slice(0, 8)}…
            </span>
          ) : null}
          {anchorRouteId ? (
            <span className="font-mono">
              anchor route {anchorRouteId.slice(0, 8)}…
            </span>
          ) : null}
          {typeof citations.nearest_route_distance_m === "number" ? (
            <span>{Math.round(citations.nearest_route_distance_m)} m to route</span>
          ) : null}
        </div>
      ) : null}
      <p className="mt-3 whitespace-pre-line text-sm text-fg-subtle">
        {insight.body}
      </p>
    </li>
  );
}

export function CountyRecommendationsPanel({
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

  const { data, isLoading } = useSWR<Insight[]>(
    runId && effectiveCountyFips
      ? ["county-recommendations", runId, effectiveCountyFips]
      : null,
    () =>
      fetchCountyRecommendations(runId!, {
        countyFips: effectiveCountyFips!,
      }),
    { refreshInterval: 60_000 },
  );

  if (!runId || !effectiveCountyFips) return null;
  if (isLoading) return null;
  if (!data?.length) return null;

  const confidence = data.reduce<number | null>((acc, item) => {
    const c = (item.citations as { confidence_score?: number } | undefined)
      ?.confidence_score;
    if (typeof c === "number") return c;
    return acc;
  }, null);

  return (
    <section className="mb-5 overflow-hidden rounded-lg border border-surface-border">
      <header className="flex items-center justify-between border-b border-surface-border bg-surface-base px-3 py-2 dark:bg-surface-input">
        <h3 className="text-sm font-semibold text-fg-display">
          Recommendations
          <span className="ml-2 text-xs font-normal text-fg-dim">
            {data.length} {data.length === 1 ? "item" : "items"}
          </span>
        </h3>
        {confidence !== null ? (
          <span className="shrink-0 rounded-full bg-accent/10 px-2 py-0.5 font-mono text-[10px] tabular-nums text-accent">
            LLM confidence {(confidence * 100).toFixed(0)}%
          </span>
        ) : null}
      </header>
      <ul className="space-y-3 p-4">
        {data.map((insight) => (
          <RecommendationCard key={insight.id} insight={insight} />
        ))}
      </ul>
    </section>
  );
}
