# Region scope (state-driven, Kansas default)

The platform is multi-state. A single **state selector** in the global header (defaulting to **Kansas**) drives backend feed filtering and map auto-fit. GTFS data itself is **never** geographically trimmed at ingest — state filtering happens at the API/UI layer only.

## Source of truth

| Layer | File |
| ----- | ---- |
| US states catalog (DB + seeds) | [`apps/api/app/constants/us_states.py`](../apps/api/app/constants/us_states.py), Alembic `0009`, [`scripts/seed.py`](../apps/api/app/scripts/seed.py) |
| Backend state-scope helpers | [`apps/api/app/services/state_scope.py`](../apps/api/app/services/state_scope.py) |
| Backend list endpoint | [`/states`](../apps/api/app/routers/states.py) |
| Frontend client | [`apps/web/lib/useStateScope.ts`](../apps/web/lib/useStateScope.ts) + [`StateScopeProvider`](../apps/web/components/StateSelector.tsx) |
| Client persistence | `localStorage["transit-state-fips"]` (default: Kansas FIPS `20`) |
| Display | `StateSelector` in [`AppShell`](../apps/web/components/AppShell.tsx) (always visible) |

## Multi-state vs multi-tenant

- **State** (`state_fips`) — geographic map scope and shared reference data (Census, PLACES, TIGER).
- **Organization** (`X-Organization-Id` header) — PoC tenant scope for feeds, analysis runs, insight runs, and accessibility runs.

Seed demo orgs with `python -m app.scripts.seed` (`kansas-dot`, `demo-missouri`). The web header org selector persists `localStorage["transit-organization-id"]`.

## Hierarchy

```
State (state_fips) → County (county_fips) → Census tract (geoid) → TAZ (display only)
```

Tracts remain the canonical analytics unit. County aggregates roll up tract scores; TAZ and hex layers are visualization overlays only.

## API contract

- `GET /states` returns the seeded catalog with USPS code, FIPS, name, default flag, and bbox.
- All analytics/transit/insights endpoints accept a `state_fips` query parameter (or `feed_import_id` for stricter scope). Backend resolves `state_fips` → list of `feed_id` values via `state_scope.feed_ids_for_state`.
- `GET /routes` / `GET /stops` still accept `bbox=`; the active state's bbox is the default map auto-fit window.

## Multi-state ingest

GTFS feeds may span borders (e.g. KCATA covers KS + MO). Imports preserve the full GTFS geometry; out-of-state stops/shapes are kept on disk and only filtered on read. The agency feed's `state_fips` is the **primary** state, not a hard boundary.

## Adding a state

Seed data lives in [`us_states.py`](../apps/api/app/constants/us_states.py). Insert a new tuple (USPS, FIPS, name, bbox), run the seed script, and the StateSelector picks it up automatically on the next page load.
