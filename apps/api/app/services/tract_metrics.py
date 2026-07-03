"""Compute tract-level operational source metrics from GTFS + gap + accessibility snapshots."""

from __future__ import annotations

import logging
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db import models

logger = logging.getLogger(__name__)

DOW_LABELS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def compute_tract_metrics_for_run(
    db: Session,
    *,
    analysis_run_id: uuid.UUID,
    state_fips: str,
    accessibility_run_id: uuid.UUID | None = None,
    buffer_m: float = 500.0,
) -> int:
    """Persist source operational columns for every tract in the gap run."""
    run = db.get(models.AnalysisRun, analysis_run_id)
    if run is None:
        raise ValueError(f"analysis run not found: {analysis_run_id}")
    state_fips = state_fips.zfill(2)
    vintage = int((run.params or {}).get("demographics_vintage") or 2022)
    raw_import_id = (run.params or {}).get("feed_import_id")
    feed_import_id = uuid.UUID(raw_import_id) if raw_import_id else None
    stop_feed_clause = (
        "AND s.feed_import_id = :feed_import_id" if feed_import_id is not None else ""
    )
    now = datetime.now(UTC)
    t_start = time.monotonic()

    logger.info(
        "tract_metrics compute START run_id=%s state_fips=%s vintage=%s feed_import_id=%s",
        analysis_run_id, state_fips, vintage, feed_import_id,
    )

    tract_rows = db.execute(
        text(
            """
            SELECT gf.metrics->>'geoid' AS geoid,
                   gf.metrics->>'nearest_stop_m' AS nearest_stop_m,
                   gf.metrics->>'nearest_stop_km' AS nearest_stop_km,
                   gf.population_uncovered AS population_uncovered
              FROM gap_findings gf
             WHERE gf.analysis_run_id = :run_id
               AND gf.metrics->>'geoid' IS NOT NULL
            """
        ),
        {"run_id": analysis_run_id},
    ).mappings().all()

    total_tracts = len(tract_rows)
    logger.info("tract_metrics loaded %s gap_findings rows to process", total_tracts)
    if total_tracts == 0:
        logger.warning(
            "tract_metrics run_id=%s: no gap_findings with geoid — overview will be empty. "
            "Check that gap analysis produced findings with metrics.geoid populated.",
            analysis_run_id,
        )

    written = 0
    skipped = 0
    for idx, tr in enumerate(tract_rows):
        geoid = str(tr["geoid"])
        if not geoid.startswith(state_fips):
            logger.debug("tract_metrics skipping geoid=%s (not in state %s)", geoid, state_fips)
            skipped += 1
            continue

        if written % 50 == 0 and written > 0:
            elapsed = time.monotonic() - t_start
            logger.info(
                "tract_metrics progress run_id=%s: %s/%s tracts written (%.1fs elapsed)",
                analysis_run_id, written, total_tracts, elapsed,
            )

        stop_stats = db.execute(
            text(
                f"""
                WITH tract AS (
                    SELECT geom FROM census_geographies
                     WHERE geoid = :geoid AND geo_type = 'tract' AND state_fips = :state_fips
                     LIMIT 1
                ),
                tract_stops AS (
                    SELECT DISTINCT s.feed_id, s.feed_import_id, s.stop_id
                      FROM stops s, tract t
                     WHERE s.geom IS NOT NULL
                       AND ST_Intersects(s.geom, t.geom)
                       AND s.feed_id IN (
                           SELECT id FROM feeds WHERE state_fips = :state_fips
                       )
                       {stop_feed_clause}
                )
                SELECT
                    (SELECT COUNT(*) FROM tract_stops) AS stops_in_tract_count,
                    (
                        SELECT COUNT(DISTINCT tp.route_id)
                          FROM stop_times st
                          JOIN tract_stops ts
                            ON ts.feed_id = st.feed_id
                           AND ts.feed_import_id = st.feed_import_id
                           AND ts.stop_id = st.stop_id
                          JOIN trips tp
                            ON tp.feed_id = st.feed_id
                           AND tp.feed_import_id = st.feed_import_id
                           AND tp.trip_id = st.trip_id
                    ) AS routes_serving_tract_count,
                    (
                        SELECT COUNT(*)
                          FROM stop_times st
                          JOIN tract_stops ts
                            ON ts.feed_id = st.feed_id
                           AND ts.feed_import_id = st.feed_import_id
                           AND ts.stop_id = st.stop_id
                          JOIN trips tp
                            ON tp.feed_id = st.feed_id
                           AND tp.feed_import_id = st.feed_import_id
                           AND tp.trip_id = st.trip_id
                          JOIN calendar c
                            ON c.feed_id = tp.feed_id
                           AND c.feed_import_id = tp.feed_import_id
                           AND c.service_id = tp.service_id
                         WHERE c.monday OR c.tuesday OR c.wednesday OR c.thursday OR c.friday
                    ) AS weekday_trip_departures_count
                """
            ),
            {
                "geoid": geoid,
                "state_fips": state_fips,
                **({"feed_import_id": feed_import_id} if feed_import_id is not None else {}),
            },
        ).mappings().first()

        pop_row = db.execute(
            text(
                """
                SELECT ci.population_count
                  FROM census_geographies cg
                  JOIN census_indicators ci ON ci.census_geography_id = cg.id AND ci.vintage = :vintage
                 WHERE cg.geoid = :geoid AND cg.state_fips = :state_fips AND cg.geo_type = 'tract'
                """
            ),
            {"geoid": geoid, "state_fips": state_fips, "vintage": vintage},
        ).mappings().first()

        if stop_stats is None:
            logger.warning("tract_metrics geoid=%s: no stop_stats row returned", geoid)
        if pop_row is None:
            logger.warning(
                "tract_metrics geoid=%s: no census_indicators row (vintage=%s) — pop will be 0",
                geoid, vintage,
            )

        pop_in_tract = int(pop_row["population_count"] or 0) if pop_row else 0
        pop_within_500m = db.execute(
            text(
                """
                SELECT COALESCE(
                    SUM(ci.population_count * (
                        ST_Area(ST_Intersection(cg.geom, sb.geom)::geography)
                        / NULLIF(ST_Area(cg.geom::geography), 0)
                    ))::bigint,
                    0
                )
                  FROM census_geographies cg
                  JOIN census_indicators ci ON ci.census_geography_id = cg.id AND ci.vintage = :vintage
                  JOIN service_buffers sb ON sb.analysis_run_id = :run_id
                 WHERE cg.geoid = :geoid AND cg.state_fips = :state_fips
                """
            ),
            {"geoid": geoid, "state_fips": state_fips, "vintage": vintage, "run_id": analysis_run_id},
        ).scalar_one()

        jobs_reachable = None
        jobs_total = None
        if accessibility_run_id:
            acc = db.execute(
                text(
                    """
                    SELECT jobs_reachable, jobs_total_region AS jobs_total
                      FROM accessibility_findings
                     WHERE accessibility_run_id = :acc_id AND geoid = :geoid
                     LIMIT 1
                    """
                ),
                {"acc_id": accessibility_run_id, "geoid": geoid},
            ).mappings().first()
            if acc:
                jobs_reachable = acc.get("jobs_reachable")
                jobs_total = acc.get("jobs_total")

        freq = _frequency_by_dow_hour(
            db,
            geoid=geoid,
            state_fips=state_fips,
            feed_import_id=feed_import_id,
        )

        nearest_m = float(tr["nearest_stop_m"]) if tr.get("nearest_stop_m") else None
        nearest_km = float(tr["nearest_stop_km"]) if tr.get("nearest_stop_km") else None

        db.execute(
            text(
                """
                INSERT INTO tract_metrics (
                    id, state_fips, geoid, analysis_run_id, accessibility_run_id,
                    feed_import_id, demographics_vintage,
                    stops_in_tract_count, routes_serving_tract_count,
                    active_routes_count, weekday_trip_departures_count,
                    population_in_tract_count, population_within_500m_count,
                    nearest_stop_distance_m, nearest_stop_distance_km,
                    jobs_reachable_count, jobs_total_in_scope_count,
                    frequency_by_dow_hour, source_computed_at
                ) VALUES (
                    gen_random_uuid(), :state_fips, :geoid, :run_id, :acc_id,
                    CAST(:feed_import_id AS uuid), :vintage,
                    :stops, :routes, :routes, :weekday_trips,
                    :pop_tract, :pop_500m,
                    :nearest_m, :nearest_km,
                    :jobs_reachable, :jobs_total,
                    CAST(:freq AS jsonb), :now
                )
                ON CONFLICT (state_fips, geoid, analysis_run_id)
                DO UPDATE SET
                    accessibility_run_id = EXCLUDED.accessibility_run_id,
                    feed_import_id = EXCLUDED.feed_import_id,
                    demographics_vintage = EXCLUDED.demographics_vintage,
                    stops_in_tract_count = EXCLUDED.stops_in_tract_count,
                    routes_serving_tract_count = EXCLUDED.routes_serving_tract_count,
                    active_routes_count = EXCLUDED.active_routes_count,
                    weekday_trip_departures_count = EXCLUDED.weekday_trip_departures_count,
                    population_in_tract_count = EXCLUDED.population_in_tract_count,
                    population_within_500m_count = EXCLUDED.population_within_500m_count,
                    nearest_stop_distance_m = EXCLUDED.nearest_stop_distance_m,
                    nearest_stop_distance_km = EXCLUDED.nearest_stop_distance_km,
                    jobs_reachable_count = EXCLUDED.jobs_reachable_count,
                    jobs_total_in_scope_count = EXCLUDED.jobs_total_in_scope_count,
                    frequency_by_dow_hour = EXCLUDED.frequency_by_dow_hour,
                    source_computed_at = EXCLUDED.source_computed_at
                """
            ),
            {
                "state_fips": state_fips,
                "geoid": geoid,
                "run_id": analysis_run_id,
                "acc_id": accessibility_run_id,
                "feed_import_id": feed_import_id,
                "vintage": vintage,
                "stops": int(stop_stats["stops_in_tract_count"] or 0) if stop_stats else 0,
                "routes": int(stop_stats["routes_serving_tract_count"] or 0) if stop_stats else 0,
                "weekday_trips": int(stop_stats["weekday_trip_departures_count"] or 0) if stop_stats else 0,
                "pop_tract": pop_in_tract,
                "pop_500m": int(pop_within_500m or 0),
                "nearest_m": nearest_m,
                "nearest_km": nearest_km,
                "jobs_reachable": jobs_reachable,
                "jobs_total": jobs_total,
                "freq": freq,
                "now": now,
            },
        )
        written += 1

    db.commit()
    elapsed = time.monotonic() - t_start
    logger.info(
        "tract_metrics compute DONE run_id=%s written=%s skipped=%s total_input=%s elapsed=%.1fs",
        analysis_run_id, written, skipped, total_tracts, elapsed,
    )
    if written == 0 and total_tracts > 0:
        logger.error(
            "tract_metrics run_id=%s: 0 rows written from %s input rows — "
            "all tracts were skipped (state_fips mismatch?). Overview will be empty.",
            analysis_run_id, total_tracts,
        )
    return written


def _frequency_by_dow_hour(
    db: Session,
    *,
    geoid: str,
    state_fips: str,
    feed_import_id: uuid.UUID | None = None,
) -> str:
    import json

    stop_feed_clause = (
        "AND s.feed_import_id = :feed_import_id" if feed_import_id is not None else ""
    )
    rows = db.execute(
        text(
            f"""
            WITH tract AS (
                SELECT geom FROM census_geographies
                 WHERE geoid = :geoid AND geo_type = 'tract' AND state_fips = :state_fips
                 LIMIT 1
            ),
            tract_stops AS (
                SELECT s.feed_id, s.feed_import_id, s.stop_id
                  FROM stops s, tract t
                 WHERE s.geom IS NOT NULL AND ST_Intersects(s.geom, t.geom)
                   AND s.feed_id IN (
                       SELECT id FROM feeds WHERE state_fips = :state_fips
                   )
                   {stop_feed_clause}
            ),
            departures AS (
                SELECT d.dow,
                       COALESCE(
                           (st.departure_seconds / 3600)::int,
                           EXTRACT(HOUR FROM st.departure_time)::int
                       ) AS hr
                  FROM stop_times st
                  JOIN tract_stops ts
                    ON ts.feed_id = st.feed_id
                   AND ts.feed_import_id = st.feed_import_id
                   AND ts.stop_id = st.stop_id
                  JOIN trips tp
                    ON tp.feed_id = st.feed_id
                   AND tp.feed_import_id = st.feed_import_id
                   AND tp.trip_id = st.trip_id
                  JOIN calendar c
                    ON c.feed_id = tp.feed_id
                   AND c.feed_import_id = tp.feed_import_id
                   AND c.service_id = tp.service_id
                  CROSS JOIN LATERAL (
                      SELECT unnest(ARRAY_REMOVE(ARRAY[
                          CASE WHEN c.monday THEN 'Mon' END,
                          CASE WHEN c.tuesday THEN 'Tue' END,
                          CASE WHEN c.wednesday THEN 'Wed' END,
                          CASE WHEN c.thursday THEN 'Thu' END,
                          CASE WHEN c.friday THEN 'Fri' END,
                          CASE WHEN c.saturday THEN 'Sat' END,
                          CASE WHEN c.sunday THEN 'Sun' END
                      ], NULL)) AS dow
                  ) d
                 WHERE st.departure_seconds IS NOT NULL OR st.departure_time IS NOT NULL
            )
            SELECT dow, hr, COUNT(*) AS n
              FROM departures
             GROUP BY 1, 2
            """
        ),
        {
            "geoid": geoid,
            "state_fips": state_fips,
            **({"feed_import_id": feed_import_id} if feed_import_id is not None else {}),
        },
    ).mappings().all()

    grid: dict[str, dict[str, int]] = {d: {} for d in DOW_LABELS}
    for row in rows:
        dow = str(row["dow"])
        hr = str(int(row["hr"]))
        grid.setdefault(dow, {})[hr] = int(row["n"])
    return json.dumps(grid)
