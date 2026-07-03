# API reference

FastAPI service in [`apps/api`](../apps/api). Interactive docs live at
[`/docs`](http://localhost:8000/docs) when the stack is running locally; the
OpenAPI schema is at [`/openapi.json`](http://localhost:8000/openapi.json).

CORS is allowed for the origins in `API_CORS_ORIGINS` (defaults to
`http://localhost:3000`). Most long-running mutations return `202 Accepted`
and process in a FastAPI `BackgroundTasks` worker (a couple — accessibility
runs and the equity-profile follow-up re-score — instead use a daemon
`threading.Thread`); the run/job row stores `status` so the dashboard can
poll. A handful of simple mutations (`POST /census/derive`,
`POST /places/derive`, `POST /tract-metrics/derive`, `POST /anomalies/scan`,
most `DELETE`s) run synchronously and return `200`/`204` directly. Every
async flow also creates a row in the unified `async_jobs` table — see
[Async jobs](#async-jobs) below.

## Endpoint map

### Platform, jobs, logs

| Method | Path | Purpose |
| ------ | ---- | ------- |
| `GET` | `/health` | Liveness ping. |
| `GET` | `/health/db` | DB + PostGIS version probe. |
| `GET` | `/health/integrations` | Reports whether `CENSUS_API_KEY` is configured and the active `census_acs_vintage`. |
| `GET` | `/health/services` | Aggregated platform health: API/DB status, census config, and per-service row counts. |
| `GET` | `/jobs` | Lists `async_jobs` rows (newest first). Filters: `kind`, `status`, `state_fips`, `parent_job_id`; paginated via `limit` (1–200)/`offset`. |
| `GET` | `/jobs/{job_id}` | One async job (status, progress, result, parent/child IDs). |
| `GET` | `/jobs/{job_id}/logs` | Tails the job's NDJSON log file (`{DATA_DIR}/logs/job_{job_id}.ndjson`); `tail` (1–5000, default 400). |
| `GET` | `/logs/read` | Tails pipeline / pipeline_detail / ingest_sources / census_ingest / insights / gap_analysis / energy NDJSON logs. Requires `log_kind`; `feed_import_id` (pipeline kinds) or `run_id` (insights/gap_analysis/energy) as applicable; paginated via `offset`/`limit`. |

### Reference data & settings

| Method | Path | Purpose |
| ------ | ---- | ------- |
| `GET` | `/states` | Seeded state catalog (`code`, `fips`, `name`, `is_default`, `bbox`). Optional `default_only=true`. |
| `GET` | `/states/{code}` | One state by USPS code or 2-digit FIPS. |
| `GET` | `/organizations` | Seeded tenant catalog (`id`, `name`, `slug`, `default_state_fips`). |
| `GET` | `/settings/gap-analysis` | Persisted gap-analysis filter config (map center/radius, weights, thresholds). |
| `PUT` | `/settings/gap-analysis` | Saves the gap-analysis filter config used by the post-import auto-analysis chain. |
| `GET` | `/settings/gap-scope` | Persisted analytics scope (`{kind: "feed_id" \| "feed_import_id", value}`) or `null`. |
| `PUT` | `/settings/gap-scope` | Saves or clears the analytics scope. |

### Census & demographics

| Method | Path | Purpose |
| ------ | ---- | ------- |
| `GET` | `/census` | `CensusDbInfo` for a state: tract summary, vintage counts, completeness warnings. Requires `state_fips`; optional `vintage`. |
| `GET` | `/census/counties/{county_fips}` | ACS county-level demographics; optional `vintage`. |
| `GET` | `/census/geographies/{geoid}` | Tract or block-group demographics. Requires `state_fips`; optional `vintage`, `geo_type` (`tract`\|`block group`). |
| `POST` | `/census/ingest` | Queues ACS5 + TIGER ingest (`state_fips`, `vintage`, `overwrite`, `include_geometry`, `dry_run`). **202**. |
| `GET` | `/census/ingest/runs` | Lists census ingest jobs. Filters `state_fips`, `status`, `limit`/`offset`. |
| `GET` | `/census/ingest/runs/{job_id}` | One census ingest job. |
| `DELETE` | `/census/ingest/runs/{job_id}` | Deletes the job record; `purge_data=true` also removes that state+vintage's census rows (409 if the job is still active or a newer job exists). |
| `POST` | `/census/derive` | **Synchronous** recompute of derived indicators (pct/score columns) for a state. Query `state_fips` (required), `vintage`. |
| `GET` | `/census/choropleth` | GeoJSON choropleth for tracts or counties. Requires `state_fips`; `metric` (`population_density`\|`population`\|`mobility_need`), `geo_type` (`tract`\|`county`), `vintage`. |

### GTFS feeds & imports

| Method | Path | Purpose |
| ------ | ---- | ------- |
| `GET` | `/feeds` | List registered GTFS feeds (each row includes `route_count` + latest import status/id/timestamp). Filters `state_fips`; tenant-scoped by `organization_id`. |
| `POST` | `/feeds` | Register a new feed (`name`, `short_name`, `state_fips`, `gtfs_url`, `license_notes`, `contact_email`). **201**. |
| `GET` | `/feeds/{feed_id}` | Single feed (raw row; `route_count`/latest-import fields default to 0/null — use the list endpoint for enriched data). |
| `DELETE` | `/feeds/{feed_id}` | Delete feed + cascade (imports, GTFS rows, FASTSim runs, on-disk ZIPs). |
| `GET` | `/feeds/imports` | Paginated list of every feed import across feeds (live `routes_count`/`stops_count`/`shapes_count`, plus linked `agencies`). Filters `state_fips`, `limit` (1–500)/`offset`. |
| `GET` | `/feeds/{feed_id}/imports` | Imports for one feed (same enriched shape; no pagination). |
| `POST` | `/feeds/{feed_id}/imports` | Queue an ingest (JSON `{"source_uri": ...}`, empty `{}` to reuse the feed's `gtfs_url`, or multipart ZIP upload). **202**. |
| `POST` | `/feeds/imports/{import_id}/reload` | Re-run the pipeline (`scope=pipeline`, default) or the full GTFS parse (`scope=gtfs`). Returns `{import_id, scope, status: "queued"}`. **202**. |
| `DELETE` | `/feeds/imports/{import_id}` | Delete one import + its GTFS rows, linked FASTSim runs, and on-disk ZIP. |
| `GET` | `/feeds/imports/{import_id}/agencies` | Agencies linked to one import, with per-agency `route_count`. |
| `GET` | `/feeds/imports/{import_id}/chain` | Post-ingest auto-chain status (`import` → `gap_statewide` → `accessibility` → `ai_insights` → `energy` nodes) for one import. |
| `GET` | `/feeds/imports/active-chain` | The most recent in-progress/non-dismissed chain across imports, or `null`. Optional `state_fips`. |
| `POST` | `/feeds/imports/{import_id}/chain/dismiss` | Marks an import's auto-chain banner dismissed. |
| `POST` | `/feeds/imports/{import_id}/chain/stop` | Cancels queued/running chain steps and their linked analysis/energy runs. |

### Agencies (operator catalog)

| Method | Path | Purpose |
| ------ | ---- | ------- |
| `GET` | `/agencies` | Operator catalog rows (`agencies`, CSV-backed). Filters `state_fips`, `feed_id`, `feed_import_id` (adds per-import `route_count`); `limit` (default 500, max 2000)/`offset`. |
| `PATCH` | `/agencies/{entry_id}` | Link/unlink a catalog row to a `feed` and/or rename it. |
| `DELETE` | `/agencies/{entry_id}` | Delete a catalog row. **409** if routes are still linked (unlink the feed first). |
| `POST` | `/agencies/import` | Bulk-upload a catalog CSV (multipart `file`); upserts by agency name. Returns row counts + up to 50 error lines. |
| `GET` | `/agencies/geo` | Cached county/tract → agency coverage cards for the Energy module. Requires `feed_import_id` + `census_year`; optional `state_fips`, `county_fips`, `tract_geoid`. Computes on first call per `(feed_import_id, census_year)` and caches. |

### Transit map data

| Method | Path | Purpose |
| ------ | ---- | ------- |
| `GET` | `/routes` | Route shapes as GeoJSON, with trip/stop counts and market-segment metadata. Accepts `bbox`, `feed_id`, `feed_import_id`, `state_fips`, `agency_id`, `county_fips`+`tract_geoid` (require `feed_import_id`+`census_year`), `census_year`, `limit`. |
| `GET` | `/stops` | Stops as GeoJSON, with visit/route counts and `importance_tier`. Accepts `bbox`, `feed_id`, `feed_import_id`, `state_fips`, `limit`. |
| `GET` | `/route-schedule` | Stop-times schedule for one route. Requires `feed_import_id`, `route_id`; optional `max_trips`. Returns `{stops, trips, total_trips, truncated}`. |

### TAZ geographies (visualization overlay)

| Method | Path | Purpose |
| ------ | ---- | ------- |
| `POST` | `/geographies/taz/ingest` | Queues TAZ polygon ingest from ArcGIS/TIGERweb (`state_fips`, `vintage`, optional `service_url`/`arcgis_item_id`/`source`, `overwrite`, `dry_run`). **202**. |
| `GET` | `/geographies/taz` | GeoJSON FeatureCollection of TAZ polygons for map overlay. Filters `state_fips`, `vintage`, `bbox`, `limit` (default 5000). |
| `GET` | `/geographies/taz/summary` | Per-state polygon counts grouped by `state_fips`/`vintage`/`source`. |

### Employment (LEHD)

| Method | Path | Purpose |
| ------ | ---- | ------- |
| `POST` | `/employment/ingest` | Queues LEHD WAC jobs ingest (`state_fips`, `vintage`, optional `source_url`, `geo_type`: `block group`\|`tract`). **202**. |
| `DELETE` | `/employment/ingest/runs/{job_id}` | Deletes the ingest job and its loaded rows (409 if active). |
| `GET` | `/employment/summary` | Aggregate stats (`total_jobs`, row counts, `by_state`). Filters `state_fips`, `geo_type`. |
| `GET` | `/employment/centroids` | Block-group/tract centroids with job counts, used as r5py destinations. Requires `state_fips`; optional `geo_type`, `vintage`, `limit` (default 10000). |

### Destinations & critical infrastructure

| Method | Path | Purpose |
| ------ | ---- | ------- |
| `POST` | `/destinations/ingest` | Queues POI ingest from CMS/HIFLD/OSM (`state_fips`, `population_min`, plus a `source` or `enable_cms`/`enable_hifld`/`enable_osm` flags). Writes to both `destinations` and `critical_infrastructure`. **202**. |
| `DELETE` | `/destinations/ingest/jobs/{job_id}` | Deletes an ingest job; `purge_data=true` also removes the POIs it loaded (409 if active). |
| `GET` | `/destinations/summary` | Planning-destination counts by `type` for a state; optional `county_fips`. |
| `GET` | `/destinations` | Paginated destination rows. Filters `state_fips`, `type`, `limit`/`offset`. |
| `GET` | `/destinations/geojson` | Planning destinations as GeoJSON points. Filters `state_fips`, `type`, `bbox`, `limit`. |
| `DELETE` | `/destinations/pois/by-type` | Bulk delete destinations by `type` (required), optional `layer`, `source`, `state_fips`. |
| `DELETE` | `/destinations/{destination_id}` | Delete one destination row. **204**. |
| `GET` | `/critical-infrastructure/summary` | Critical-infrastructure counts by `type`; optional `county_fips`. |
| `GET` | `/critical-infrastructure/coverage` | Live corridor-coverage KPI for critical facilities (`state_fips`, `county_fips`, `buffer_m`). |
| `GET` | `/critical-infrastructure/geojson` | Critical infrastructure as GeoJSON points. Filters `state_fips`, `county_fips`, `type`, `bbox`, `limit`. |

### Gap analyses

| Method | Path | Purpose |
| ------ | ---- | ------- |
| `POST` | `/analyses/gap` | Queue a gap analysis (`feed_ids` or `feed_import_id`, `state_fips`, `buffer_meters`, weights, `demographics_vintage`, health-priority flags). **202**. |
| `GET` | `/analyses` | Paginated analysis runs. Filters `kind`, `status`, `feed_import_id`, `state_fips`, `limit`/`offset`; tenant-scoped. |
| `GET` | `/analyses/{run_id}` | One analysis run (`status`, `params`, `summary`). |
| `GET` | `/analyses/{run_id}/summary` | Gap dashboard KPI snapshot (tract/county counts, severity breakdown, top tracts, block-group rollup). Geo-scoped via `county_fips`/`tract_geoid`/`geoid`. |
| `GET` | `/analyses/{run_id}/gaps` | Tract gap polygons as GeoJSON. Geo scope + `severity`, `score_min`, `limit`. |
| `GET` | `/analyses/{run_id}/gaps/block_groups` | Block-group gap polygons as GeoJSON. Same scope/filter params. |
| `GET` | `/analyses/{run_id}/gaps/counties` | County rollup polygons (from `census_geographies`). Same scope/filter params, `limit` default 200. |
| `GET` | `/analyses/{run_id}/gaps/hex` | Visualization-only hex aggregation overlay (not a canonical unit). `cell_meters`, `severity`, `county_fips`. |
| `DELETE` | `/analyses/{run_id}` | Delete an analysis run + cascade findings + NDJSON log. **204**. |

Shared gap-scope query params (`summary`, `gaps`, `gaps/block_groups`, `gaps/counties`): `county_fips` (5 digits), `tract_geoid` (11 digits), `geoid` (12-digit block group) — must be consistent with each other if more than one is set.

### Tract metrics & tract profile

| Method | Path | Purpose |
| ------ | ---- | ------- |
| `POST` | `/tract-metrics/compute` | Queues materialization of operational source columns (`state_fips`, `analysis_run_id`, optional `accessibility_run_id`). **202**. |
| `DELETE` | `/tract-metrics/runs/{job_id}` | Deletes a compute job + its `tract_metrics` rows (409 if still active). |
| `POST` | `/tract-metrics/derive` | **Synchronous** scoring of frequency/connectivity/need/coverage from the computed source columns. Requires `state_fips`, `analysis_run_id`. |
| `GET` | `/tracts/{geoid}/profile` | Composite tract profile: gap, demographics, health, operational, energy, and AI-analysis blocks. Requires `state_fips`; optional `analysis_run_id`, `accessibility_run_id`, `demographics_vintage`. |

### CDC PLACES health indicators

| Method | Path | Purpose |
| ------ | ---- | ------- |
| `POST` | `/places/ingest` | Queues CDC PLACES tract-level health ingest (`state_fips`, optional `release_year`); auto-runs derive in the same job. **202**. |
| `DELETE` | `/places/ingest/runs/{job_id}` | Deletes the job + loaded `health_indicators` rows (409 if active). |
| `GET` | `/places/info` | Summary for a state (`indicator_count`, `tract_count`, `latest_release_year`). Requires `state_fips`. |
| `POST` | `/places/derive` | **Synchronous** re-derive of health indicator scores for a state. Requires `state_fips`; optional `vintage`. |

### Energy (FASTSim)

| Method | Path | Purpose |
| ------ | ---- | ------- |
| `GET` | `/energy/fastsim-resources` | Resolved FASTSim vehicle/cycle file paths on disk. |
| `GET` | `/energy/results` | Paginated `route_energy_results`. `all_runs` defaults `true` (spans every succeeded run for the snapshot); pass `fastsim_run_id` to pin one run (enables `fleet_totals`). Also accepts `route_id`, `feed_import_id`, `state_fips`, geo filters (`feed_id`, `agency_id`, `county_fips`+`census_year`, `tract_geoid`+`census_year`), `limit`/`offset`. |
| `POST` | `/energy/runs` | Queue a FASTSim run (`feed_id` or `feed_import_id` or `route_ids`, plus optional `vehicle_template_id`, `fastsim_cycle_resource`, `fastsim_vehicle_specs`). Idempotent — an existing queued/running run for the same config is returned as-is. **202**. |
| `POST` | `/energy/runs/statewide` | Queues one run per latest succeeded import in a state. Requires `state_fips`. **202**, returns `list[EnergyRunRead]`. |
| `GET` | `/energy/runs` | Recent FASTSim runs, enriched with `routes_count`. Filters `feed_id`, `feed_import_id`, `state_fips`, `status`, `limit` (1–200)/`offset`. |
| `GET` | `/energy/runs/{run_id}` | One FASTSim run row. |
| `GET` | `/energy/runs/{run_id}/results` | Per-route FASTSim output for a specific run. `limit` (1–5000, default 500)/`offset`. |
| `DELETE` | `/energy/runs/{run_id}` | Delete a FASTSim run + cascade results + NDJSON log. |

### Accessibility (r5py, schedule-aware)

| Method | Path | Purpose |
| ------ | ---- | ------- |
| `POST` | `/accessibility/runs` | Queue a schedule-aware accessibility run (travel-time matrix + cutoff threshold; auto LEHD ingest when needed). Body: `state_fips`, `cutoff_min`, `origin_geo_type`, `destination_geo_type`, `employment_vintage`, `ensure_employment`, `departure`, `modes`, `include_pois`, `max_origins`/`max_destinations`, `isochrone_top_n`/`isochrone_cutoffs_min`. **202** (dispatched on a daemon thread, not `BackgroundTasks`). |
| `GET` | `/accessibility/runs` | Lists runs. Filters `state_fips`, `status`, `limit` (default 25); tenant-scoped. |
| `GET` | `/accessibility/runs/{run_id}` | Run status/summary; `?include_findings=true` embeds a findings table (`county_fips`, `findings_limit`). |
| `GET` | `/accessibility/runs/{run_id}/geojson` | Cached outputs: `?layer=findings` choropleth (`metric`, `county_fips`, `cutoff_min`, `origin_id`, `limit`); `?layer=isochrones` is deprecated and returns empty. |
| `DELETE` | `/accessibility/runs/{run_id}` | Delete a run + findings + isochrones + linked async job. |
| `DELETE` | `/accessibility/ingest/jobs/{job_id}` | Delete by job id (cascades the same run outputs); 400 if not an accessibility job. |

### AI insights

| Method | Path | Purpose |
| ------ | ---- | ------- |
| `POST` | `/insights/runs` | Queue an LLM insight job (`analysis_id` query param or `body.scope.analysis_run_id`; `body.scope.state_fips`; optional `config`, `include_anomalies`). **202**, returns `{id, status}`. |
| `POST` | `/insights/runs/{run_id}/stop` | Stops an active run. 409 if not active. |
| `GET` | `/insights/runs` | Recent run summaries. Filters `limit` (1–200), `state_fips`; tenant-scoped. |
| `GET` | `/insights/runs/{run_id}` | Run metadata, including `input_snapshot`. |
| `DELETE` | `/insights/runs/{run_id}` | Delete a run + its insights + NDJSON log. **204**. |
| `GET` | `/insights` | LLM insights, newest first. Filters `analysis_id`, `llm_run_id`, `module`, `kind`, `severity` (repeatable), geo filters `county_fips`/`tract_geoid`/`geoid`, `limit`. |
| `GET` | `/insights/runs/{run_id}/scores` | KPI snapshot (`performance`, `connectivity`, `service_corridor_coverage`, `connectivity_history`, `fallback_dims`, `display_values`, `has_gtfs_service`, `geo_scope`, `routing_source`). Geo filters `county_fips`/`tract_geoid`/`geoid` slice the persisted statewide run; response adds `is_scoped`, `scope_level`, `scoped_dims`. |
| `GET` | `/insights/runs/{run_id}/performance` | Unified performance score breakdown for a run. |
| `GET` | `/insights/runs/{run_id}/counties` | Merged county narrative/KPI insights. Filters `county_fips`, `tract_geoid`, `limit` (1–200). |
| `GET` | `/insights/runs/{run_id}/rankings` | County rankings for the run; default top/bottom 5, or adjacent-county re-rank when `county_fips` is set. |
| `GET` | `/insights/runs/{run_id}/county-tract-analysis` | Deterministic within-county tract breakdown. Requires `county_fips`. |
| `GET` | `/insights/runs/{run_id}/tract-connectivity` | Reads `kpi_tract_connectivity`. Filters `geoid`, `county_fips`, `connected_only`. |
| `GET` | `/insights/equity/summary` | Side-by-side KPI equity (parity) vs gap equity (weights) snapshot. Requires at least one of `accessibility_run_id`/`gap_run_id`. |
| `GET` | `/insights/equity-profiles` | Lists AI4 `EquityWeightProfile` suggestions. Filters `state_fips`, `county_fips`, `status`, `limit`. |
| `POST` | `/insights/equity-profiles/{profile_id}/apply` | Apply an equity profile and queue a follow-up gap re-score (dispatched on a daemon thread). Returns **200** synchronously; the re-score itself runs in the background. |

### Rankings

| Method | Path | Purpose |
| ------ | ---- | ------- |
| `GET` | `/rankings` | Rank `scope=counties\|tracts\|agencies` by `metric` (see table below). Needs `accessibility_run_id` and/or `analysis_run_id` depending on the metric; also `state_fips`, `county_fips` (tracts only), `llm_run_id`, `direction` (`asc`\|`desc`), `limit` (1–500). |
| `GET` | `/rankings/geojson` | County polygons enriched with a ranking metric (`scope=counties` only); same run-id/`state_fips`/`metric`/`limit` params. |

Rankings metric reference:

| `scope` | Common `metric` values | Requires |
| ------- | ----------------------- | -------- |
| `counties` | `performance_score`, `connectivity_score`, `transit_connectivity_score`, `jobs_reachable_share`, `average_gap_score`, `average_health_burden`, `average_composite_need` | `accessibility_run_id` and/or `analysis_run_id`; `llm_run_id` optional for the performance rollup |
| `tracts` | `connectivity_score`, `jobs_reachable_share`, `median_travel_time_min`, `average_gap_score` | `accessibility_run_id` or `analysis_run_id` |
| `agencies` | `frequency_score`, `median_peak_headway_min` | none (GTFS-wide) |

### Anomalies

| Method | Path | Purpose |
| ------ | ---- | ------- |
| `GET` | `/anomalies/rules` | Registered anomaly rule IDs available for scanning. |
| `POST` | `/anomalies/scan` | **Synchronous** scan. Requires `feed_import_id` or `feed_id`; optional `rules` subset, `config`. Returns counts by rule. |
| `GET` | `/anomalies` | Lists detected anomalies. Scope resolves `feed_import_id` → `feed_id` → `state_fips`, plus `severity`, `rule`, `limit`/`offset`. |

### Routing network (r5py)

| Method | Path | Purpose |
| ------ | ---- | ------- |
| `GET` | `/routing/network/status` | TransportNetwork bundle status (OSM + GTFS feeds, last built). |
| `POST` | `/routing/network/rebuild` | **Manual** rebuild of the cached r5 TransportNetwork (required after GTFS ingest). |

## Async job flows

### `POST /feeds/{feed_id}/imports`

```mermaid
sequenceDiagram
    autonumber
    participant U as Client
    participant API as FastAPI
    participant BG as BackgroundTasks
    participant Pipe as Stage 2-4 pipeline
    participant DB as PostGIS

    U->>API: POST .../imports (source_uri / multipart)
    API->>DB: INSERT feed_imports (status=queued)
    API-->>U: 202 + feed_import row
    API->>BG: schedule ingest_feed
    BG->>Pipe: download/parse GTFS, write routes/trips/...
    Pipe->>DB: UPSERT GTFS tables, run pipeline stages 2-4
    Pipe->>DB: UPDATE feed_imports.status = succeeded | failed | pipeline_failed
```

`PIPELINE_ENABLED=true` (default) runs normalization + semantic enrichment +
PostGIS canonical writes inline. Failure modes are recorded in
`metadata_json.pipeline_error`.

Ingest also reads `feed_info.txt` (when present) into
`feed_imports.feed_start_date` / `feed_end_date` and
`metadata_json["feed_info"]` (publisher name/url, language, version), links each
`routes.agency_id` to the matching `agencies` row, and invalidates any cached
`agency_geo_snapshots` for the re-ingested feed import.

After a successful import, if `AUTO_ANALYSIS_CHAIN=true` the API chains
gap analysis → accessibility → AI insights → energy runs automatically;
`GET /feeds/imports/{import_id}/chain` (or `/feeds/imports/active-chain`)
reports progress, and `POST .../chain/stop` cancels the remaining steps.
Skip specific stages with `AUTO_ANALYSIS_CHAIN_SKIP_STEPS` (comma-separated:
`accessibility,gap_statewide,ai_insights,energy`).

### `GET /agencies/geo` (on-demand geo cache)

`/agencies/geo` requires `feed_import_id` + `census_year`. On the first request
for a given `(feed_import_id, census_year)` pair it computes the
county/tract → stops → routes → agency coverage (ingesting the requested census
vintage on demand when missing), persists it to `agency_geo_snapshots` +
`agency_geographies`, and returns agency cards. Subsequent requests with the
same pair return the cached snapshot without recomputation; passing a different
`census_year` (or re-ingesting the feed) triggers a fresh computation. Optional
`county_fips` / `tract_geoid` narrow the returned cards to a selected geography.

### `POST /analyses/gap`

```mermaid
sequenceDiagram
    autonumber
    participant U as Client
    participant API as FastAPI
    participant BG as BackgroundTasks
    participant GA as run_gap_analysis
    participant TM as run_tract_metrics_after_gap_analysis
    participant DB as PostGIS

    U->>API: POST /analyses/gap (buffer_meters, weights, vintage)
    API->>DB: INSERT analysis_runs (status=queued)
    API-->>U: 202 + analysis_run row
    API->>BG: schedule _run_gap_task
    BG->>GA: compute service buffers + uncovered demographics
    GA->>DB: INSERT service_buffers, gap_findings, block_group_gap_findings
    GA->>DB: UPDATE analysis_runs (status=succeeded)
    BG->>TM: run_tract_metrics_after_gap_analysis (if state_fips resolved)
    TM->>DB: queue tract-metrics job; UPDATE analysis_runs.summary.tract_metrics_job_id
```

### `POST /energy/runs`

```mermaid
sequenceDiagram
    autonumber
    participant U as Client
    participant API as FastAPI
    participant BG as BackgroundTasks
    participant Sim as run_energy_simulation
    participant FS as FASTSim
    participant DB as PostGIS

    U->>API: POST /energy/runs (config_snapshot)
    API->>DB: find_matching_energy_run or INSERT fastsim_runs
    API-->>U: 202 + fastsim_run
    API->>BG: schedule _run_energy_task
    BG->>Sim: resolve feed + feed_import scope
    Sim->>DB: enumerate routes + one-way distance_km (route_distances CTE)
    Sim->>FS: SimDrive baseline (cached) -> scale by distance
    Sim->>DB: UPSERT route_energy_results (status=succeeded)
```

`POST /energy/runs/statewide` runs the same flow once per latest succeeded
import in a state (one `fastsim_runs` row each).

### `POST /insights/runs`

```mermaid
sequenceDiagram
    autonumber
    participant U as Client
    participant API as FastAPI
    participant BG as BackgroundTasks
    participant Gen as run_insight_generation
    participant LLM as OpenAI/Anthropic
    participant DB as PostGIS

    U->>API: POST /insights/runs?analysis_id=...
    API->>DB: INSERT llm_insight_runs (status=pending, prompt_version=v2)
    API-->>U: 202 + {id, status}
    API->>BG: schedule _run_insight_task
    BG->>Gen: bundle gap stats + demographics + accessibility summary
    Gen->>LLM: prompt v2 with redacted snapshot
    LLM-->>Gen: JSON insights
    Gen->>DB: INSERT insights + kpi_tract_connectivity + UPDATE llm_insight_runs.status
```

### `POST /accessibility/runs`

Unlike the other flows above, this one is dispatched on a daemon
`threading.Thread` rather than `BackgroundTasks` (long JVM-backed r5py
computations don't play well with the request event loop).

```mermaid
sequenceDiagram
    autonumber
    participant U as Client
    participant API as FastAPI
    participant DB as PostGIS
    participant T as threading.Thread (daemon)
    participant Pipe as run_accessibility_pipeline (r5py)

    U->>API: POST /accessibility/runs (state_fips, cutoff_min, modes, ...)
    API->>DB: INSERT accessibility_runs (status=queued) + async_jobs
    API-->>U: 202 + {run_id, job_id, status}
    API->>T: start daemon thread
    T->>Pipe: run_accessibility_pipeline(accessibility_run_id)
    Pipe->>DB: INSERT accessibility_findings (+ isochrone_layers if requested)
    Pipe->>DB: UPDATE accessibility_runs (status, summary), async_jobs (status, result)
```

### `POST /census/ingest`

```mermaid
sequenceDiagram
    autonumber
    participant U as Client
    participant API as FastAPI
    participant BG as BackgroundTasks
    participant Ing as ingest_state
    participant DB as PostGIS

    U->>API: POST /census/ingest (state_fips, vintage, flags)
    API->>DB: INSERT async_jobs (kind=census_ingest)
    API-->>U: 202 + {job_id, state_fips, vintage}
    API->>BG: schedule _run_census_ingest_job
    BG->>Ing: fetch TIGER geometry + ACS5 indicators
    Ing->>DB: UPSERT census_geographies, census_indicators
    Ing->>DB: UPDATE async_jobs (status, result, progress)
```

### `POST /destinations/ingest`

```mermaid
sequenceDiagram
    autonumber
    participant U as Client
    participant API as FastAPI
    participant BG as BackgroundTasks
    participant Ing as ingest_destinations
    participant DB as PostGIS

    U->>API: POST /destinations/ingest (state_fips, population_min, source/flags)
    API->>DB: INSERT async_jobs (kind=destinations_ingest)
    API-->>U: 202 + {job_id, state_fips}
    API->>BG: schedule _run_destinations_ingest_job
    BG->>Ing: fetch CMS / HIFLD / OSM sources
    Ing->>DB: UPSERT destinations (universities, government, grocery, ...)
    Ing->>DB: UPSERT critical_infrastructure (hospital, police, fire_station, ambulance_station)
    Ing->>DB: UPDATE async_jobs (status, per-source result stats)
```

### Other async ingest jobs (same `async_jobs` + `/jobs` pattern)

These follow the identical "insert `async_jobs` row → `BackgroundTasks` →
write domain rows → update job status" shape as above; poll via
`GET /jobs/{job_id}` or the resource-specific `.../runs/{job_id}` endpoint:

| Trigger | `async_jobs.kind` | Writes |
| ------- | ------------------ | ------ |
| `POST /geographies/taz/ingest` | `taz_ingest` | `taz_geographies` |
| `POST /employment/ingest` | `employment_ingest` | `employment_workplaces` |
| `POST /places/ingest` | `places_ingest` | `health_indicators` (then auto-derives) |
| `POST /tract-metrics/compute` | `tract_metrics_compute` | `tract_metrics` (source columns) |

## Analytics pipeline

The transit analytics stack is a linear pipeline — each stage has a distinct role:

```text
GTFS + OSM
   ↓
r5 graph (manual build via POST /routing/network/rebuild)
   ↓
accessibility engine (POST /accessibility/runs — matrix + cutoff threshold)
   ↓
gap analysis (POST /analyses/gap — stop-buffer model only)
   ↓
tract metrics (POST /tract-metrics/compute + /derive — auto-triggered after gap analysis)
   ↓
KPI engine (heuristic connectivity inside POST /insights/runs)
   ↓
performance score (composite on insight snapshot)
   ↓
rankings + GeoJSON outputs (GET /rankings, GET /rankings/geojson)
```

**Metric boundaries:** gap analysis uses stop buffers only (not r5 isochrones).
Schedule-aware r5 metrics (jobs/POI reachable within cutoff) live in the accessibility
pipeline. The KPI engine uses GTFS + Census heuristics; the performance score
combines KPI dimensions with accessibility and gap run summaries.

## r5py operational setup

The accessibility pipeline depends on a built ``r5py.TransportNetwork``. The
API container ships with OpenJDK 17 and ``r5py`` preinstalled.

To bring the network up:

1. **Download an OSM extract** for the state(s) you analyse — e.g.
   ``kansas-latest.osm.pbf`` from
   [Geofabrik](https://download.geofabrik.de/north-america/us/kansas.html) — and
   mount it into the API container.
2. **Set `R5_OSM_PBF_PATH`** in ``.env`` to that absolute path
   (e.g. ``/app/data/r5/kansas-latest.osm.pbf``).
3. **Ingest at least one GTFS feed** via `POST /feeds/{id}/imports`.
4. **Manually rebuild** with ``POST /routing/network/rebuild`` after GTFS
   changes (graph builds are **not** triggered automatically on ingest).
5. **Verify** with ``GET /routing/network/status``. The first build can take
   several minutes for a statewide network; subsequent rebuilds are cached
   against the OSM mtime + GTFS checksums.

Heads-up: the JVM that r5py spawns is RAM-hungry. For statewide Kansas
matrices budget 4–6 GB for the API process; for larger states (e.g. CA) plan
on 16 GB and increase the API memory cap accordingly.

### Unified Performance Score

`POST /insights/runs` writes a new `ScoreSet v2` to
``llm_insight_runs.input_snapshot.scores`` that includes:

* `performance_score` — composite 0–100 via
  [`apps/api/app/services/performance_score.py`](../apps/api/app/services/performance_score.py)
* `performance_components` — `{connectivity, jobs_access, frequency,
  coverage, equity, gap_inverse}`
* `routing_source` — always ``"heuristic"`` in the KPI engine; schedule-aware
  metrics come from accessibility runs instead

`GET /insights/runs/{id}/performance` exposes the same block as a standalone
endpoint. `GET /rankings?scope=counties` re-uses the formula to rank counties
from the persisted `accessibility_findings` + `gap_findings`.

## Notes on the `bbox` parameter

`GET /routes`, `GET /stops`, and `GET /geographies/taz` accept
`bbox=minLon,minLat,maxLon,maxLat` (EPSG:4326). Parsed by
[`apps/api/app/services/geo.py`](../apps/api/app/services/geo.py); invalid
values respond `400`. Omitting `bbox` returns up to `limit` rows with no spatial
filter — used when paging through national feeds. On map pages the client sends
a bbox from the **Kansas** or **United States (full)** map-area control.
