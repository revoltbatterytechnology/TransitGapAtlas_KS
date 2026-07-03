"use client";

import type { CensusDbInfo } from "@/lib/api";

function formatCount(value: number | undefined | null): string {
  if (value == null) return "—";
  return value.toLocaleString();
}

function StatChip({ label, count }: { label: string; count: number }) {
  return (
    <span className="rounded-md border border-surface-border bg-surface-base/60 px-2.5 py-1 text-xs text-fg-secondary">
      {label}:{" "}
      <span className="font-mono tabular-nums text-fg-default">
        {formatCount(count)}
      </span>
    </span>
  );
}

export function CensusInventorySummary({
  info,
  stateFips,
  stateName,
}: {
  info: CensusDbInfo;
  stateFips: string | null;
  stateName?: string | null;
}) {
  const geoTypes = Object.entries(info.by_geo_type ?? {});
  const otherVintages = info.by_vintage.filter(
    (row) => row.vintage !== info.summary_vintage,
  );

  return (
    <div className="space-y-3 text-fg-secondary">
      <p className="text-[11px] text-fg-muted">
        ACS {info.summary_vintage}
        {" · "}
        configured {info.configured_acs_vintage}
        {info.latest_acs_vintage != null ? (
          <> · latest Census API {info.latest_acs_vintage}</>
        ) : null}
        {stateFips ? (
          <>
            {" · "}
            FIPS <span className="font-mono">{stateFips}</span>
          </>
        ) : null}
      </p>

      <div className="flex flex-wrap gap-2">
        <StatChip label="Geographies" count={info.geography_count} />
        <StatChip label="Indicators" count={info.indicator_count} />
        <StatChip label="With geometry" count={info.geographies_with_geometry} />
        <StatChip label="Pipeline areas" count={info.census_areas_count} />
      </div>

      {geoTypes.length ? (
        <div className="flex flex-wrap gap-2">
          {geoTypes.map(([geoType, count]) => (
            <StatChip key={geoType} label={geoType} count={count} />
          ))}
        </div>
      ) : null}

      {info.expected_counts ? (
        <p className="text-[11px] text-fg-muted">
          {stateName ?? "State"} expected:{" "}
          <span className="font-mono tabular-nums">
            {info.expected_counts.county ?? "—"} counties
          </span>
          ,{" "}
          <span className="font-mono tabular-nums">
            {info.expected_counts.tract ?? "—"} tracts
          </span>
          ,{" "}
          <span className="font-mono tabular-nums">
            {info.expected_counts.block_group ?? "—"} block groups
          </span>
        </p>
      ) : null}

      {info.completeness_warnings?.length ? (
        <ul className="space-y-1 text-[11px] text-amber-800 dark:text-amber-300">
          {info.completeness_warnings.map((w) => (
            <li key={w.geo_type}>{w.message}</li>
          ))}
        </ul>
      ) : null}

      <div className="flex flex-wrap gap-2">
        <StatChip label="Tracts" count={info.summary.tract_count} />
        <StatChip
          label="With indicators"
          count={info.summary.tracts_with_indicators}
        />
        <StatChip label="Population" count={info.summary.total_population} />
        {info.summary.mobility_need_score.mean != null ? (
          <span className="rounded-md border border-surface-border bg-surface-base/60 px-2.5 py-1 text-xs text-fg-secondary">
            Mean mobility need:{" "}
            <span className="font-mono tabular-nums text-fg-default">
              {info.summary.mobility_need_score.mean.toFixed(2)}
            </span>
          </span>
        ) : null}
      </div>

      {otherVintages.length ? (
        <p className="text-[11px] text-fg-dim">
          Also in database:{" "}
          {otherVintages
            .map(
              (row) =>
                `${row.vintage} (${formatCount(row.geography_count)} geographies)`,
            )
            .join(" · ")}
        </p>
      ) : null}
    </div>
  );
}
