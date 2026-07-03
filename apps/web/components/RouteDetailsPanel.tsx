"use client";

import useSWR from "swr";
import {
  API_BASE_URL,
  readEnergySpec,
  type RouteEnergyResultRow,
} from "@/lib/api";
import { EnergyResultRowDetails } from "@/components/EnergyResultRowDetails";
import type { SelectedRouteSummary } from "./MapClient";

function secToHHMM(s: number): string {
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`;
}

type ScheduleStop = { stop_sequence: number; stop_id: string; stop_name: string };
type ScheduleTrip = {
  trip_id: string;
  direction_id: number | null;
  headsign: string | null;
  service_id: string;
  service_days: string;
  departures: Record<string, number>;
};
type RouteSchedule = {
  route_id: string;
  feed_import_id: string;
  stops: ScheduleStop[];
  trips: ScheduleTrip[];
  total_trips: number;
  truncated: boolean;
};

const scheduleFetcher = (url: string) => fetch(url).then((r) => {
  if (!r.ok) throw new Error(`${r.status}`);
  return r.json() as Promise<RouteSchedule>;
});

function ScheduleSection({ schedule }: { schedule: RouteSchedule }) {
  const firstStop = schedule.stops[0];
  if (!firstStop) return null;

  const departures: { seconds: number; trip: ScheduleTrip }[] = [];
  for (const trip of schedule.trips) {
    const s = trip.departures[firstStop.stop_id];
    if (s !== undefined) departures.push({ seconds: s, trip });
  }
  departures.sort((a, b) => a.seconds - b.seconds);

  const headways: number[] = [];
  for (let i = 1; i < departures.length; i++) {
    headways.push(Math.round((departures[i].seconds - departures[i - 1].seconds) / 60));
  }
  const minHeadway = headways.length ? Math.min(...headways) : null;
  const avgHeadway =
    headways.length
      ? Math.round(headways.reduce((a, b) => a + b, 0) / headways.length)
      : null;

  return (
    <div className="mt-6 border-t border-surface-border pt-5">
      <div className="flex items-baseline justify-between gap-2">
        <h4 className="text-xs font-semibold uppercase tracking-wider text-fg-muted">
          Stop-times schedule
        </h4>
        <span className="text-[10px] text-fg-muted">
          {schedule.total_trips} trip{schedule.total_trips !== 1 ? "s" : ""}
          {schedule.truncated ? ` (showing ${schedule.trips.length})` : ""}
        </span>
      </div>

      <div className="mt-3 flex flex-wrap gap-x-5 gap-y-2 rounded-md border border-surface-border bg-surface-base/40 px-3 py-2.5 text-xs">
        <div>
          <span className="text-fg-muted">Departures </span>
          <strong className="text-fg-display">{departures.length}</strong>
        </div>
        {minHeadway !== null && (
          <div>
            <span className="text-fg-muted">Min headway </span>
            <strong className="text-fg-display">{minHeadway} min</strong>
          </div>
        )}
        {avgHeadway !== null && (
          <div>
            <span className="text-fg-muted">Avg headway </span>
            <strong className="text-fg-display">{avgHeadway} min</strong>
          </div>
        )}
      </div>

      <div className="mt-3">
        <p className="text-[10px] text-fg-muted mb-1.5">
          Departures from <span className="font-medium text-fg-soft">{firstStop.stop_name}</span>
        </p>
        <div className="max-h-52 overflow-y-auto rounded border border-surface-border divide-y divide-surface-border text-[11px]">
          {departures.length === 0 ? (
            <p className="px-3 py-2 text-fg-muted">No departure times found.</p>
          ) : (
            departures.map(({ seconds, trip }, idx) => {
              const hw =
                idx > 0
                  ? Math.round((seconds - departures[idx - 1].seconds) / 60)
                  : null;
              return (
                <div
                  key={trip.trip_id}
                  className="flex items-center gap-3 px-3 py-1.5"
                >
                  <span className="w-12 tabular-nums font-mono text-fg-secondary">
                    {secToHHMM(seconds)}
                  </span>
                  {hw !== null && (
                    <span className="text-fg-muted">+{hw} min</span>
                  )}
                  {trip.headsign && (
                    <span className="truncate text-fg-muted">{trip.headsign}</span>
                  )}
                </div>
              );
            })
          )}
        </div>
      </div>
    </div>
  );
}

type Props = {
  route: SelectedRouteSummary | null;
  energy: RouteEnergyResultRow | null;
  energyLoaded: boolean;
  hasSucceededRun: boolean;
  catalogAgencyName?: string | null;
};

function fmt(
  value: number | null | undefined,
  opts: { digits?: number; suffix?: string } = {},
): string {
  if (value === null || value === undefined || !Number.isFinite(value))
    return "—";
  const formatted = value.toLocaleString(undefined, {
    minimumFractionDigits: opts.digits ?? 0,
    maximumFractionDigits: opts.digits ?? 0,
  });
  return opts.suffix ? `${formatted} ${opts.suffix}` : formatted;
}

function titleCase(s: string): string {
  return s.replace(/^./, (c) => c.toUpperCase());
}

function MetaCell({
  label,
  value,
}: {
  label: string;
  value: React.ReactNode;
}) {
  return (
    <div>
      <p className="text-[10px] font-medium uppercase tracking-wider text-fg-muted">
        {label}
      </p>
      <p className="mt-1 text-sm font-medium text-fg">{value ?? "—"}</p>
    </div>
  );
}

function compareBevVsDieselLocal(
  dieselKwh: number | null | undefined,
  bevKwh: number | null | undefined,
): { delta_kwh: number; pct: number } | null {
  if (dieselKwh == null || bevKwh == null) return null;
  if (!Number.isFinite(dieselKwh) || !Number.isFinite(bevKwh)) return null;
  if (dieselKwh <= 0) return null;
  const delta_kwh = dieselKwh - bevKwh;
  return { delta_kwh, pct: (100 * delta_kwh) / dieselKwh };
}

export function RouteDetailsPanel({
  route,
  energy,
  energyLoaded,
  hasSucceededRun,
  catalogAgencyName,
}: Props) {
  const scheduleUrl =
    route?.feed_import_id && route?.route_id
      ? `${API_BASE_URL}/route-schedule?feed_import_id=${encodeURIComponent(route.feed_import_id)}&route_id=${encodeURIComponent(route.route_id)}&max_trips=80`
      : null;
  const { data: schedule, isLoading: scheduleLoading } = useSWR<RouteSchedule>(
    scheduleUrl,
    scheduleFetcher,
  );

  if (!route) {
    return (
      <div className="rounded-lg border border-dashed border-surface-border bg-surface-raised p-6 text-center text-sm text-fg-muted">
        Click a route on the map to see FASTSim energy results and metadata.
      </div>
    );
  }

  const raw = energy?.raw_result ?? null;
  const isPlaceholder = !!(raw && (raw as { placeholder?: unknown }).placeholder);
  const diesel = readEnergySpec(raw, "diesel");
  const bev = readEnergySpec(raw, "bev");

  const dieselPerKm =
    diesel?.energy_per_km_kwh ?? energy?.energy_per_km_kwh ?? null;
  const dieselTotal = diesel?.energy_kwh ?? energy?.energy_kwh ?? null;
  const dieselCo2 = diesel?.co2_kg ?? energy?.co2_kg ?? null;
  const bevPerKm = bev?.energy_per_km_kwh ?? null;
  const bevTotal = bev?.energy_kwh ?? null;
  const distanceKmSim = energy?.distance_km ?? null;
  const distanceKmShape =
    route.max_shape_length_km !== undefined &&
    route.max_shape_length_km > 0
      ? route.max_shape_length_km
      : null;
  const distanceKm = distanceKmSim ?? distanceKmShape;

  const displayName =
    route.short_name?.trim() || route.route_id;
  const corridorLabel = route.long_name?.trim() || null;

  const name = displayName;
  const segment = route.route_market_segment
    ? titleCase(route.route_market_segment)
    : null;

  let energyState: "ok" | "no-run" | "no-row" | "placeholder" = "ok";
  if (!hasSucceededRun) energyState = "no-run";
  else if (energyLoaded && !energy) energyState = "no-row";
  else if (isPlaceholder) energyState = "placeholder";

  const vsDiesel = compareBevVsDieselLocal(dieselTotal, bevTotal);
  const agencyLabel = catalogAgencyName?.trim() || null;
  const ro =
    raw && typeof raw === "object" && "route_operations" in raw
      ? (raw as { route_operations?: Record<string, unknown> }).route_operations
      : null;

  const showEnergyVsDieselBar =
    energyState === "ok" &&
    energy &&
    !isPlaceholder &&
    dieselTotal != null &&
    bevTotal != null;

  return (
    <div className="rounded-lg border border-surface-border bg-surface-raised p-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-[10px] font-semibold uppercase tracking-wider text-fg-muted">
            Route name
          </p>
          <h3 className="mt-1 text-lg font-semibold tracking-tight text-fg-display">
            {name}
          </h3>
          <p className="mt-2 text-[10px] font-semibold uppercase tracking-wider text-fg-muted">
            Corridor / From–to (GTFS)
          </p>
          <p className="mt-1 text-sm text-fg-soft">
            {corridorLabel ?? (
              <span className="text-fg-muted">—</span>
            )}
          </p>
        </div>
        {segment ? (
          <span className="rounded-full border border-accent-muted/40 bg-accent/10 px-2.5 py-1 text-[10px] font-semibold uppercase tracking-wider text-accent-muted">
            {segment}
          </span>
        ) : null}
      </div>

      <div className="mt-5 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        <MetaCell label="Route ID" value={<code className="font-mono text-xs">{route.route_id}</code>} />
        {agencyLabel ? (
          <MetaCell label="Agency" value={<span>{agencyLabel}</span>} />
        ) : null}
        <MetaCell
          label="GTFS agency ID"
          value={
            route.agency_id ? (
              <code className="font-mono text-xs">{route.agency_id}</code>
            ) : (
              <span className="text-fg-muted">—</span>
            )
          }
        />
        <MetaCell
          label="Classification"
          value={segment ?? <span className="text-fg-muted">Unclassified</span>}
        />
        <MetaCell label="Trips" value={fmt(route.trip_count)} />
        <MetaCell label="Stops served" value={fmt(route.stop_count)} />
        <MetaCell
          label="GTFS route type"
          value={
            route.route_type !== null && route.route_type !== undefined
              ? String(route.route_type)
              : "—"
          }
        />
        <MetaCell
          label="Weekly trips (est.)"
          value={
            route.weekly_trips_estimated !== undefined &&
            route.weekly_trips_estimated > 0
              ? fmt(Math.round(route.weekly_trips_estimated))
              : "—"
          }
        />
        <MetaCell
          label="Shape length (max)"
          value={
            route.max_shape_length_km !== undefined &&
            route.max_shape_length_km > 0
              ? fmt(route.max_shape_length_km, { digits: 1, suffix: "km" })
              : "—"
          }
        />
        <MetaCell
          label="Distance hint (IBG)"
          value={
            route.distance_segment_hint
              ? route.distance_segment_hint.replace(/_/g, " ")
              : "—"
          }
        />
        <MetaCell
          label="Distance"
          value={
            distanceKm !== null ? (
              <span>
                {fmt(distanceKm, { digits: 2, suffix: "km" })}
                {distanceKmSim === null &&
                distanceKmShape !== null &&
                energy ? (
                  <span className="mt-1 block text-[11px] font-normal text-fg-muted">
                    From GTFS shape (FASTSim row missing distance)
                  </span>
                ) : null}
                {distanceKmSim !== null &&
                distanceKmShape !== null &&
                Math.abs(distanceKmSim - distanceKmShape) > 5 ? (
                  <span className="mt-1 block text-[11px] font-normal text-fg-muted">
                    Shape estimate {fmt(distanceKmShape, { digits: 1, suffix: "km" })}
                  </span>
                ) : null}
              </span>
            ) : (
              "—"
            )
          }
        />
        {route.feed_import_id ? (
          <MetaCell
            label="GTFS snapshot"
            value={
              <code className="break-all font-mono text-[10px] text-fg-subtle">
                {route.feed_import_id}
              </code>
            }
          />
        ) : null}
        {typeof ro === "object" &&
        ro &&
        ro.applied === true &&
        typeof ro.diesel_multiplier === "number" &&
        typeof ro.bev_multiplier === "number" ? (
          <MetaCell
            label="Ops adjustment"
            value={
              <span className="text-xs text-fg-soft">
                diesel ×{Number(ro.diesel_multiplier).toFixed(2)} · BEV ×
                {Number(ro.bev_multiplier).toFixed(2)}
              </span>
            }
          />
        ) : null}
      </div>

      <div className="mt-6 border-t border-surface-border pt-5">
        <div className="flex items-center justify-between gap-3">
          <h4 className="text-xs font-semibold uppercase tracking-wider text-fg-muted">
            FASTSim energy
          </h4>
        </div>

        {energyState === "no-run" ? (
          <p className="mt-3 text-sm text-fg-muted">
            No succeeded FASTSim run yet. Queue one from{" "}
            <span className="text-fg-subtle">Settings → Energy runs</span> to see
            diesel vs BEV comparisons here.
          </p>
        ) : energyState === "no-row" ? (
          <div className="mt-3 space-y-2 text-sm text-fg-muted">
            <p>
              No FASTSim energy results for this route.
            </p>
          </div>
        ) : (
          <>
            {energyState === "placeholder" ? (
              <p className="mt-3 text-xs text-amber-700 dark:text-amber-300">
                Showing SQL placeholder energy (FASTSim engine not available);
                BEV figures are not produced in this mode.
              </p>
            ) : null}
            {showEnergyVsDieselBar ? (
              <div className="mt-3 rounded-md border border-surface-border bg-surface-base/50 px-4 py-3 text-sm">
                <p className="text-[10px] font-semibold uppercase tracking-wider text-fg-muted">
                  Energy vs diesel (this route)
                </p>
                {vsDiesel != null &&
                (vsDiesel.pct > 0.05 || vsDiesel.pct < -0.05) ? (
                  <p
                    className={`mt-2 text-xl font-semibold tabular-nums tracking-tight ${
                      vsDiesel.pct > 0
                        ? "text-emerald-700 dark:text-emerald-300"
                        : "text-rose-700 dark:text-rose-300"
                    }`}
                  >
                    Δ{" "}
                    {vsDiesel.delta_kwh.toLocaleString(undefined, {
                      maximumFractionDigits: 1,
                      minimumFractionDigits: 1,
                    })}{" "}
                    kWh
                  </p>
                ) : (
                  <p className="mt-2 text-sm text-fg-subtle">~tie diesel vs BEV</p>
                )}
                <div className="mt-3 flex flex-wrap gap-x-6 gap-y-2 text-fg-secondary">
                <span>
                    BEV{" "}
                    <strong className="tabular-nums text-fg-display">
                      {fmt(bevTotal, { digits: 0, suffix: "kWh" })}
                    </strong>
                    <span className="ml-1 text-xs text-fg-muted">
                      ({fmt(bevPerKm, { digits: 2 })} kWh/km)
                    </span>
                  </span>
                  <span>
                    Diesel{" "}
                    <strong className="tabular-nums text-fg-display">
                      {fmt(dieselTotal, { digits: 0, suffix: "kWh" })}
                    </strong>
                    <span className="ml-1 text-xs text-fg-muted">
                      ({fmt(dieselPerKm, { digits: 2 })} kWh/km)
                    </span>
                  </span>
                </div>
              </div>
            ) : null}
            <div className={`grid gap-4 sm:grid-cols-2 ${showEnergyVsDieselBar ? "mt-4" : "mt-3"}`}>
            <div className="rounded-md border border-surface-border bg-surface-base/40 p-4">
                <p className="text-[10px] font-medium uppercase tracking-wider text-fg-muted">
                  Battery electric
                </p>
                <p className="mt-2 text-2xl font-semibold text-fg-display">
                  {fmt(bevPerKm, { digits: 2 })}
                  <span className="ml-1 text-xs font-medium text-fg-subtle">
                    kWh/km
                  </span>
                </p>
                <dl className="mt-3 space-y-1 text-xs text-fg-subtle">
                  <div className="flex justify-between">
                    <dt>Total energy</dt>
                    <dd className="text-fg-secondary">
                      {fmt(bevTotal, { digits: 0, suffix: "kWh" })}
                    </dd>
                  </div>
                  <div className="flex justify-between">
                    <dt>CO₂</dt>
                    <dd className="text-fg-secondary">
                      {bev?.co2_kg != null
                        ? fmt(bev.co2_kg, { digits: 1, suffix: "kg" })
                        : bevTotal !== null
                          ? "0 kg (tailpipe)"
                          : "—"}
                    </dd>
                  </div>
                </dl>
              </div>
              <div className="rounded-md border border-surface-border bg-surface-base/40 p-4">
                <p className="text-[10px] font-medium uppercase tracking-wider text-fg-muted">
                  Diesel
                </p>
                <p className="mt-2 text-2xl font-semibold text-fg-display">
                  {fmt(dieselPerKm, { digits: 2 })}
                  <span className="ml-1 text-xs font-medium text-fg-subtle">
                    kWh/km
                  </span>
                </p>
                <dl className="mt-3 space-y-1 text-xs text-fg-subtle">
                  <div className="flex justify-between">
                    <dt>Total energy</dt>
                    <dd className="text-fg-secondary">
                      {fmt(dieselTotal, { digits: 0, suffix: "kWh" })}
                    </dd>
                  </div>
                  <div className="flex justify-between">
                    <dt>CO₂</dt>
                    <dd className="text-fg-secondary">
                      {fmt(dieselCo2, { digits: 0, suffix: "kg" })}
                    </dd>
                  </div>
                </dl>
              </div>
            </div>
            {energy && energyState === "ok" && !isPlaceholder ? (
              <div className="mt-6 border-t border-surface-border pt-5">
                <h4 className="text-xs font-semibold uppercase tracking-wider text-fg-muted">
                  Full simulation output
                </h4>
                <p className="mt-1 text-[11px] text-fg-muted">
                  Scaling factors, energy, CO₂, and route-operation multipliers
                  (paths and internal IDs omitted).
                </p>
                <div className="mt-3 overflow-hidden rounded-lg border border-surface-border">
                  <EnergyResultRowDetails row={energy} />
                </div>
              </div>
            ) : null}
          </>
        )}
      </div>

      {/*{scheduleLoading && (
        <div className="mt-6 border-t border-surface-border pt-5">
          <p className="text-[11px] text-fg-muted">Loading schedule…</p>
        </div>
      )}
      {!scheduleLoading && schedule && (
        <ScheduleSection schedule={schedule} />
      )} */}
    </div>
  );
}
