# Database structure

PostGIS 16 / PostgreSQL 16. All geometry columns use `SRID=4326` and ship with
GiST spatial indexes from the very first migration. Primary keys for
application-owned rows are UUIDs; GTFS identifiers (`route_id`, `trip_id`,
`stop_id`, `shape_id`) live as text under composite uniqueness with
`feed_id`.

The ORM lives in [`apps/api/app/db/models.py`](../apps/api/app/db/models.py)
and is grouped into layers (matching the comment banners in that file):

0. **Geography reference** — `states` (USPS + FIPS + bbox catalog).
1. **Tenancy** — `organizations`, `app_settings` (persisted UI/gap-analysis
   config), `users`.
2. **Feeds & ingestion** — `feeds` (formerly `agency_feeds`), `feed_imports`,
   plus normalized companion tables (`agencies` (formerly
   `agency_catalog_entries`), `pois`, `census_areas`, `canonical_routes`) and
   the on-demand agency geo cache (`agency_geo_snapshots`,
   `agency_geographies`).
3. **GTFS core** — `routes`, `stops`, `trips`, `stop_times`, `shapes`,
   `calendar`, `calendar_dates`. `routes.agency_id` is a UUID FK to
   `agencies.id`, resolved during ingest from the GTFS `agency_id` string.
4. **Demographics & equity** — `census_geographies`, `census_indicators`,
   `health_indicators` (CDC PLACES), `tract_metrics` (materialized +
   derived operational/need scores per tract).
5. **Analytics** — `analysis_runs`, `service_buffers`, `gap_findings`,
   `block_group_gap_findings`, `taz_gap_findings`.
6. **Energy (FASTSim)** — `vehicle_templates`, `fastsim_runs`,
   `route_energy_results`.
7. **AI outputs** — `llm_insight_runs`, `insights`, `kpi_tract_connectivity`,
   `data_anomalies`.
8. **TAZ** (visualization overlay only) — `taz_geographies`.
8b. **Service corridor destination layers** — `destinations` (general
    planning POIs) and `critical_infrastructure` (hospitals, emergency
    services — kept on a separate table so its weights never mix into the
    general destination score).
9. **Shared async jobs** — `async_jobs` (unified status/progress/retry/chain
   record for every background job kind: ingest, compute, derive).
10. **Equity weight profiles** — `equity_weight_profiles` (AI4 suggestions;
    never auto-applied — see `POST /insights/equity-profiles/{id}/apply`).
11. **r5py-backed accessibility analytics** — `employment_workplaces` (LEHD
    WAC jobs), `accessibility_runs`, `accessibility_findings`,
    `isochrone_layers`.

## ER diagram (high level)

```mermaid
erDiagram
    states ||--o{ organizations : "default_state_fips"
    states ||--o{ feeds : ""
    states ||--o{ agencies : ""
    states ||--o{ taz_geographies : ""

    organizations ||--o{ users : ""
    organizations ||--o{ feeds : ""
    feeds ||--o{ feed_imports : ""
    feeds ||--o{ agencies : "optional link"

    feed_imports ||--o{ pois : ""
    feed_imports ||--o{ census_areas : ""
    feed_imports ||--o{ canonical_routes : ""
    feed_imports ||--o{ routes : ""
    feed_imports ||--o{ stops : ""
    feed_imports ||--o{ trips : ""
    feed_imports ||--o{ stop_times : ""
    feed_imports ||--o{ shapes : ""
    feed_imports ||--o{ calendar : ""
    feed_imports ||--o{ calendar_dates : ""
    feed_imports ||--o{ data_anomalies : ""

    routes }o--|| feeds : ""
    trips }o--|| feeds : ""
    stop_times }o--|| feeds : ""
    stops }o--|| feeds : ""
    shapes }o--|| feeds : ""
    routes }o--o| agencies : "agency_id"

    census_geographies ||--o{ census_indicators : ""
    census_geographies ||--o{ health_indicators : ""

    analysis_runs ||--o{ gap_findings : ""
    analysis_runs ||--o{ block_group_gap_findings : ""
    analysis_runs ||--o{ taz_gap_findings : ""
    analysis_runs ||--o{ service_buffers : "optional"
    analysis_runs ||--o{ llm_insight_runs : "optional"
    analysis_runs ||--o{ tract_metrics : ""

    fastsim_runs }o--|| feed_imports : "optional"
    fastsim_runs }o--|| vehicle_templates : "optional"
    fastsim_runs ||--o{ route_energy_results : ""

    feed_imports ||--o{ agency_geo_snapshots : ""
    agency_geo_snapshots ||--o{ agency_geographies : ""
    agencies ||--o{ agency_geographies : ""

    llm_insight_runs ||--o{ insights : ""
    llm_insight_runs ||--o{ kpi_tract_connectivity : ""
    llm_insight_runs ||--o{ equity_weight_profiles : "source_llm_run_id, optional"

    accessibility_runs ||--o{ accessibility_findings : ""
    accessibility_runs ||--o{ isochrone_layers : ""
    accessibility_runs }o--o| async_jobs : "async_job_id"

    async_jobs ||--o{ async_jobs : "parent_job_id"
```

## Key constraints worth remembering

- GTFS uniqueness is **per `(feed_id, feed_import_id, gtfs_id)`** —
  multiple historical imports can coexist for the same feed.
- `feed_imports.bbox` is a `POLYGON(4326)` covering all parsed shapes/stops,
  used by ingest audit + region trimming.
- `feed_imports.feed_start_date` / `feed_end_date` and
  `metadata_json["feed_info"]` are populated from `feed_info.txt` during ingest
  (publisher name/url, language, version, service window).
- `agencies` are matched to GTFS operators by `(feed_id, gtfs_agency_id)` first,
  then by normalized name; `gtfs_agency_id` is unique per feed where not null.
- `census_indicators` / `health_indicators` are keyed by
  `(census_geography_id, vintage, source)` so the same tract can store
  multiple ACS/PLACES vintages side by side.
- `tract_metrics` is unique per `(state_fips, geoid, analysis_run_id)` —
  each gap-analysis run gets its own materialized tract snapshot; source
  columns come from `POST /tract-metrics/compute`, derived score columns from
  `POST /tract-metrics/derive`.
- `route_energy_results` enforces `(fastsim_run_id, route_id)` uniqueness for
  idempotent FASTSim re-runs.
- `agency_geo_snapshots` is unique per `(feed_import_id, census_year)` and is
  invalidated (deleted) when a feed is re-ingested; `agency_geographies` is
  unique per `(snapshot_id, agency_id, geo_type, geoid)`.
- `taz_geographies` is unique per `(state_fips, taz_id, vintage, source)`;
  TAZ is a **display-only overlay** — tracts remain the canonical analytics
  unit (see [`region-scope.md`](region-scope.md)).
- `destinations` / `critical_infrastructure` are each unique per
  `(state_fips, source, external_id)`, so re-running an ingest job upserts
  rather than duplicates.
- `employment_workplaces` (LEHD WAC) is unique per `(geoid, geo_type,
  vintage)`; `geo_type` is `block group` (12-digit GEOID) or `tract`
  (11-digit).
- `async_jobs` is the single source of truth for background-job status across
  every ingest/compute/derive flow (`kind` values include `census_ingest`,
  `taz_ingest`, `employment_ingest`, `places_ingest`,
  `destinations_ingest`, `accessibility_run`, `tract_metrics_compute`).
  `parent_job_id` / `child_job_ids` chain related jobs (e.g. an accessibility
  run queued from the post-import auto-chain).
- `equity_weight_profiles.status` starts at `"suggested"` and is never
  auto-applied — only `POST /insights/equity-profiles/{id}/apply` flips it
  and stamps `applied_at`.
- `county_adjacency_edges` (from `0019_insight_spatial_perf`) is a raw SQL
  cache table with **no ORM model** — `(state_fips, county_a, county_b)`
  undirected pairs used by
  [`insights_data_prep.py`](../apps/api/app/services/insights_data_prep.py)
  for "adjacent county" comparisons. It falls back to a live tract-union
  geometry query when empty, since the PoC has no standalone county polygon
  table.

## Alembic chain

Migrations in [`apps/api/alembic/versions/`](../apps/api/alembic/versions/):

| Revision | Adds |
| -------- | ---- |
| `0001_extensions_tenancy_feeds_gtfs` | PostGIS, tenancy, feeds + ingest, GTFS core |
| `0002_demographics` | Census geographies + indicators |
| `0003_analytics_energy_ai` | Gap analyses, FASTSim, LLM, anomalies |
| `0004_pipeline_pois_census_canonical` | Canonical pipeline output tables |
| `0005_agency_catalog` | Operator catalog (CSV-backed) |
| `0006_drop_agency_feed_service_type` | Schema cleanup |
| `0007_gtfs_unique_per_feed_import` | Tighten GTFS uniqueness |
| `0008_route_energy_result_unique_per_run` | Idempotent energy upserts |
| `0009_states_taz_jobs` | `states` catalog, `taz_geographies`, `async_jobs` |
| `0010_taz_gap_findings` | `taz_gap_findings` overlay |
| `0011_block_group_gap_findings` | `block_group_gap_findings` overlay |
| `0012_destinations_and_critical_infrastructure` | `destinations`, `critical_infrastructure` |
| `0013_r5_accessibility` | `employment_workplaces`, `accessibility_runs`, `accessibility_findings`, `isochrone_layers` |
| `0014_source_derived_indicators` | Split source vs. derived columns on `census_indicators` |
| `0015_poc_multi_tenant` | `organizations`/`users` tenant scoping wired onto feeds, runs |
| `0016_kpi_tract_connectivity` | `kpi_tract_connectivity` |
| `0017_split_travel_time` | Split combined travel time into transit/walking components |
| `0018_feeds_agencies_rename` | Rename `agency_feeds`→`feeds`, `agency_catalog_entries`→`agencies`, `agency_feed_id`→`feed_id`; `routes.agency_id` UUID FK; `agency_geo_snapshots` + `agency_geographies` cache tables |
| `0019_insight_spatial_perf` | GiST indexes on `shapes`/`canonical_routes`/`stops` geometry; new `county_adjacency_edges` cache table |
| `0020_veteran_indicators` | Veteran population raw + derived columns on `census_indicators` |
| `0021_transit_connectivity_score` | `tract_metrics.transit_connectivity_score` |
| `0022_emergency_critical_types` | Reclassifies `critical_infrastructure` rows from a generic `emergency` type into `police`/`fire_station`/`ambulance_station` |
| `0023_app_settings` | `app_settings` key/value store |

Run `make migrate` (or `alembic upgrade head` inside the API container) after
checkout to materialise the schema.

## Future schema work for region preferences

The frontend stores the active region preset in `localStorage` (no auth in the
PoC). When sign-in lands, persist it server-side. Two options:

- **Per-org default:** add `organizations.default_region JSONB` (one preset
  blob per tenant). Smallest migration.
- **Reusable presets table:** new `region_presets(id, slug, label, bbox, …)`
  with optional `user_id` / `organization_id` FK for saved custom regions.

Until then, keep the Python source of truth in
[`apps/api/app/constants/regions.py`](../apps/api/app/constants/regions.py) and
hand-sync with [`apps/web/lib/regions.ts`](../apps/web/lib/regions.ts).
