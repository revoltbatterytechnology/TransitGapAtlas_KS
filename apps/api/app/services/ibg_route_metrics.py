"""IBG-style route metrics: weekly trip weights and max shape length per route."""

from __future__ import annotations

import uuid
from collections import defaultdict
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.db import models

DEFAULT_INTERCITY_SHAPE_KM_HINT = 80.0


def _weekly_days_row(cal: models.Calendar) -> int:
    return sum(
        1
        for v in (
            cal.monday,
            cal.tuesday,
            cal.wednesday,
            cal.thursday,
            cal.friday,
            cal.saturday,
            cal.sunday,
        )
        if v
    )


def compute_weekly_trip_weights(
    session: Session, feed_id: uuid.UUID, feed_import_id: uuid.UUID
) -> dict[str, float]:
    """Per GTFS ``route_id``: sum of weekly active-day counts over trips."""
    calendars = session.scalars(
        select(models.Calendar).where(
            models.Calendar.feed_id == feed_id,
            models.Calendar.feed_import_id == feed_import_id,
        )
    ).all()
    service_days: dict[str, float] = {}
    for c in calendars:
        if c.start_date is not None and c.end_date is not None and c.start_date == c.end_date:
            continue
        service_days[c.service_id] = float(_weekly_days_row(c))

    trips = session.scalars(
        select(models.Trip).where(
            models.Trip.feed_id == feed_id,
            models.Trip.feed_import_id == feed_import_id,
        )
    ).all()
    route_weight: dict[str, float] = defaultdict(float)
    for t in trips:
        sid = (t.service_id or "").strip()
        route_weight[t.route_id] += service_days.get(sid, 0.0)
    return dict(route_weight)


def fetch_route_max_shape_km(
    session: Session, feed_id: uuid.UUID, feed_import_id: uuid.UUID
) -> dict[str, float]:
    rows = session.execute(
        text(
            """
            SELECT r.route_id,
                   COALESCE(MAX(ST_Length(s.geom::geography)), 0) / 1000.0 AS km
            FROM routes r
            LEFT JOIN trips t
              ON t.feed_id = r.feed_id
             AND t.feed_import_id = r.feed_import_id
             AND t.route_id = r.route_id
            LEFT JOIN shapes s
              ON s.feed_id = t.feed_id
             AND s.feed_import_id = t.feed_import_id
             AND t.shape_id IS NOT NULL
             AND s.shape_id = t.shape_id
             AND s.geom IS NOT NULL
            WHERE r.feed_id = CAST(:aid AS uuid)
              AND r.feed_import_id = CAST(:iid AS uuid)
            GROUP BY r.route_id
            """
        ),
        {"aid": str(feed_id), "iid": str(feed_import_id)},
    ).all()
    return {str(r._mapping["route_id"]): float(r._mapping["km"] or 0) for r in rows}


def apply_ibg_route_metrics(
    session: Session,
    feed_id: uuid.UUID,
    *,
    feed_import_id: uuid.UUID,
    intercity_hint_min_km: float = DEFAULT_INTERCITY_SHAPE_KM_HINT,
) -> dict[str, Any]:
    weekly = compute_weekly_trip_weights(session, feed_id, feed_import_id)
    lengths = fetch_route_max_shape_km(session, feed_id, feed_import_id)
    routes = session.scalars(
        select(models.Route).where(
            models.Route.feed_id == feed_id,
            models.Route.feed_import_id == feed_import_id,
        )
    ).all()
    updated = 0
    for r in routes:
        rid = r.route_id
        wt = float(weekly.get(rid, 0.0))
        km = float(lengths.get(rid, 0.0))
        hint = "long_distance" if km >= intercity_hint_min_km else "short_distance"
        base = dict(r.normalized) if r.normalized else {}
        ibg = dict(base.get("ibg") or {})
        ibg["weekly_trips_estimated"] = wt
        ibg["max_shape_length_km"] = round(km, 4)
        ibg["distance_segment_hint"] = hint
        ibg["intercity_hint_min_km"] = intercity_hint_min_km
        base["ibg"] = ibg
        r.normalized = base
        updated += 1
    return {
        "routes_updated": updated,
        "routes_with_positive_weekly_trips": sum(1 for v in weekly.values() if v > 0),
    }
