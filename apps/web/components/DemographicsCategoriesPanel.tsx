"use client";

import {
  formatCount,
  formatCurrency,
  formatDecimal,
  formatPrevalencePct,
  formatShare,
} from "@/lib/formatMetrics";
import type {
  CountyDemographics,
  GeographyDemographics,
  TractProfile,
} from "@/lib/api";

export type DemographicsInput = {
  population?: number | null;
  households_total?: number | null;
  pct_age_under_18?: number | null;
  pct_age_18_64?: number | null;
  pct_age_65_plus?: number | null;
  median_household_income?: number | null;
  pct_below_poverty?: number | null;
  pct_no_vehicle?: number | null;
  mobility_need_score?: number | null;
  underserved_flag?: boolean | null;
  health_burden_score?: number | null;
  health_prevalences?: { label: string; value: number }[];
  raw?: Record<string, number | null>;
  meta?: string | null;
};

type Item = { label: string; value: string; mono?: boolean };

function num(v: number | null | undefined): number | null {
  return typeof v === "number" && !Number.isNaN(v) ? v : null;
}

function compact(items: (Item | null | undefined)[]): Item[] {
  return items.filter((x): x is Item => x != null);
}

function DetailItem({ label, value, mono }: Item) {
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

function Category({ title, items }: { title: string; items: Item[] }) {
  if (!items.length) return null;
  return (
    <div>
      <h5 className="text-[10px] font-semibold uppercase tracking-wide text-fg-muted">
        {title}
      </h5>
      <dl className="mt-2 grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
        {items.map((it) => (
          <DetailItem key={it.label} {...it} />
        ))}
      </dl>
    </div>
  );
}

export function DemographicsCategoriesPanel({
  data,
}: {
  data: DemographicsInput;
}) {
  const share = (v: number | null | undefined): Item["value"] | null =>
    num(v) != null ? formatShare(v) : null;

  const population = num(data.population);
  const households = num(data.households_total);
  const mobility = num(data.mobility_need_score);
  const health = num(data.health_burden_score);

  const categories: { title: string; items: Item[] }[] = [
    {
      title: "Population & households",
      items: compact([
        population != null
          ? { label: "Total population", value: formatCount(population), mono: true }
          : null,
        households != null
          ? { label: "Households", value: formatCount(households), mono: true }
          : null,
      ]),
    },
    {
      title: "Age structure",
      items: compact([
        share(data.pct_age_under_18) != null
          ? { label: "Age under 18", value: formatShare(data.pct_age_under_18) }
          : null,
        share(data.pct_age_18_64) != null
          ? { label: "Age 18–64", value: formatShare(data.pct_age_18_64) }
          : null,
        share(data.pct_age_65_plus) != null
          ? { label: "Age 65+", value: formatShare(data.pct_age_65_plus) }
          : null,
      ]),
    },
    {
      title: "Income & poverty",
      items: compact([
        num(data.median_household_income) != null
          ? {
              label: "Median household income",
              value: formatCurrency(data.median_household_income),
              mono: true,
            }
          : null,
        share(data.pct_below_poverty) != null
          ? { label: "Below poverty", value: formatShare(data.pct_below_poverty) }
          : null,
      ]),
    },
    {
      title: "Vehicle access & mobility need",
      items: compact([
        share(data.pct_no_vehicle) != null
          ? { label: "No vehicle", value: formatShare(data.pct_no_vehicle) }
          : null,
        mobility != null
          ? { label: "High mobility need", value: formatShare(mobility) }
          : null,
        data.underserved_flag != null
          ? {
              label: "Underserved",
              value: data.underserved_flag ? "Yes" : "No",
            }
          : null,
      ]),
    },
    {
      title: "Health burden (CDC PLACES)",
      items: compact([
        health != null
          ? { label: "Health burden score", value: formatDecimal(health, 3), mono: true }
          : null,
        ...(data.health_prevalences ?? []).map((p) => ({
          label: p.label,
          value: formatPrevalencePct(p.value),
        })),
      ]),
    },
  ];

  const visible = categories.filter((c) => c.items.length > 0);
  if (!visible.length) {
    return (
      <p className="text-sm text-fg-muted">
        Demographic data not available for this geography.
      </p>
    );
  }

  // Raw keys already surfaced (formatted) in the categories above — hide them
  // from the "Source data" drawer so it only shows additional underlying counts.
  const SHOWN_RAW_KEYS = new Set([
    "population_count",
    "households_total_count",
    "median_household_income_usd",
    "pct_population_under_18",
    "pct_population_18_64",
    "pct_population_65_plus",
    "pct_below_poverty",
    "pct_households_no_vehicle",
    "mobility_need_score",
  ]);
  const rawEntries = Object.entries(data.raw ?? {}).filter(
    ([k, v]) => v != null && !SHOWN_RAW_KEYS.has(k),
  );

  return (
    <div className="space-y-4">
      {data.meta ? (
        <p className="text-[11px] text-fg-muted">{data.meta}</p>
      ) : null}
      {visible.map((c) => (
        <Category key={c.title} title={c.title} items={c.items} />
      ))}
      {rawEntries.length ? (
        <details className="rounded-md border border-surface-border bg-surface-base/40">
          <summary className="cursor-pointer px-3 py-2 text-[11px] font-semibold uppercase tracking-wide text-fg-muted">
            Source data ({rawEntries.length})
          </summary>
          <dl className="grid gap-2 border-t border-surface-border p-3 sm:grid-cols-2">
            {rawEntries.map(([key, value]) => (
              <DetailItem
                key={key}
                label={key}
                value={formatCount(value)}
                mono
              />
            ))}
          </dl>
        </details>
      ) : null}
    </div>
  );
}

const PLACES_PREVALENCE_LABELS: Record<string, string> = {
  adult_diabetes_prevalence_pct: "Adult diabetes",
  adult_obesity_prevalence_pct: "Adult obesity",
  adult_high_blood_pressure_prevalence_pct: "High blood pressure",
  adult_no_health_insurance_prevalence_pct: "No health insurance",
  adult_disability_prevalence_pct: "Adult disability",
  adult_frequent_mental_distress_prevalence_pct: "Frequent mental distress",
};

export function demographicsFromCounty(
  c: CountyDemographics,
): DemographicsInput {
  return {
    population: c.population,
    households_total: c.households_total,
    median_household_income: c.median_household_income,
    pct_age_under_18: c.pct_age_under_18,
    pct_age_18_64: c.pct_age_18_64,
    pct_age_65_plus: c.pct_age_65_plus,
    pct_below_poverty: c.pct_below_poverty,
    pct_no_vehicle: c.pct_no_vehicle,
    mobility_need_score: c.mobility_need_score,
    health_burden_score: c.health_burden_score,
    meta: `ACS 5-year (${c.vintage})${c.name ? ` · ${c.name}` : ""}`,
  };
}

export function demographicsFromGeography(
  g: GeographyDemographics,
): DemographicsInput {
  return {
    population: g.population,
    median_household_income: g.median_household_income,
    pct_age_under_18: g.pct_age_under_18,
    pct_age_18_64: g.pct_age_18_64,
    pct_age_65_plus: g.pct_age_65_plus,
    pct_below_poverty: g.pct_below_poverty,
    pct_no_vehicle: g.pct_no_vehicle,
    mobility_need_score:
      g.mobility_need_score != null ? Number(g.mobility_need_score) : null,
    underserved_flag: g.underserved_flag,
    raw: g.raw,
    meta: `ACS 5-year (${g.vintage}) · source ${g.source}${
      g.name ? ` · ${g.name}` : ""
    }`,
  };
}

export function demographicsFromTractProfile(
  profile: TractProfile,
): DemographicsInput {
  const src = profile.demographics.source as Record<string, unknown>;
  const der = profile.demographics.derived as Record<string, unknown>;
  const healthSrc = profile.health.source as Record<string, unknown>;
  const healthDer = profile.health.derived as Record<string, unknown>;
  const n = (obj: Record<string, unknown>, key: string): number | null => {
    const v = obj[key];
    return typeof v === "number" && !Number.isNaN(v) ? v : null;
  };
  const prevalences = Object.entries(PLACES_PREVALENCE_LABELS)
    .map(([key, label]) => {
      const v = n(healthSrc, key);
      return v != null ? { label, value: v } : null;
    })
    .filter((x): x is { label: string; value: number } => x != null);
  return {
    population: n(src, "population_count"),
    households_total: n(src, "households_total_count"),
    pct_age_under_18: n(der, "pct_population_under_18"),
    pct_age_18_64: n(der, "pct_population_18_64"),
    pct_age_65_plus: n(der, "pct_population_65_plus"),
    median_household_income: n(src, "median_household_income_usd"),
    pct_below_poverty: n(der, "pct_below_poverty"),
    pct_no_vehicle: n(der, "pct_households_no_vehicle"),
    mobility_need_score: n(der, "mobility_need_score"),
    health_burden_score: n(healthDer, "health_burden_score"),
    health_prevalences: prevalences,
  };
}
