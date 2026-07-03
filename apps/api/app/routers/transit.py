"""Read-only spatial endpoints for the dashboard map."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.db import get_session
from app.db import models
from app.schemas.common import FeatureCollection
from app.services.agency_geo_cache import get_or_build_agency_geo
from app.services.geo import parse_bbox_param
from app.services.state_scope import feed_ids_for_state, resolve_state_fips

router = APIRouter(tags=["transit"])


def _resolve_state_feed_ids(db: Session, state_fips: str | None) -> list[uuid.UUID] | None:
    if not state_fips:
        return None
    try:
        resolved = resolve_state_fips(db, state_fips)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if resolved is None:
        return None
    return feed_ids_for_state(db, resolved)


def _resolve_route_agency_filter(
    db: Session,
    *,
    agency_id: uuid.UUID | None,
    feed_import_id: uuid.UUID | None,
    county_fips: str | None,
    tract_geoid: str | None,
    census_year: int | None,
) -> set[uuid.UUID] | None:
    allowed: set[uuid.UUID] | None = None
    if agency_id is not None:
        allowed = {agency_id}

    if county_fips or tract_geoid:
        if feed_import_id is None or census_year is None:
            raise HTTPException(
                status_code=400,
                detail="county_fips/tract_geoid filters require feed_import_id and census_year",
            )
        feed_import = db.get(models.FeedImport, feed_import_id)
        if feed_import is None:
            raise HTTPException(status_code=404, detail="feed_import_id not found")
        feed = db.get(models.Feed, feed_import.feed_id)
        geo_ids: set[uuid.UUID] = set()
        if feed is not None:
            cards = get_or_build_agency_geo(
                db,
                feed_import_id=feed_import_id,
                census_year=census_year,
                state_fips=feed.state_fips,
                county_fips=county_fips,
                tract_geoid=tract_geoid,
            )
            geo_ids = {card.id for card in cards}
        allowed = geo_ids if allowed is None else (allowed & geo_ids)

    return allowed


@router.get("/routes", response_model=FeatureCollection)
def routes_geojson(
    bbox: str | None = Query(
        default=None,
        description="Optional minLon,minLat,maxLon,maxLat. Omit to return routes within limit with no bbox filter.",
    ),
    feed_id: uuid.UUID | None = None,
    feed_import_id: uuid.UUID | None = Query(
        default=None,
        description="Optional: restrict to one GTFS import snapshot",
    ),
    state_fips: str | None = Query(
        default=None,
        description="Restrict to feeds registered to a state (resolved via feeds.state_fips).",
    ),
    agency_id: uuid.UUID | None = Query(
        default=None, description="Restrict to routes operated by one agency (agencies.id)."
    ),
    county_fips: str | None = Query(
        default=None,
        description="Restrict to agencies serving this county (needs feed_import_id + census_year).",
    ),
    tract_geoid: str | None = Query(
        default=None,
        description="Restrict to agencies serving this tract (needs feed_import_id + census_year).",
    ),
    census_year: int | None = Query(
        default=None, description="Census vintage used to resolve county_fips/tract_geoid."
    ),
    limit: int | None = Query(default=None, ge=1, le=50000),
    db: Session = Depends(get_session),
) -> FeatureCollection:
    """Return route shapes as GeoJSON, joined to their route metadata."""
    try:
        bbox_tuple = parse_bbox_param(bbox)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    state_feed_ids = _resolve_state_feed_ids(db, state_fips)
    if state_feed_ids is not None and not state_feed_ids:
        return FeatureCollection(features=[])

    allowed_agency_ids = _resolve_route_agency_filter(
        db,
        agency_id=agency_id,
        feed_import_id=feed_import_id,
        county_fips=county_fips,
        tract_geoid=tract_geoid,
        census_year=census_year,
    )
    if allowed_agency_ids is not None and not allowed_agency_ids:
        return FeatureCollection(features=[])

    effective_limit = limit
    params: dict[str, Any] = {}
    if effective_limit is not None:
        params["limit"] = effective_limit
    agency_clause = ""
    if allowed_agency_ids is not None:
        agency_clause = "AND r.agency_id = ANY(CAST(:agency_ids AS uuid[]))"
        params["agency_ids"] = list(allowed_agency_ids)
    scope_clause = ""
    if state_feed_ids is not None:
        scope_clause = "AND s.feed_id = ANY(CAST(:state_feed_ids AS uuid[]))"
        params["state_feed_ids"] = state_feed_ids
    if feed_import_id is not None:
        fi = db.get(models.FeedImport, feed_import_id)
        if fi is None:
            raise HTTPException(status_code=404, detail="feed_import_id not found")
        if feed_id is not None and fi.feed_id != feed_id:
            raise HTTPException(
                status_code=400,
                detail="feed_import_id does not belong to feed_id",
            )
        scope_clause = "AND r.feed_import_id = CAST(:scope_feed_import AS uuid)"
        params["scope_feed_import"] = feed_import_id

    sql = """
        WITH route_agg AS (
            SELECT
                t.feed_id,
                t.feed_import_id,
                t.route_id,
                COUNT(DISTINCT t.trip_id) AS trip_count,
                COUNT(DISTINCT st.stop_id) AS stop_count
            FROM trips t
            LEFT JOIN stop_times st
              ON st.feed_id = t.feed_id
             AND st.feed_import_id = t.feed_import_id
             AND st.trip_id = t.trip_id
            GROUP BY t.feed_id, t.feed_import_id, t.route_id
        )
        SELECT DISTINCT ON (s.feed_id, s.feed_import_id, s.shape_id)
            r.feed_import_id AS feed_import_id,
            s.feed_id,
            s.shape_id,
            r.route_id,
            r.agency_id,
            r.short_name,
            r.long_name,
            r.route_type,
            r.color,
            COALESCE(
                r.semantic->'ai_route_market'->>'segment',
                CASE r.normalized->'ibg'->>'distance_segment_hint'
                    WHEN 'long_distance' THEN 'intercity'
                    WHEN 'short_distance' THEN 'intracity'
                    ELSE NULL
                END,
                CASE
                    WHEN r.route_type IN (101, 102, 103) THEN 'intercity'
                    ELSE 'intracity'
                END
            ) AS route_market_segment,
            COALESCE(
                (r.semantic->'ai_route_market'->>'confidence')::float,
                CASE
                    WHEN r.normalized->'ibg'->>'distance_segment_hint' IN ('long_distance', 'short_distance')
                    THEN 0.4
                    ELSE NULL
                END,
                0.3
            ) AS route_market_confidence,
            COALESCE((r.normalized->'ibg'->>'weekly_trips_estimated')::float, 0) AS weekly_trips_estimated,
            COALESCE((r.normalized->'ibg'->>'max_shape_length_km')::float, 0) AS max_shape_length_km,
            r.normalized->'ibg'->>'distance_segment_hint' AS distance_segment_hint,
            COALESCE(ra.trip_count, 0) AS trip_count,
            COALESCE(ra.stop_count, 0) AS stop_count,
            ST_AsGeoJSON(s.geom) AS geom
        FROM shapes s
        JOIN trips t
          ON t.feed_id = s.feed_id
         AND t.feed_import_id = s.feed_import_id
         AND t.shape_id = s.shape_id
        JOIN routes r
          ON r.feed_id = t.feed_id
         AND r.feed_import_id = t.feed_import_id
         AND r.route_id = t.route_id
        LEFT JOIN route_agg ra
          ON ra.feed_id = r.feed_id
         AND ra.feed_import_id = r.feed_import_id
         AND ra.route_id = r.route_id
        WHERE s.geom IS NOT NULL
          {bbox_clause}
          {feed_clause}
          {scope_clause}
          {agency_clause}
        {limit_clause}
    """
    bbox_clause = ""
    feed_clause = ""
    limit_clause = "LIMIT :limit" if effective_limit is not None else ""
    if bbox_tuple:
        bbox_clause = (
            "AND s.geom && ST_MakeEnvelope(:min_lon, :min_lat, :max_lon, :max_lat, 4326)"
        )
        params.update(
            min_lon=bbox_tuple[0], min_lat=bbox_tuple[1], max_lon=bbox_tuple[2], max_lat=bbox_tuple[3]
        )
    if feed_id:
        feed_clause = "AND s.feed_id = CAST(:feed_id AS uuid)"
        params["feed_id"] = feed_id

    rows = db.execute(
        text(
            sql.format(
                bbox_clause=bbox_clause,
                feed_clause=feed_clause,
                scope_clause=scope_clause,
                agency_clause=agency_clause,
                limit_clause=limit_clause,
            )
        ),
        params,
    ).all()
    features: list[dict[str, Any]] = []
    for r in rows:
        m = r._mapping
        features.append(
            {
                "type": "Feature",
                "geometry": _safe_geojson(m["geom"]),
                "properties": {
                    "feed_id": str(m["feed_id"]),
                    "feed_import_id": str(m["feed_import_id"]),
                    "shape_id": m["shape_id"],
                    "route_id": m["route_id"],
                    "agency_id": str(m["agency_id"]) if m["agency_id"] is not None else None,
                    "short_name": m["short_name"],
                    "long_name": m["long_name"],
                    "route_type": m["route_type"],
                    "color": m["color"],
                    "route_market_segment": m["route_market_segment"],
                    "route_market_confidence": m["route_market_confidence"],
                    "weekly_trips_estimated": float(m["weekly_trips_estimated"] or 0),
                    "max_shape_length_km": float(m["max_shape_length_km"] or 0),
                    "distance_segment_hint": m["distance_segment_hint"],
                    "trip_count": int(m["trip_count"] or 0),
                    "stop_count": int(m["stop_count"] or 0),
                },
            }
        )
    return FeatureCollection(features=features)


@router.get("/stops", response_model=FeatureCollection)
def stops_geojson(
    bbox: str | None = Query(
        default=None,
        description="Optional minLon,minLat,maxLon,maxLat. Omit to return stops within limit with no bbox filter.",
    ),
    feed_id: uuid.UUID | None = None,
    feed_import_id: uuid.UUID | None = Query(
        default=None,
        description="Optional: restrict to one GTFS import snapshot",
    ),
    state_fips: str | None = Query(
        default=None,
        description="Restrict to feeds registered to a state (resolved via feeds.state_fips).",
    ),
    limit: int | None = Query(default=None, ge=1, le=100000),
    db: Session = Depends(get_session),
) -> FeatureCollection:
    try:
        bbox_tuple = parse_bbox_param(bbox)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    state_feed_ids = _resolve_state_feed_ids(db, state_fips)
    if state_feed_ids is not None and not state_feed_ids:
        return FeatureCollection(features=[])

    effective_limit = limit
    params: dict[str, Any] = {}
    if effective_limit is not None:
        params["limit"] = effective_limit
    scope_clause = ""
    if state_feed_ids is not None:
        scope_clause = "AND s.feed_id = ANY(CAST(:state_feed_ids AS uuid[]))"
        params["state_feed_ids"] = state_feed_ids
    if feed_import_id is not None:
        fi = db.get(models.FeedImport, feed_import_id)
        if fi is None:
            raise HTTPException(status_code=404, detail="feed_import_id not found")
        if feed_id is not None and fi.feed_id != feed_id:
            raise HTTPException(
                status_code=400,
                detail="feed_import_id does not belong to feed_id",
            )
        scope_clause = "AND s.feed_import_id = CAST(:scope_feed_import AS uuid)"
        params["scope_feed_import"] = feed_import_id

    sql = """
        WITH stop_agg AS (
            SELECT
                st.feed_id,
                st.feed_import_id,
                st.stop_id,
                COUNT(*) AS visit_count,
                COUNT(DISTINCT t.route_id) AS route_count
            FROM stop_times st
            JOIN trips t
              ON t.feed_id = st.feed_id
             AND t.feed_import_id = st.feed_import_id
             AND t.trip_id = st.trip_id
            GROUP BY st.feed_id, st.feed_import_id, st.stop_id
        )
        SELECT
            s.feed_import_id AS feed_import_id,
            s.feed_id,
            s.stop_id,
            s.name,
            s.stop_code,
            COALESCE(sa.visit_count, 0) AS visit_count,
            COALESCE(sa.route_count, 0) AS route_count,
            ST_AsGeoJSON(s.geom) AS geom
        FROM stops s
        LEFT JOIN stop_agg sa
          ON sa.feed_id = s.feed_id
         AND sa.feed_import_id = s.feed_import_id
         AND sa.stop_id = s.stop_id
        WHERE s.geom IS NOT NULL
          {bbox_clause}
          {feed_clause}
          {scope_clause}
        {limit_clause}
    """
    bbox_clause = ""
    feed_clause = ""
    limit_clause = "LIMIT :limit" if effective_limit is not None else ""
    if bbox_tuple:
        bbox_clause = (
            "AND s.geom && ST_MakeEnvelope(:min_lon, :min_lat, :max_lon, :max_lat, 4326)"
        )
        params.update(
            min_lon=bbox_tuple[0], min_lat=bbox_tuple[1], max_lon=bbox_tuple[2], max_lat=bbox_tuple[3]
        )
    if feed_id:
        feed_clause = "AND s.feed_id = CAST(:feed_id AS uuid)"
        params["feed_id"] = feed_id

    rows = db.execute(
        text(
            sql.format(
                bbox_clause=bbox_clause,
                feed_clause=feed_clause,
                scope_clause=scope_clause,
                limit_clause=limit_clause,
            )
        ),
        params,
    ).all()
    features = [
        {
            "type": "Feature",
            "geometry": _safe_geojson(r._mapping["geom"]),
            "properties": {
                "feed_id": str(r._mapping["feed_id"]),
                "feed_import_id": str(r._mapping["feed_import_id"]),
                "stop_id": r._mapping["stop_id"],
                "name": r._mapping["name"],
                "stop_code": r._mapping["stop_code"],
                "visit_count": int(r._mapping["visit_count"] or 0),
                "route_count": int(r._mapping["route_count"] or 0),
                "importance_tier": _stop_importance_tier(
                    route_count=int(r._mapping["route_count"] or 0),
                    visit_count=int(r._mapping["visit_count"] or 0),
                ),
            },
        }
        for r in rows
    ]
    return FeatureCollection(features=features)


def _stop_importance_tier(*, route_count: int, visit_count: int) -> str:
    """Coarse three-tier classification used to drive map marker color.

    - hub: serves three or more distinct routes (clear transfer point) or has very high traffic
    - major: serves at least two routes, or moderately high visits
    - local: everything else, including unscheduled stops
    """
    if route_count >= 3 or visit_count >= 500:
        return "hub"
    if route_count >= 2 or visit_count >= 150:
        return "major"
    return "local"


def _safe_geojson(value: str | None) -> dict[str, Any] | None:
    if value is None:
        return None
    import json

    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return None


@router.get("/route-schedule")
def route_schedule(
    feed_import_id: uuid.UUID = Query(..., description="GTFS import snapshot UUID"),
    route_id: str = Query(..., description="GTFS route_id"),
    max_trips: int = Query(default=60, ge=1, le=300),
    db: Session = Depends(get_session),
) -> dict[str, Any]:
    """Stop-times schedule for a single route, grouped by trip.

    Returns stops ordered by stop_sequence and trips ordered by their first
    departure time. Departure times are in seconds since midnight (GTFS
    standard; values >86400 indicate post-midnight trips).
    """
    fi = db.get(models.FeedImport, feed_import_id)
    if fi is None:
        raise HTTPException(status_code=404, detail="feed_import_id not found")

    count_row = db.execute(
        text(
            "SELECT COUNT(DISTINCT trip_id) FROM trips"
            " WHERE feed_import_id = CAST(:fi AS uuid) AND route_id = :rid"
        ),
        {"fi": str(feed_import_id), "rid": route_id},
    ).scalar_one_or_none()
    total_trips = int(count_row or 0)
    if total_trips == 0:
        raise HTTPException(status_code=404, detail="No trips found for this route")

    rows = db.execute(
        text("""
            WITH selected_trips AS (
                SELECT DISTINCT ON (t.trip_id)
                    t.trip_id, t.service_id, t.direction_id, t.headsign
                FROM trips t
                WHERE t.feed_import_id = CAST(:fi AS uuid)
                  AND t.route_id = :rid
                LIMIT :max_trips
            )
            SELECT
                st.trip_id,
                st.stop_id,
                COALESCE(s.name, st.stop_id)    AS stop_name,
                st.stop_sequence,
                st.departure_seconds,
                rt.service_id,
                rt.direction_id,
                rt.headsign,
                COALESCE(cal.monday,    false)  AS monday,
                COALESCE(cal.tuesday,   false)  AS tuesday,
                COALESCE(cal.wednesday, false)  AS wednesday,
                COALESCE(cal.thursday,  false)  AS thursday,
                COALESCE(cal.friday,    false)  AS friday,
                COALESCE(cal.saturday,  false)  AS saturday,
                COALESCE(cal.sunday,    false)  AS sunday
            FROM stop_times st
            JOIN selected_trips rt ON rt.trip_id = st.trip_id
            LEFT JOIN stops s
              ON s.feed_import_id = CAST(:fi AS uuid)
             AND s.stop_id = st.stop_id
            LEFT JOIN calendar cal
              ON cal.feed_import_id = CAST(:fi AS uuid)
             AND cal.service_id = rt.service_id
            WHERE st.feed_import_id = CAST(:fi AS uuid)
              AND st.departure_seconds IS NOT NULL
            ORDER BY st.trip_id, st.stop_sequence
        """),
        {"fi": str(feed_import_id), "rid": route_id, "max_trips": max_trips},
    ).all()

    trips: dict[str, dict[str, Any]] = {}
    stops_meta: dict[str, tuple[int, str]] = {}

    for r in rows:
        m = r._mapping
        trip_id = m["trip_id"]
        if trip_id not in trips:
            days = "".join(
                c if m[col] else "·"
                for col, c in [
                    ("monday", "M"), ("tuesday", "T"), ("wednesday", "W"),
                    ("thursday", "T"), ("friday", "F"), ("saturday", "S"), ("sunday", "S"),
                ]
            )
            trips[trip_id] = {
                "trip_id": trip_id,
                "direction_id": m["direction_id"],
                "headsign": m["headsign"],
                "service_id": m["service_id"],
                "service_days": days,
                "departures": {},
            }
        sid = m["stop_id"]
        dep = m["departure_seconds"]
        trips[trip_id]["departures"][sid] = int(dep)
        seq = int(m["stop_sequence"])
        if sid not in stops_meta or stops_meta[sid][0] > seq:
            stops_meta[sid] = (seq, str(m["stop_name"] or sid))

    stops_list = sorted(
        [{"stop_sequence": seq, "stop_id": sid, "stop_name": name}
         for sid, (seq, name) in stops_meta.items()],
        key=lambda x: x["stop_sequence"],
    )
    first_stop_id = stops_list[0]["stop_id"] if stops_list else None

    def _trip_sort(t: dict[str, Any]) -> int:
        dep = t["departures"]
        if first_stop_id and first_stop_id in dep:
            return dep[first_stop_id]
        return min(dep.values()) if dep else 999_999

    trips_list = sorted(trips.values(), key=_trip_sort)

    return {
        "route_id": route_id,
        "feed_import_id": str(feed_import_id),
        "stops": stops_list,
        "trips": trips_list,
        "total_trips": total_trips,
        "truncated": total_trips > max_trips,
    }
