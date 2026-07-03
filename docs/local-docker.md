# Local Docker setup

The repo ships a [`docker-compose.yml`](../docker-compose.yml) with three
services. Apple Silicon hosts run the API under x86_64 emulation
(`platform: linux/amd64`) because FASTSim wheels prefer that ABI.

| Service | Image / build | Host port | Notes |
| ------- | ------------- | --------- | ----- |
| `db` | `postgis/postgis:16-3.4` | `5433` -> `5432` | Volume `db_data`; healthcheck via `pg_isready`. |
| `api` | `./apps/api` (Dockerfile) | `8000` -> `8000` | `alembic upgrade head` runs on boot, then `uvicorn --reload`. |
| `web` | `./apps/web` (Dockerfile.dev) | `3000` -> `3000` | `next dev`, mounts `apps/web` for live reload. |

## First run

```bash
cp .env.example .env
make build
make up
make migrate
make seed
```

Then visit:

- Dashboard: [http://localhost:3000](http://localhost:3000)
- Swagger UI: [http://localhost:8000/docs](http://localhost:8000/docs)
- DB shell: `make db-shell`

## Rebuild after changing `.env`

Compose reads the **project root** `.env` (next to `docker-compose.yml`) when substituting `${POSTGRES_USER}`, etc. The `api` service `DATABASE_URL` is **built from those variables**, not from the `DATABASE_URL=` line alone.

```bash
# Optional: confirm interpolated env (look under services.api.environment)
make compose-config

# Recreate containers and images (from repo root)
make rebuild
```

Equivalent manual commands:

```bash
docker compose config
docker compose down
docker compose build
docker compose up -d
```

Windows Intel override file: `make rebuild-win`.

**Note:** `docker compose down` does **not** remove the `db_data` volume. If you changed `POSTGRES_USER` and the DB was already initialized, you may still see auth/role errors until you align credentials with the existing cluster or run `docker compose down -v` once (**deletes all DB data**).

### If `make compose-config` still looks wrong

1. **Edit the project root** `.env` (same folder as `docker-compose.yml`). Set at least:
   - `POSTGRES_USER=transit`
   - `POSTGRES_PASSWORD=transit`
   - `POSTGRES_DB=transit`  
   The `api` container’s `DATABASE_URL` in compose is **derived from these three**, not from a separate `DATABASE_URL=` line in `.env`.

2. **Shell overrides:** Exported variables in the terminal where you run `docker compose` **take precedence** over `.env`. If `make compose-config` prints a warning, run:
   ```bash
   unset POSTGRES_USER POSTGRES_PASSWORD POSTGRES_DB DATABASE_URL
   make compose-config
   ```

3. **Quick view:** `make compose-env-check` prints only the DB-related resolved lines.

4. **After `make up`**, confirm what the API process actually sees:
   ```bash
   docker compose exec api printenv DATABASE_URL
   ```

## Important environment variables

Most of these have safe defaults via [`docker-compose.yml`](../docker-compose.yml).
Override in `.env` (never commit secrets — see [railway.md](railway.md)).

| Variable | Purpose |
| -------- | ------- |
| `DATABASE_URL` | SQLAlchemy URL. `postgres[ql]://` prefixes are normalised by [`apps/api/app/config.py`](../apps/api/app/config.py). |
| `API_CORS_ORIGINS` | Comma-separated allowed origins for the web app. |
| `NEXT_PUBLIC_API_BASE_URL` | Exposed to the browser; baked into Next.js at build. |
| `DATA_DIR` | Logs, uploads, FASTSim cycle CSVs. Volume-mounted at `/app/data`. |
| `CENSUS_API_KEY` | Optional; lifts ACS rate limits for `app.scripts.load_kansas_demographics`. |
| `CENSUS_ACS_VINTAGE` | Default 2022. |
| `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` / `LLM_MODEL` | Required only if you want real `/insights/runs`. |
| `INGEST_AUDIT_EXTERNAL` | Toggle live ArcGIS / Census fetches in audit logs. |
| `INGEST_ARCGIS_LAYERS_JSON` | Override BTS / USDOT layers. |
| `PIPELINE_ENABLED` / `PIPELINE_FETCH_EXTERNAL` / `PIPELINE_DETAIL_LOG` | Stage 2-4 pipeline knobs. |
| `FASTSIM_VEHICLE_RESOURCE` / `FASTSIM_DIESEL_VEHICLE` / `FASTSIM_BEV_VEHICLE` / `FASTSIM_CYCLE_RESOURCE` | FASTSim YAML vehicles + cycle CSV. |
| `INGEST_ROUTE_AI_CLASSIFY` | If true, runs the route-market classifier on ingest. |
| `POLARS_SKIP_CPU_CHECK` | Already set in compose for Polars on emulated CPUs. |
| `AUTO_ENERGY_AFTER_INGEST` | When `true`, automatically queues FASTSim energy after each successful ingest. |
| `ROUTING_BACKEND` / `OSRM_BASE_URL` | Routing service used by GTFS shape synthesis. `osrm_public` (PoC) or `osrm_self_hosted` with a custom URL. |
| `SHAPE_SYNTHESIS_ENABLED` | When `true`, synthesize GTFS shapes from stop sequences via OSRM if `shapes.txt` is empty. |
| `AUTO_ANALYSIS_CHAIN` / `AUTO_ANALYSIS_CHAIN_SKIP_STEPS` | When `true`, automatically chains gap analysis → accessibility → AI insights → energy after each successful GTFS import. Skip specific steps with a comma list (`accessibility,gap_statewide,ai_insights,energy`). Progress via `GET /feeds/imports/{id}/chain`. |
| `R5_DATA_DIR` / `R5_OSM_PBF_PATH` | r5py TransportNetwork cache dir and the OSM `.pbf` extract to build it from — see [api.md's r5py setup](api.md#r5py-operational-setup). |
| `R5_GRAPH_BUILD_ON_INGEST` | If `true`, rebuild the r5 network automatically after ingest (default `false` — rebuild manually via `POST /routing/network/rebuild`). |
| `R5_DEFAULT_DEPARTURE` / `R5_DEPARTURE_TIME_WINDOW_MINUTES` / `R5_MAX_TIME_MINUTES` / `R5_DEFAULT_CUTOFFS_MINUTES` / `R5_MAX_MATRIX_CELLS` | Defaults for `POST /accessibility/runs` travel-time matrices. |
| `GTFS_UPLOAD_MAX_BYTES` | Max multipart ZIP size accepted by `POST /feeds/{id}/imports`. |
| `LLM_MODEL_STEP1` / `LLM_MODEL_STEP2` / `LLM_MODEL_STEP3` | Per-step model overrides for the 3-stage insight generation pipeline (summary → analysis → recommendations); falls back to `LLM_MODEL`. |

## Loading demographic data

```bash
docker compose exec api python -m app.scripts.load_kansas_demographics --vintage 2022
```

Populates `census_geographies` (tracts) and `census_indicators` for ACS5
indicators that feed the gap analysis.

## Importing a GTFS feed

JSON URL flavour:

```bash
curl -X POST http://localhost:8000/feeds \
  -H 'Content-Type: application/json' \
  -d '{"name":"Topeka Metro","short_name":"TMTA","gtfs_url":"https://example.com/google_transit.zip"}'

curl -X POST http://localhost:8000/feeds/<feed-id>/imports \
  -H 'Content-Type: application/json' \
  -d '{}'
```

Multipart ZIP upload:

```bash
curl -X POST http://localhost:8000/feeds/<feed-id>/imports \
  -F 'file=@./google_transit.zip'
```

## Running analyses

```bash
curl -X POST http://localhost:8000/analyses/gap \
  -H 'Content-Type: application/json' \
  -d '{"buffer_meters": 800, "demographics_vintage": 2022}'

curl -X POST http://localhost:8000/energy/runs \
  -H 'Content-Type: application/json' \
  -d '{}'

curl -X POST 'http://localhost:8000/insights/runs?analysis_id=<analysis-run-id>'
```

## Developer cheatsheet

- `make logs` — tail the full stack.
- `make api-shell` / `make web-shell` — drop into a container.
- `make revision m='describe change'` — autogenerate an Alembic revision.
- `make fmt` / `make lint` — run ruff inside the API container.
- `docker compose exec api pytest` — Python tests.
- `docker compose exec web npm run lint` / `npm run typecheck` — frontend
  checks.
