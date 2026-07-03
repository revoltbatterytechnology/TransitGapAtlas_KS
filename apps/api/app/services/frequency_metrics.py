"""Schedule-derived frequency metrics from GTFS ``stop_times`` + ``calendar``.

Replaces the legacy ``trips_per_stop / 40`` heuristic with concrete headway
and service-span aggregates per stop, per route, and per agency feed.

Filters to weekday service (calendar.monday/tuesday/.../friday) across the
full schedule day — no time-window restriction.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)



@dataclass
class FeedFrequencyRollup:
    feed_id: uuid.UUID
    feed_import_id: uuid.UUID | None
    agency_feed_name: str | None
    stops_with_service: int
    trips_total: int
    routes_total: int
    avg_peak_headway_min: float | None
    median_peak_headway_min: float | None
    service_span_hours: float | None
    frequency_score: float | None


def _seconds_to_minutes(seconds: float | None) -> float | None:
    if seconds is None:
        return None
    return round(float(seconds) / 60.0, 1)


def _headway_score(median_headway_min: float | None) -> float | None:
    """Map median headway to a 0-100 service-quality score."""
    if median_headway_min is None:
        return None
    breakpoints = [(10.0, 100.0), (15.0, 85.0), (30.0, 60.0), (60.0, 30.0), (120.0, 0.0)]
    if median_headway_min <= breakpoints[0][0]:
        return 100.0
    if median_headway_min >= breakpoints[-1][0]:
        return 0.0
    for (x0, y0), (x1, y1) in zip(breakpoints, breakpoints[1:]):
        if x0 <= median_headway_min <= x1:
            ratio = (median_headway_min - x0) / (x1 - x0)
            return round(y0 + ratio * (y1 - y0), 1)
    return None


def tract_frequency_score(
    *, departure_count: int, avg_headway_min: float | None
) -> float | None:
    if departure_count <= 0:
        return None
    if departure_count <= 2:
        return 10.0
    return _headway_score(avg_headway_min)


def per_feed_frequency(
    db: Session, *, feed_import_id: uuid.UUID | None = None
) -> list[dict[str, Any]]:
    """Return one row per agency feed with average + median headway."""
    where = []
    params: dict[str, Any] = {}
    if feed_import_id is not None:
        where.append("st.feed_import_id = :feed_import_id")
        params["feed_import_id"] = feed_import_id
    where_sql = ("AND " + " AND ".join(where)) if where else ""

    sql = text(
        f"""
        WITH weekday_trips AS (
            SELECT st.feed_id,
                   st.feed_import_id,
                   st.stop_id,
                   st.trip_id,
                   st.departure_seconds AS dep_seconds,
                   t.route_id
              FROM stop_times st
              JOIN trips t
                ON t.feed_id = st.feed_id
               AND t.feed_import_id = st.feed_import_id
               AND t.trip_id = st.trip_id
             WHERE st.departure_seconds IS NOT NULL
               AND EXISTS (
                       SELECT 1
                         FROM calendar c
                        WHERE c.feed_id = t.feed_id
                          AND c.feed_import_id = t.feed_import_id
                          AND c.service_id = t.service_id
                          AND (c.monday OR c.tuesday OR c.wednesday OR c.thursday OR c.friday)
                   )
               {where_sql}
        ),
        per_stop_headway AS (
            SELECT feed_id,
                   feed_import_id,
                   stop_id,
                   (MAX(dep_seconds) - MIN(dep_seconds))::float
                       / NULLIF(COUNT(*) - 1, 0) AS headway_seconds
              FROM weekday_trips
             GROUP BY feed_id, feed_import_id, stop_id
            HAVING COUNT(*) >= 2
        ),
        feed_aggregate AS (
            SELECT wt.feed_id,
                   (MAX(wt.feed_import_id::text))::uuid AS feed_import_id,
                   COUNT(DISTINCT wt.stop_id) AS stops_with_service,
                   COUNT(DISTINCT wt.trip_id) AS trips_total,
                   COUNT(DISTINCT wt.route_id) AS routes_total,
                   AVG(psh.headway_seconds) AS avg_headway_seconds,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY psh.headway_seconds) AS median_headway_seconds,
                   (MAX(wt.dep_seconds) - MIN(wt.dep_seconds))::float / 3600.0 AS service_span_hours
              FROM weekday_trips wt
              LEFT JOIN per_stop_headway psh
                ON psh.feed_id = wt.feed_id
               AND psh.feed_import_id = wt.feed_import_id
               AND psh.stop_id = wt.stop_id
             GROUP BY wt.feed_id
        )
        SELECT fa.feed_id,
               fa.feed_import_id,
               af.name AS feed_name,
               fa.stops_with_service,
               fa.trips_total,
               fa.routes_total,
               fa.avg_headway_seconds,
               fa.median_headway_seconds,
               fa.service_span_hours
          FROM feed_aggregate fa
          LEFT JOIN feeds af ON af.id = fa.feed_id
         ORDER BY fa.median_headway_seconds ASC NULLS LAST
        """
    )
    rows = db.execute(sql, params).all()
    out: list[dict[str, Any]] = []
    for r in rows:
        avg_headway = _seconds_to_minutes(r.avg_headway_seconds)
        median_headway = _seconds_to_minutes(r.median_headway_seconds)
        out.append(
            {
                "feed_id": str(r.feed_id),
                "feed_import_id": str(r.feed_import_id) if r.feed_import_id else None,
                "agency_feed_name": r.feed_name,
                "stops_with_service": int(r.stops_with_service or 0),
                "trips_total": int(r.trips_total or 0),
                "routes_total": int(r.routes_total or 0),
                "avg_peak_headway_min": avg_headway,
                "median_peak_headway_min": median_headway,
                "service_span_hours": (
                    round(float(r.service_span_hours), 2)
                    if r.service_span_hours is not None
                    else None
                ),
                "frequency_score": _headway_score(median_headway),
            }
        )
    return out


def _weekday_peak_stop_headway_cte(*, scope: str) -> str:
    """SQL CTEs producing one ``stop_headway`` row per stop with the median
    consecutive weekday headway (seconds). ``scope`` is an extra predicate on
    ``stop_times st`` (e.g. a feed-import or state-feeds filter).
    """
    return f"""
        peak_dep AS (
            SELECT st.feed_id,
                   st.feed_import_id,
                   st.stop_id,
                   st.departure_seconds AS dep
              FROM stop_times st
              JOIN trips t
                ON t.feed_id = st.feed_id
               AND t.feed_import_id = st.feed_import_id
               AND t.trip_id = st.trip_id
             WHERE st.departure_seconds IS NOT NULL
               {scope}
               AND EXISTS (
                       SELECT 1 FROM calendar c
                        WHERE c.feed_id = t.feed_id
                          AND c.feed_import_id = t.feed_import_id
                          AND c.service_id = t.service_id
                          AND (c.monday OR c.tuesday OR c.wednesday OR c.thursday OR c.friday)
                   )
        ),
        gaps AS (
            SELECT feed_id, feed_import_id, stop_id,
                   dep - LAG(dep) OVER (
                       PARTITION BY feed_id, feed_import_id, stop_id ORDER BY dep
                   ) AS gap_seconds
              FROM peak_dep
        ),
        stop_headway AS (
            SELECT feed_id, feed_import_id, stop_id,
                   COUNT(*) AS departure_count,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY gap_seconds)
                       FILTER (WHERE gap_seconds IS NOT NULL AND gap_seconds > 0)
                       AS median_gap_seconds
              FROM gaps
             GROUP BY feed_id, feed_import_id, stop_id
            HAVING COUNT(*) >= 2
        )
    """


def compute_stop_frequency_scores(
    db: Session,
    *,
    feed_import_id: uuid.UUID | None = None,
    state_fips: str | None = None,
) -> list[dict[str, Any]]:
    """Per-stop weekday frequency score from consecutive headways.

    Returns one row per stop with ``median_headway_min``, ``frequency_score``
    (0-100 via :func:`_headway_score`) and ``departure_count``. Requires at
    least two departures per stop.
    """
    params: dict[str, Any] = {}
    scope = ""
    if feed_import_id is not None:
        scope = "AND st.feed_import_id = :feed_import_id"
        params["feed_import_id"] = feed_import_id
    elif state_fips is not None:
        scope = "AND st.feed_id IN (SELECT id FROM feeds WHERE state_fips = :state_fips)"
        params["state_fips"] = state_fips.zfill(2)

    sql = text(
        f"WITH {_weekday_peak_stop_headway_cte(scope=scope)} "
        "SELECT feed_id, feed_import_id, stop_id, departure_count, median_gap_seconds "
        "FROM stop_headway"
    )
    out: list[dict[str, Any]] = []
    for r in db.execute(sql, params).mappings().all():
        headway_min = _seconds_to_minutes(r["median_gap_seconds"])
        out.append(
            {
                "feed_id": str(r["feed_id"]),
                "feed_import_id": str(r["feed_import_id"]) if r["feed_import_id"] else None,
                "stop_id": r["stop_id"],
                "departure_count": int(r["departure_count"] or 0),
                "median_headway_min": headway_min,
                "frequency_score": _headway_score(headway_min),
            }
        )
    return out


def compute_tract_frequency_scores(
    db: Session,
    *,
    state_fips: str,
    feed_import_id: uuid.UUID | None = None,
    vintage: int | None = None,
) -> dict[str, dict[str, Any]]:
    """Aggregate stop-level frequency scores to tracts (population-weighted).

    Each in-state tract collects the stops whose point geometry falls inside it
    and averages their stop ``frequency_score``, weighting each stop by the ACS
    population within 500 m of the stop (area-allocated from census tracts of the
    given ``vintage``). When population data is unavailable for a tract (weights
    sum to 0, or ``vintage`` is None) it falls back to an equal-weight mean — the
    plan's documented fallback. Returns ``{geoid: {frequency_score,
    avg_headway_min, stop_count, departure_count, population_weight}}``.
    """
    state_fips = state_fips.zfill(2)
    params: dict[str, Any] = {
        "state_fips": state_fips,
    }
    scope = "AND st.feed_id IN (SELECT id FROM feeds WHERE state_fips = :state_fips)"
    if feed_import_id is not None:
        scope = "AND st.feed_import_id = :feed_import_id"
        params["feed_import_id"] = feed_import_id

    if vintage is not None:
        params["vintage"] = int(vintage)
        pop_expr = """
            COALESCE((
                SELECT SUM(ci.population_count * (
                    ST_Area(ST_Intersection(
                        cg2.geom,
                        ST_Buffer(s.geom::geography, 500)::geometry
                    )::geography) / NULLIF(ST_Area(cg2.geom::geography), 0)
                ))
                  FROM census_geographies cg2
                  JOIN census_indicators ci
                    ON ci.census_geography_id = cg2.id AND ci.vintage = :vintage
                 WHERE cg2.geo_type = 'tract'
                   AND cg2.state_fips = :state_fips
                   AND ST_DWithin(cg2.geom::geography, s.geom::geography, 500)
            ), 0.0)
        """
    else:
        pop_expr = "0.0"

    sql = text(
        f"""
        WITH {_weekday_peak_stop_headway_cte(scope=scope)},
        stop_geo AS (
            SELECT sh.median_gap_seconds, sh.departure_count, s.geom,
                   {pop_expr} AS pop_500m
              FROM stop_headway sh
              JOIN stops s
                ON s.feed_id = sh.feed_id
               AND s.feed_import_id = sh.feed_import_id
               AND s.stop_id = sh.stop_id
             WHERE s.geom IS NOT NULL
        )
        SELECT cg.geoid AS geoid,
               sg.median_gap_seconds AS median_gap_seconds,
               sg.departure_count AS departure_count,
               sg.pop_500m AS pop_500m
          FROM census_geographies cg
          JOIN stop_geo sg ON ST_Intersects(sg.geom, cg.geom)
         WHERE cg.geo_type = 'tract'
           AND cg.state_fips = :state_fips
        """
    )

    per_tract: dict[str, dict[str, list[float]]] = {}
    for r in db.execute(sql, params).mappings().all():
        headway_min = _seconds_to_minutes(r["median_gap_seconds"])
        score = _headway_score(headway_min)
        if score is None:
            continue
        bucket = per_tract.setdefault(
            r["geoid"], {"scores": [], "headways": [], "deps": [], "weights": []}
        )
        bucket["scores"].append(score)
        bucket["headways"].append(headway_min if headway_min is not None else 0.0)
        bucket["deps"].append(float(r["departure_count"] or 0))
        bucket["weights"].append(max(float(r["pop_500m"] or 0.0), 0.0))

    out: dict[str, dict[str, Any]] = {}
    for geoid, bucket in per_tract.items():
        scores = bucket["scores"]
        headways = [h for h in bucket["headways"] if h > 0]
        weights = bucket["weights"]
        total_weight = sum(weights)
        if total_weight > 0:
            freq = sum(s * w for s, w in zip(scores, weights)) / total_weight
        else:
            freq = sum(scores) / len(scores)
        out[geoid] = {
            "frequency_score": round(freq, 1),
            "avg_headway_min": (
                round(sum(headways) / len(headways), 1) if headways else None
            ),
            "stop_count": len(scores),
            "departure_count": int(sum(bucket["deps"])),
            "population_weight": round(total_weight, 1),
        }
    return out


def state_frequency_summary(
    db: Session, *, state_fips: str
) -> dict[str, Any]:
    """Population-weighted feed-level frequency rollup for one state."""
    rows = db.execute(
        text(
            """
            SELECT af.id AS feed_id, af.name
              FROM feeds af
             WHERE af.state_fips = :state_fips
            """
        ),
        {"state_fips": state_fips},
    ).all()
    if not rows:
        return {
            "state_fips": state_fips,
            "feed_count": 0,
            "average_score": None,
            "feeds": [],
        }
    feed_ids = {str(r.feed_id) for r in rows}
    feeds = [
        feed for feed in per_feed_frequency(db) if feed["feed_id"] in feed_ids
    ]
    scores = [f["frequency_score"] for f in feeds if f["frequency_score"] is not None]
    avg = sum(scores) / len(scores) if scores else None
    return {
        "state_fips": state_fips,
        "feed_count": len(feeds),
        "average_score": round(avg, 2) if avg is not None else None,
        "feeds": feeds,
    }
