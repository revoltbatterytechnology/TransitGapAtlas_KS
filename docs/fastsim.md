# Transit energy modelling with FASTSim

The PoC pairs the National Renewable Energy Lab's
[FASTSim](https://github.com/NatLabRockies/fastsim) drive-cycle simulator with
GTFS-derived route metrics. **Scope:** 40-foot transit buses only (diesel and
battery-electric). Smaller modes (vans, cutaways) are deliberately not modelled.

## End-to-end pipeline

```mermaid
flowchart LR
  subgraph DB [PostGIS]
    shapes[(routes × shapes)]
    trip_schedule[(trips + stop_times)]
  end
  subgraph CTE [route_distances CTE]
    rsl[route_shape_lengths]
    rd[route_distance = MAX of distinct shape lengths]
  end
  subgraph Sim [FASTSim baseline cache]
    baseline[SimDrive once per vehicle+cycle]
    scale[scale baseline energy by route_distance_km]
  end
  subgraph Ops [GTFS operations]
    metrics[stops_per_km · avg_schedule_speed_kmh]
    mult[diesel/BEV multipliers + dwell]
  end
  shapes --> rsl --> rd --> scale
  baseline --> scale
  trip_schedule --> metrics --> mult
  scale --> mult
  mult --> result[(route_energy_results)]
```

Code map:

- [`apps/api/app/services/energy.py`](../apps/api/app/services/energy.py) —
  orchestrates a `fastsim_runs` row end-to-end.
- [`apps/api/app/services/route_distances.py`](../apps/api/app/services/route_distances.py)
  — single source of truth for per-route shape lengths.
- [`apps/api/app/services/fastsim_energy.py`](../apps/api/app/services/fastsim_energy.py)
  — wraps FASTSim, caches the baseline, returns Joules + diagnostics.
- [`apps/api/app/services/route_operations_metrics.py`](../apps/api/app/services/route_operations_metrics.py)
  — GTFS-derived `stops_per_km` / schedule speed multipliers.
- [`apps/api/app/services/fastsim_specs.py`](../apps/api/app/services/fastsim_specs.py)
  — resolves diesel + BEV YAML vehicle references from config / env.

## How `distance_km` is computed (and why it matters)

GTFS routes have many trips that reuse a small set of shapes (typically one
shape per direction plus seasonal variants). A naive
`SUM(ST_Length(shape::geography))` over `routes → trips → shapes` multiplies the
route length by the trip count, which made the PoC report Kansas urban routes
in the **thousands** of kilometres.

The fix lives in
[`route_distances.py`](../apps/api/app/services/route_distances.py): a single
CTE produces one row per `(route_id, shape_id)` and then takes `MAX` to pick the
longest one-way shape per route. That value is what every consumer now uses:

- `route_energy_results.distance_km`
- `route_operations_metrics.distance_km`
- The SQL placeholder fallback (no FASTSim wheel installed).

A regression test in
[`tests/test_route_distances_sql.py`](../apps/api/tests/test_route_distances_sql.py)
pins the CTE so the fanout bug can't sneak back in.

## FASTSim baseline + scaling

`_baseline()` is `@lru_cache`'d on `(vehicle_ref, cycle_resource)` — one
SimDrive walk per process. For each route, the helper computes
`scale = route_distance_km * 1000 / cycle_distance_m` and multiplies the
terminal energy series. Diagnostics on `raw_result`:

- `fastsim`, `vehicle_ref`, `cycle_resource`, `drivetrain`.
- `baseline_cycle_distance_m`, `baseline_energy_joules`, `scale_vs_baseline`.
- `route_operations.{stops_per_km, avg_schedule_speed_kmh, diesel_multiplier, bev_multiplier, metrics_available}`.

## GTFS-derived multipliers

[`route_energy_operation_multipliers`](../apps/api/app/services/route_operations_metrics.py)
turns `stops_per_km` and `avg_schedule_speed_kmh` into bounded diesel / BEV
multipliers, with a softer BEV penalty to reflect regen. Bounds keep results in
`[0.75, 1.62]` (diesel) / `[0.75, 1.52]` (BEV) so a single noisy GTFS row can't
distort the table.

## Accuracy upgrade paths

| Improvement | Required inputs | Already in DB? |
| ----------- | -------------- | -------------- |
| **Route-specific speed/time trace** | per-trip time-distance series | Partially — derive from `stop_times` + shapes |
| **Synthetic cycle per route** | Build FASTSim `Cycle` from scheduled segment speeds + dwell | Yes — same GTFS data |
| **Preset cycles per market segment** | Map intercity vs urban to different `Cycle` CSVs | Yes — `routes.semantic.ai_route_market.segment` |
| **Terrain / grade** | Elevation along shape | No — needs external DEM (e.g. USGS) |
| **HVAC + auxiliary loads** | Passenger counts, climate | No — typically out of GTFS |
| **Validation** | Telematics / fuel logs | External |

Recommended order: **(1)** verify distance integrity (done — see fix above);
**(2)** expose `route_operations` diagnostics in the UI so analysts know which
routes had thin GTFS; **(3)** prototype synthetic cycles from `stop_times` and
compare; **(4)** add per-segment preset cycles before chasing DEM terrain.

## Operational notes

- `use_fastsim: false` in `config_snapshot` runs a deterministic SQL stub
  (`_run_placeholder_sql_energy`). Useful when FASTSim isn't installed but you
  still want a sanity baseline.
- `route_ops_default_dwell_sec` defaults to 25 s/stop; override via config.
- `use_route_operations_adjustment: false` disables the GTFS multipliers
  entirely (energy = raw FASTSim baseline × mileage).
- Co2 defaults to `0.40 kg/kWh`; override with `co2_kg_per_kwh` per run.

## Troubleshooting: `Failed to meet speed trace`

If `fastsim_runs.error_log` contains `RuntimeError` / `Failed to meet speed trace`
from `fastsim-core` / `simdrive.rs`, FASTSim’s physics could not match the CSV
speed profile: the cycle asked for more **tractive power** than the vehicle
model allows at that timestep (`pwr_prop_fwd_max` vs `pwr_tractive_for_cyc`).

Typical causes in this repo:

1. **Aggressive synthetic cycle** — the bundled OCTA-like CSV accelerates quickly;
   regenerate a milder trace with `python -m app.scripts.build_octa_like_cycle`
   after editing dwell/accel durations in that script.
2. **Vehicle template limits** — increase `Conv.fc.pwr_out_max_watts` (or lighten
   mass / road-load coefficients) in
   [`data/fastsim_vehicles/`](../apps/api/data/fastsim_vehicles/) so the nominal
   bus matches the cycle.
3. **Stale baseline cache** — `_baseline()` in
   [`fastsim_energy.py`](../apps/api/app/services/fastsim_energy.py) is LRU-cached on
   `(vehicle_ref, cycle_resource)` per API process; restart workers after changing
   vehicle YAMLs or replacing the cycle file.

[`energy.py`](../apps/api/app/services/energy.py) catches FASTSim failures, logs a
warning, writes `fastsim_warning: …` on the run row, and continues with SQL
placeholder energies so imports are not left half-finished.
