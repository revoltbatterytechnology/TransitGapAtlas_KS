# Kansas GTFS coverage checklist

Client feedback flagged that the analysis is most credible when the four major
Kansas population centres are present in the data: **Kansas City (KS side),
Wichita, Topeka, and Manhattan**. Use this document to track whether each is
loaded and how to add it.

## Status template

Run this query to see which agencies are currently registered:

```bash
docker compose exec api python - <<'PY'
from app.db.session import SessionLocal
from app.db import models
from sqlalchemy import select
db = SessionLocal()
for f in db.scalars(select(models.Feed).order_by(models.Feed.name)):
    print(f"{f.name!r:35s} short={f.short_name!r:15s} active={f.is_active}")
PY
```

Cross-reference with the table below. If a metro is missing, follow the
"Register & import" recipe.

| Metro | Agency / system | Typical GTFS source |
| ----- | --------------- | ------------------- |
| **Kansas City (KS side)** | The Kansas City Streetcar / RideKC (Unified Government Transit · IRIS / KCATA) | <https://www.transit.land/operators/o-9q9-ridekc> or operator portal |
| **Wichita** | Wichita Transit | <https://transit.wichita.gov/> open-data page (or transit.land) |
| **Topeka** | Topeka Metro (TMTA) | <https://www.topekametro.org/> developer / GTFS portal |
| **Manhattan, KS** | aTa Bus (Flint Hills) | <https://www.cityofmhk.com/> / Flint Hills MPO data portal |

Always confirm the licence / attribution from the operator and capture it in
the `license_notes` field when registering the feed.

## Register & import

```bash
# 1. Register the feed
curl -X POST http://localhost:8000/feeds \
  -H 'Content-Type: application/json' \
  -d '{
        "name": "Wichita Transit",
        "short_name": "WT",
        "gtfs_url": "https://example.com/wichita_gtfs.zip",
        "license_notes": "City of Wichita Open Data, CC BY 4.0"
      }'

# 2. Queue an import using the registered URL
curl -X POST http://localhost:8000/feeds/<feed-id>/imports \
  -H 'Content-Type: application/json' \
  -d '{}'

# Or upload a ZIP directly (no public URL required)
curl -X POST http://localhost:8000/feeds/<feed-id>/imports \
  -F 'file=@./wichita_gtfs.zip'
```

Watch the pipeline progress in the Settings → Import logs panel, or tail the
NDJSON log:

```bash
docker compose exec api tail -f /app/data/logs/pipeline_<feed_import_id>.log
```

## Sanity-check after import

```bash
# Distance distribution (should look like a small-city: handful of 5–25 km routes)
docker compose exec -T api python - <<'PY'
from app.db.session import SessionLocal
from app.db import models
from sqlalchemy import select
from app.services.route_distances import fetch_route_distances_km

db = SessionLocal()
for fi in db.scalars(
    select(models.FeedImport).where(models.FeedImport.status == "succeeded")
).all():
    feed = db.get(models.Feed, fi.feed_id)
    d = fetch_route_distances_km(
        db, feed_id=fi.feed_id, feed_import_id=fi.id
    )
    if not d:
        continue
    vals = sorted(d.values(), reverse=True)
    print(f"{feed.name:30s} import={fi.id} routes={len(d)} max_km={max(vals):.1f} med_km={vals[len(vals)//2]:.1f}")
PY
```

Distances should match the operator's network (typically <30 km/segment for
the four Kansas urban systems). If they look inflated, see the regression test
in [`tests/test_route_distances_sql.py`](../apps/api/tests/test_route_distances_sql.py)
and the [fastsim doc](fastsim.md) for the per-route distance contract.

## What's missing today

Run the snippet above and fill in this checklist for the running deployment:

- [ ] Kansas City (KS) — feed registered, import succeeded, route count > 0
- [ ] Wichita — feed registered, import succeeded, route count > 0
- [ ] Topeka — feed registered, import succeeded, route count > 0
- [ ] Manhattan, KS — feed registered, import succeeded, route count > 0

A feed without a usable GTFS publication (some smaller systems publish PDFs
only) should still get a placeholder `feeds` row so the catalog reflects
the operator and the gap clearly.
