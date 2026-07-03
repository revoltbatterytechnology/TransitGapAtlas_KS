"use client";

import type { RouteEnergyResultRow } from "@/lib/api";

/** Unit suffix shown after the numeric value (space-separated). */
const UNIT_BY_KEY: Record<string, string> = {
  trip_count: "trips",
  distance_km: "km",
  energy_kwh: "kWh",
  energy_per_km_kwh: "kWh/km",
  co2_kg: "kg",
  energy_joules: "J",
  baseline_energy_joules: "J",
  baseline_cycle_distance_m: "m",
  co2_kg_per_kwh: "kg/kWh",
  stops_per_km: "stops/km",
  avg_schedule_speed_kmh: "km/h",
  default_dwell_sec_per_stop: "s/stop",
};

function unitForKey(rawKey: string): string | undefined {
  if (rawKey in UNIT_BY_KEY) return UNIT_BY_KEY[rawKey];
  if (rawKey.endsWith("_kmh")) return "km/h";
  if (rawKey.endsWith("_kg_per_kwh")) return "kg/kWh";
  if (rawKey.includes("joules")) return "J";
  if (rawKey === "energy_per_km_kwh" || rawKey.endsWith("_per_km_kwh"))
    return "kWh/km";
  if (rawKey.endsWith("_per_km")) return "/km";
  if (rawKey.endsWith("_kwh")) return "kWh";
  if (rawKey.endsWith("_km")) return "km";
  if (rawKey.endsWith("_kg")) return "kg";
  if (rawKey.endsWith("_m") && !rawKey.endsWith("_km")) return "m";
  if (rawKey.endsWith("_sec") || (rawKey.includes("dwell") && rawKey.includes("sec")))
    return "s";
  return undefined;
}

function fmtNumber(n: number, rawKey: string): string {
  const abs = Math.abs(n);
  const tripLike =
    rawKey === "trip_count" || rawKey.endsWith("_count");
  const joulesLike = rawKey.includes("joules");
  let numStr: string;
  if (tripLike || (joulesLike && Number.isInteger(n))) {
    numStr = Math.round(n).toLocaleString();
  } else if (abs >= 1e7 || (abs > 0 && abs < 1e-4)) {
    numStr = n.toLocaleString(undefined, {
      maximumSignificantDigits: 8,
    });
  } else {
    numStr = n.toLocaleString(undefined, {
      maximumFractionDigits: 6,
    });
  }
  const u = unitForKey(rawKey);
  return u ? `${numStr} ${u}` : numStr;
}

/** Formats scalars; for finite numbers appends `unit` when known for `rawKey`. */
function formatDetailValue(rawKey: string, v: unknown): string {
  if (v === null || v === undefined) return "—";
  if (typeof v === "boolean") return v ? "Yes" : "No";
  if (typeof v === "number" && Number.isFinite(v)) return fmtNumber(v, rawKey);
  if (typeof v === "string") return v;
  try {
    return JSON.stringify(v);
  } catch {
    return String(v);
  }
}

function humanizeKey(k: string): string {
  const map: Record<string, string> = {
    fastsim: "FASTSim",
    drivetrain: "Drivetrain",
    energy_joules: "Energy",
    energy_kwh: "Energy",
    energy_per_km_kwh: "Energy per distance",
    co2_kg: "CO₂",
    baseline_energy_joules: "Baseline cycle energy",
    baseline_cycle_distance_m: "Baseline cycle distance",
    scale_vs_baseline: "Scale vs baseline",
  };
  if (map[k]) return map[k];
  return k
    .replace(/_/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

function CompactTable({ rows }: { rows: [string, string][] }) {
  if (rows.length === 0) return null;
  return (
    <table className="w-full border-collapse text-left text-xs">
      <tbody>
        {rows.map(([label, value]) => (
          <tr
            key={label}
            className="border-b border-surface-border/50 last:border-b-0"
          >
            <th className="w-[42%] max-w-[12rem] align-top py-1 pr-3 font-medium text-fg-muted">
              {label}
            </th>
            <td className="break-all py-1 font-mono text-[11px] font-normal tabular-nums text-fg-default">
              {value}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function SpecComparisonTable({
  specKeys,
  metricKeys,
  specs,
}: {
  specKeys: string[];
  metricKeys: string[];
  specs: Record<string, Record<string, unknown>>;
}) {
  if (specKeys.length === 0 || metricKeys.length === 0) return null;
  return (
    <table className="w-full border-collapse text-left text-xs">
      <tbody>
        {metricKeys.map((mk) => (
          <tr
            key={mk}
            className="border-b border-surface-border/50 last:border-b-0"
          >
            <th
              className={`w-[42%] max-w-[12rem] align-top py-1 pr-3 font-medium ${
                mk === "drivetrain"
                  ? "text-sm font-bold text-emerald-600 dark:text-emerald-300"
                  : "text-fg-muted"
              }`}
            >
              {humanizeKey(mk)}
            </th>
            {specKeys.map((sk) => (
              <td
                key={`${mk}-${sk}`}
                className={`break-all py-1 pr-3 font-mono tabular-nums ${
                  mk === "drivetrain"
                    ? "text-sm font-bold text-emerald-600 dark:text-emerald-300"
                    : "text-[11px] font-normal text-fg-default"
                }`}
              >
                {formatDetailValue(mk, specs[sk]?.[mk])}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

const SUMMARY_FIELDS: [keyof RouteEnergyResultRow, string][] = [
  ["trip_count", "Trips"],
  ["distance_km", "Distance"],
];

/** Omitted from detail tables: IDs, file paths, resource references. */
const HIDE_SPEC_KEYS = new Set([
  "key",
  "vehicle_ref",
  "cycle_resource",
]);

const HIDE_TOP_LEVEL_KEYS = new Set([
  "cycle_resource",
  "fastsim_vehicle_resource",
  "fastsim_cycle_resource",
]);

function shouldHideDetailKey(rawKey: string): boolean {
  if (HIDE_SPEC_KEYS.has(rawKey)) return true;
  if (HIDE_TOP_LEVEL_KEYS.has(rawKey)) return true;
  if (rawKey.endsWith("_resource")) return true;
  if (rawKey.endsWith("_ref") && rawKey !== "primary_spec_key") return true;
  return false;
}

const SPEC_ORDER = [
  "drivetrain",
  "fastsim",
  "energy_kwh",
  "energy_per_km_kwh",
  "co2_kg",
  "energy_joules",
  "baseline_energy_joules",
  "baseline_cycle_distance_m",
  "scale_vs_baseline",
] as const;

function orderedSpecKeys(keys: string[]): string[] {
  const preferred = ["bev", "diesel"];
  return [...keys].sort((a, b) => {
    const ia = preferred.indexOf(a.toLowerCase());
    const ib = preferred.indexOf(b.toLowerCase());
    if (ia >= 0 || ib >= 0) {
      return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
    }
    return a.localeCompare(b);
  });
}

function specMetricKeys(specs: Record<string, Record<string, unknown>>): string[] {
  const seen = new Set<string>();
  const ordered: string[] = [];
  for (const k of SPEC_ORDER) {
    if (
      Object.values(specs).some((s) => k in s) &&
      !shouldHideDetailKey(k)
    ) {
      seen.add(k);
      ordered.push(k);
    }
  }
  const extras = new Set<string>();
  for (const s of Object.values(specs)) {
    for (const k of Object.keys(s)) {
      if (!seen.has(k) && !shouldHideDetailKey(k)) extras.add(k);
    }
  }
  ordered.push(...[...extras].sort());
  return ordered;
}

function sortedSpecKeys(
  raw: Record<string, unknown>,
): string[] {
  const specs = raw.specs;
  if (!specs || typeof specs !== "object") return [];
  const keys = Object.keys(specs as object).filter((k) => {
    const e = (specs as Record<string, unknown>)[k];
    return e && typeof e === "object";
  });
  return orderedSpecKeys(keys);
}

export function EnergyResultRowDetails({ row }: { row: RouteEnergyResultRow }) {
  const raw = (row.raw_result ?? {}) as Record<string, unknown>;
  const specKeys = sortedSpecKeys(raw);
  const rawSpecs = raw.specs;
  const specsByKey: Record<string, Record<string, unknown>> = {};
  if (rawSpecs && typeof rawSpecs === "object") {
    for (const sk of specKeys) {
      const entry = (rawSpecs as Record<string, unknown>)[sk];
      if (entry && typeof entry === "object") {
        specsByKey[sk] = entry as Record<string, unknown>;
      }
    }
  }
  const metricKeys = specMetricKeys(specsByKey);

  const summaryRows: [string, string][] = SUMMARY_FIELDS.map(([field, label]) => [
    label,
    formatDetailValue(field, row[field] as unknown),
  ]);

  return (
    <div className="space-y-3 bg-surface-base/60 px-3 py-3 sm:px-4">
      {summaryRows.length > 0 ? (
        <section>
          <CompactTable rows={summaryRows} />
        </section>
      ) : null}

      {metricKeys.length > 0 ? (
        <section>
          <SpecComparisonTable
            specKeys={specKeys}
            metricKeys={metricKeys}
            specs={specsByKey}
          />
        </section>
      ) : null}
    </div>
  );
}
