# Deploying to Railway

The repo is configured for a three-service Railway project (API + Web + a
managed Postgres add-on with PostGIS enabled). The reference CI lives in
[`.gitlab-ci.yml`](../.gitlab-ci.yml) and uses `@railway/cli` to push each app
directory independently.

## One-time project setup

1. Create a new project at <https://railway.app> (link this repo or import
   manually).
2. Add a **PostgreSQL** plugin. After provisioning, enable PostGIS once with
   the `railway shell` or DB console: `CREATE EXTENSION IF NOT EXISTS postgis;`.
3. Add two **services** that build from this repo:
   - `apps/api` — root path. Railway autodetects the Dockerfile.
   - `apps/web` — root path. Railway autodetects Next.js.

## Required environment variables

### API service (`apps/api`)

| Variable | Value |
| -------- | ----- |
| `DATABASE_URL` | Reference variable from the Postgres plugin (`${{ Postgres.DATABASE_URL }}`). Both `postgres://` and `postgresql://` schemes are normalised by [`apps/api/app/config.py`](../apps/api/app/config.py). |
| `API_CORS_ORIGINS` | Exact URL of the web service (e.g. `https://kansis-web.up.railway.app`). |
| `DATA_DIR` | `/app/data` (matches the container default). |
| `CENSUS_API_KEY` | Optional, lifts ACS rate limits. |
| `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` | Optional unless `/insights/runs` is wired. |
| `LLM_MODEL` | e.g. `gpt-4o-mini`. |
| `FASTSIM_*` | Override only if shipping different vehicle / cycle YAMLs in the image. |
| `PIPELINE_ENABLED`, `INGEST_AUDIT_EXTERNAL`, etc. | Same toggles as docker-compose. |
| `AUTO_ENERGY_AFTER_INGEST` | `true` to auto-queue FASTSim after a successful GTFS import. |
| `ROUTING_BACKEND` / `OSRM_BASE_URL` | `osrm_public` for PoC; `osrm_self_hosted` + your URL in production. |
| `SHAPE_SYNTHESIS_ENABLED` | `true` to synthesize GTFS shapes via OSRM when `shapes.txt` is empty. |
| `GTFS_INGEST_STOP_TIMES_BATCH_SIZE` / `GTFS_INGEST_BATCH_PAUSE_SECONDS` | Optional throttling for `stop_times` bulk inserts on constrained Postgres. |
| `GTFS_INGEST_CHUNKED_TRANSACTIONS` | Default `true`: commit GTFS ingest in phases so locks/WAL do not span the whole file. Set `false` for one atomic ingest transaction. |
| `GTFS_INGEST_COMMIT_EVERY_STOP_TIME_BATCHES` | When chunked (default `1`): commit after every N `stop_times` batches; `0` = one txn for all `stop_times` before shapes. |

### Web service (`apps/web`)

| Variable | Value |
| -------- | ----- |
| `NEXT_PUBLIC_API_BASE_URL` | Public URL of the API service (e.g. `https://kansis-api.up.railway.app`). Baked into the client bundle at build. |

## CI deploy (mirrors [`.gitlab-ci.yml`](../.gitlab-ci.yml))

The Railway CLI deploys an entire directory as a "service" with
`railway up --path-as-root`:

```bash
npm install -g @railway/cli
railway login --browserless --token "$RAILWAY_TOKEN"
railway link --project "$RAILWAY_PROJECT_ID"

railway up apps/api \
  --ci --path-as-root \
  --service "$RAILWAY_API_SERVICE"

railway up apps/web \
  --ci --path-as-root \
  --service "$RAILWAY_WEB_SERVICE"
```

Pin the CLI version in CI if Railway ships a breaking change
(e.g. `npm install -g @railway/cli@3`).

## Database migrations on deploy

`apps/api/Dockerfile` is expected to run `alembic upgrade head` as part of
the start command (see how `docker-compose.yml` invokes
`alembic upgrade head && exec uvicorn …`). On Railway, set the
**Start Command** to the same string so migrations run before the first request
hits the new image.

## Apple Silicon build caveat

Railway's hosts are `linux/amd64`, so the FASTSim wheel works natively there.
Locally on M-series Macs, the `docker-compose.yml` forces `platform:
linux/amd64` to match. No special handling needed in the Railway dashboard.

## Security: do not commit secrets

[`production.env`](../production.env) and `.env` are in `.gitignore` for a
reason. Keep production secrets only in the Railway dashboard or your CI
secret store. The committed `.env.example` is the canonical template.

## Smoke-test after deploy

```bash
curl -sf https://<api-host>/health
curl -sf https://<api-host>/health/db
curl -sf 'https://<api-host>/routes?bbox=-102.05,36.99,-94.59,40.0&limit=5'
curl -sf https://<web-host>/ | grep -q 'Analyzing'   # region banner present
```
