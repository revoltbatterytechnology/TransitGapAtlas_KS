# Kansas Transit PoC

Statewide Kansas Transit Continuity & Gap Analysis SaaS prototype.

It ingests GTFS feeds (intercity and intracity), stores them in PostGIS,
runs gap-analysis, schedule-aware r5py accessibility, and FASTSim energy
simulations, and surfaces the results through a Next.js dashboard with
AI-assisted insight generation. The platform is **multi-state** (state
picker, defaults to Kansas) and **multi-tenant** (PoC `organizations`
scoping) — see [`docs/region-scope.md`](docs/region-scope.md).

## Architecture

```mermaid
flowchart LR
  Web[Nextjs_dashboard] --> API[FastAPI]
  API --> PG[(PostGIS)]
  API --> OBJ[(Object_storage_GTFS_zips)]
  GTFS[GTFS_feeds] --> API
  Census[Census_TIGER_ACS] --> API
  API --> LLM[OpenAI_or_Anthropic]
```

- `apps/api` - FastAPI service: GTFS ingestion, spatial endpoints, census/
  employment/destinations ingest, gap analysis, r5py accessibility, FASTSim
  energy runs, LLM insight generation, rankings, Alembic migrations. Full
  endpoint reference: [`docs/api.md`](docs/api.md).
- `apps/web` - Next.js (App Router) dashboard with a Leaflet map, agency
  list, gap/energy/accessibility views, and an AI insights feed.
- `infra/` - reserved for future Terraform / CDK wiring.
- `docker-compose.yml` - local dev stack: PostGIS + API + web.

See [`docs/README.md`](docs/README.md) for the full documentation index
(database schema, API reference, local Docker setup, Railway deploy, FASTSim
internals, region/tenant scope, and feed coverage).

## Prerequisites

- Docker Desktop (or Docker Engine + Compose plugin)
- `make` (optional, used by the convenience targets)

## First run

```bash
cp .env.example .env
make build
make up
make migrate
make seed
```

Then open:

- Dashboard: http://localhost:3000
- API docs: http://localhost:8000/docs
- DB shell: `make db-shell`

## Loading demographic data

Pull tract boundaries (TIGER) and ACS5 indicators into `census_geographies` /
`census_indicators`, either via the one-shot Kansas script:

```bash
docker compose exec api python -m app.scripts.load_kansas_demographics --vintage 2022
```

or the async API (works for any state, and is what the dashboard's Settings
page calls):

```bash
curl -X POST http://localhost:8000/census/ingest \
  -H 'Content-Type: application/json' \
  -d '{"state_fips": "20", "vintage": 2022}'
```

Optionally export `CENSUS_API_KEY` to lift Census API rate limits. See
[`docs/api.md`](docs/api.md) for the matching `employment`, `destinations`,
and `geographies/taz` ingest endpoints (LEHD jobs, hospitals/POIs, and TAZ
overlay polygons).

## Importing a GTFS feed

```bash
curl -X POST http://localhost:8000/feeds \
  -H 'Content-Type: application/json' \
  -d '{"name":"Topeka Metro","short_name":"TMTA","gtfs_url":"https://example.com/google_transit.zip"}'

curl -X POST http://localhost:8000/feeds/<feed-id>/imports \
  -H 'Content-Type: application/json' \
  -d '{}'
```

## Running analyses

```bash
curl -X POST http://localhost:8000/analyses/gap \
  -H 'Content-Type: application/json' \
  -d '{"buffer_meters": 800, "demographics_vintage": 2022}'

curl -X POST http://localhost:8000/energy/runs \
  -H 'Content-Type: application/json' \
  -d '{}'

curl -X POST http://localhost:8000/insights/runs?analysis_id=<analysis-run-id>
```

Schedule-aware accessibility (jobs/POI reachable within a travel-time cutoff,
via r5py) and county/tract/agency rankings built on top of these runs are
also available — see the [r5py setup](docs/api.md#r5py-operational-setup)
and [Rankings](docs/api.md#rankings) sections of the API reference.

## Database schema

Migrations are layered to keep the diff readable — 23 revisions as of this
writing, spanning tenancy/feeds/GTFS, demographics, gap/energy/AI analytics,
TAZ + destinations + accessibility overlays, and multi-tenant scoping. See
the full **Alembic chain table** and **ER diagram** in
[`docs/database.md`](docs/database.md).

Geometry columns use `SRID=4326`; spatial indexes (GiST) are created for
every geometry column. UUIDs are used for app-owned primary keys; GTFS
identifiers (`route_id`, `trip_id`, `stop_id`, `shape_id`) are stored as
text under composite uniqueness with `feed_id`.

## GTFS import source audit log

Each successful GTFS import appends structured NDJSON entries to
``{DATA_DIR}/logs/ingest_sources.ndjson`` (path also stored on the feed import
under ``metadata_json.ingest_audit_log``). Expect one block per source:

- ``reference_catalog`` – curated URLs ([Detours GTFS](https://detours.co/gtfs), [Intercity Bus GTFS paper](https://findingspress.org/article/159284-a-gtfs-based-dataset-for-the-us-intercity-bus-network), [IBG GitHub](https://github.com/UTEL-UIUC/intercity-bus-gtfs), [Census developers](https://www.census.gov/data/developers/about.html), [FASTSim](https://github.com/NatLabRockies/fastsim)).
- ``gtfs_zip`` – archive file list, per-``.txt`` columns, row counts, truncated sample row.
- ``arcgis_feature_layer`` – BTS NTAD intercity routes/stops plus USDOT hospital proximity and school block layers (fields, geometry type, optional spatial/attribute filters, feature counts, sample attributes).
- ``census_acs5`` – Kansas tract ACS 5-year **means of transportation to work** variables (table B08301 subset), response shape, and sample rows.

Disable outbound calls during tests with ``INGEST_AUDIT_EXTERNAL=false``. Optional
``INGEST_ARCGIS_LAYERS_JSON`` overrides the default layer list.

The ArcGIS item you referenced ([Intercity Bus Atlas Routes](https://www.arcgis.com/home/item.html?id=b9c32a2b8d1f4434a0466080032b2305)) is the same BTS NTAD service wired by default as ``bts_ntad_icba_routes``.

## Post-ingest pipeline (stages 2–4)

After each successful GTFS import, optional stages run automatically (disable with ``PIPELINE_ENABLED=false``):

1. **Stage 2 — deterministic normalization** — unified JSON schema (``canonical.v1``); ArcGIS + census fetches respect ``PIPELINE_FETCH_EXTERNAL``.
2. **Stage 3 — semantic enrichment** — deterministic rules assign labels and enums to canonical POIs, stops, routes, and census areas (no LLM in the pipeline).
3. **Stage 4 — PostGIS** — writes ``pois``, ``census_areas``, ``canonical_routes``; updates ``routes`` / ``stops`` ``normalized`` + ``semantic`` JSONB; geometries are EPSG:4326 with GiST indexes from migration.

Short **step logs** (JSON lines): ``{DATA_DIR}/logs/pipeline_<feed_import_id>.log``. Summary counts live under ``feed_import.metadata_json.pipeline``; failures under ``metadata_json.pipeline_error``.

## Transit energy modelling (FASTSim)

Diesel and battery-electric vehicle **energy predictions** for this prototype are driven by **[FASTSim](https://github.com/NatLabRockies/fastsim)** (see the upstream repository).

**Scope:** the PoC is limited to **40-foot buses only**. Smaller modes (vans, mini-vans, cutaways, etc.) are **not** represented in the FASTSim templates used here—only full-size buses are simulated when you queue an energy run.
Silicon, ``docker-compose.yml`` sets ``platform: linux/amd64`` for the API
service so ``pip install`` succeeds (via emulation). Native arm64 installs may
need a source build of FASTSim with Rust.

## Development tips

- `make logs` - tail the full stack.
- `make api-shell` / `make web-shell` - drop into a container.
- `make revision m='describe change'` - autogenerate an Alembic revision.
- `make fmt` / `make lint` - run ruff inside the api container.
- Tests: `docker compose exec api pytest`.

## Deployment notes

Web is Vercel-friendly (`apps/web`); API + worker fit in one container
service (Fly.io, Railway, ECS); Postgres should be a managed PostGIS
instance (Neon, RDS, Cloud SQL). Object storage is optional for Milestone 1
and falls back to a local volume mounted at `/app/data`.
