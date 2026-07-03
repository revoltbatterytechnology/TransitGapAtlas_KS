"""Tract-based gap analysis with stop-buffer accessibility, scoring, and county rollup.

For each analysis run we:

1. Build a stop-based ``service_buffer`` by buffering ``stops.geom`` (not route shapes).
2. Persist one ``gap_finding`` per census tract; tracts inside the buffer are
   ``severity = covered`` (gray on the map, no nearest-stop metrics).
3. Score gaps using request-provided equity weights (population, mobility need, distance).
4. Compute nearest-stop metrics (``nearest_stop_m``, ``nearest_stop_km``, ``nearest_stop_id``).
5. Run a **block group** step into ``block_group_gap_findings`` (same stop logic).
6. Persist county rollup + operational analytics in ``analysis_run.summary``.

Tract ``gap_findings`` remain canonical. TAZ gap logic is commented out pending
official Kansas TAZ data from KDOT / MPOs.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import Session

from app.db import models
from app.services.analysis_log import RunLogger
from app.services.census_ingest import ensure_block_groups_loaded
from app.services.county_scores import aggregate_counties_for_run, counties_enriched_snapshot
from app.schemas.gap_scope import GapGeoScope
from app.services.need_score import (
    DEFAULT_HEALTH_PRIORITY_THRESHOLD,
    composite_need_sql,
)

logger = logging.getLogger(__name__)

_SEVERITY_SCORE_HIGH = 0.65
_SEVERITY_SCORE_MEDIUM = 0.35
_NEAREST_STOP_KM_HIGH = 5.0
_NEAREST_STOP_KM_MEDIUM = 3.0
_MAX_DISTANCE_M = 50_000.0

_DEFAULT_WEIGHT_POPULATION = 0.55
_DEFAULT_WEIGHT_MOBILITY_NEED = 0.35
_DEFAULT_WEIGHT_DISTANCE = 0.10

_HEALTH_LATERAL_JOIN = """
    LEFT JOIN LATERAL (
        SELECT hi.health_burden_score
          FROM health_indicators hi
         WHERE hi.census_geography_id = cg.id
         ORDER BY hi.vintage DESC
         LIMIT 1
    ) hi ON true
"""

_BG_HEALTH_LATERAL_JOIN = """
    LEFT JOIN LATERAL (
        SELECT hi.health_burden_score
          FROM census_geographies tract_geo
          JOIN health_indicators hi ON hi.census_geography_id = tract_geo.id
         WHERE tract_geo.geoid = LEFT(cg.geoid, 11)
           AND tract_geo.geo_type = 'tract'
         ORDER BY hi.vintage DESC
         LIMIT 1
    ) hi ON true
"""

_OUTSIDE_BUFFER_FRAC_EXPR = """
COALESCE(
  (
    SELECT LEAST(1.0, GREATEST(0.0,
      (ST_Area(cg.geom::geography)
       - COALESCE(ST_Area(ST_Intersection(cg.geom, sb.geom)::geography), 0))
      / NULLIF(ST_Area(cg.geom::geography), 0)
    ))
    FROM service_buffers sb
    WHERE sb.analysis_run_id = :run_id
    LIMIT 1
  ),
  1.0
)
"""


def _priority_community_sql(
    *,
    health_priority_enabled: bool = False,
    health_threshold: float = DEFAULT_HEALTH_PRIORITY_THRESHOLD,
    stop_clause: str = "",
) -> str:
    """Gap-area flag: zone is uncovered (severity high/medium/low) or has no stops inside."""
    return f"""(
      NOT s.within_service_buffer
      OR NOT EXISTS (
        SELECT 1 FROM stops st
        WHERE st.geom IS NOT NULL
          AND ST_Within(st.geom, s.geom)
          {stop_clause}
      )
    )"""

def _resolve_weights(params: dict[str, Any]) -> tuple[float, float, float]:
    """Normalize population / mobility-need / distance weights to sum 1.0."""
    w_pop = float(params.get("weight_population", _DEFAULT_WEIGHT_POPULATION))
    w_need = float(params.get("weight_mobility_need", _DEFAULT_WEIGHT_MOBILITY_NEED))
    raw_dist = params.get("weight_distance")
    w_dist = (
        float(raw_dist)
        if raw_dist is not None
        else max(0.0, 1.0 - w_pop - w_need)
    )
    total = w_pop + w_need + w_dist
    if total <= 0:
        return (
            _DEFAULT_WEIGHT_POPULATION,
            _DEFAULT_WEIGHT_MOBILITY_NEED,
            _DEFAULT_WEIGHT_DISTANCE,
        )
    return (w_pop / total, w_need / total, w_dist / total)


def _stop_feed_clause(
    *,
    feed_import_id: uuid.UUID | None,
    feed_ids: list[uuid.UUID] | None,
    alias: str = "st",
) -> tuple[str, dict[str, Any]]:
    if feed_import_id is not None:
        return f"AND {alias}.feed_import_id = :feed_import_id", {
            "feed_import_id": feed_import_id
        }
    if feed_ids:
        return f"AND {alias}.feed_id = ANY(:feed_ids)", {"feed_ids": feed_ids}
    return "", {}


def _compute_run_bbox(
    db: Session,
    *,
    feed_import_id: uuid.UUID | None,
    feed_ids: list[uuid.UUID] | None,
    state_fips: str | None,
) -> dict[str, Any] | None:
    stop_clause, stop_params = _stop_feed_clause(
        feed_import_id=feed_import_id, feed_ids=feed_ids
    )
    row = db.execute(
        text(
            f"""
            SELECT ST_AsGeoJSON(
                     ST_Envelope(ST_Collect(st.geom)::geometry)
                   )::json AS bbox
              FROM stops st
             WHERE st.geom IS NOT NULL
               {stop_clause}
            """
        ),
        stop_params,
    ).scalar_one_or_none()
    if row is not None:
        return row
    if not state_fips:
        return None
    tract_row = db.execute(
        text(
            """
            SELECT ST_AsGeoJSON(
                     ST_Envelope(ST_Collect(cg.geom)::geometry)
                   )::json AS bbox
              FROM census_geographies cg
             WHERE cg.geom IS NOT NULL
               AND cg.geo_type = 'tract'
               AND cg.state_fips = :state_fips
            """
        ),
        {"state_fips": state_fips},
    ).scalar_one_or_none()
    return tract_row


def run_gap_analysis(db: Session, *, analysis_run_id: uuid.UUID) -> None:
    run = db.get(models.AnalysisRun, analysis_run_id)
    if run is None:
        return
    run.status = "running"
    run.started_at = datetime.utcnow()
    db.flush()

    params: dict[str, Any] = run.params or {}
    buffer_m = float(params.get("buffer_meters", 400.0))
    raw_feed_ids = params.get("feed_ids") or []
    feed_ids = [uuid.UUID(f) for f in raw_feed_ids] if raw_feed_ids else None
    raw_import_id = params.get("feed_import_id")
    feed_import_id = uuid.UUID(raw_import_id) if raw_import_id else None
    state_fips = (params.get("state_fips") or "").strip() or None
    demographics_vintage = int(params.get("demographics_vintage") or 2022)
    health_priority_enabled = bool(params.get("health_priority_enabled", False))
    health_priority_threshold = float(
        params.get("health_priority_threshold", DEFAULT_HEALTH_PRIORITY_THRESHOLD)
    )
    stop_clause_str, _ = _stop_feed_clause(
        feed_import_id=feed_import_id, feed_ids=feed_ids, alias="st"
    )
    priority_sql = _priority_community_sql(
        health_priority_enabled=health_priority_enabled,
        health_threshold=health_priority_threshold,
        stop_clause=stop_clause_str,
    )
    composite_expr = composite_need_sql("ci.mobility_need_score", "hi.health_burden_score")
    w_pop, w_need, w_dist = _resolve_weights(params)

    run_log = RunLogger("gap_analysis", run.id, logger)
    bbox = _compute_run_bbox(
        db,
        feed_import_id=feed_import_id,
        feed_ids=feed_ids,
        state_fips=state_fips,
    )
    run_log.info(
        "start",
        "gap analysis queued",
        {
            "analysis_run_id": str(run.id),
            "buffer_meters": buffer_m,
            "buffer_m": buffer_m,
            "feed_ids": [str(f) for f in feed_ids] if feed_ids else None,
            "feed_import_id": str(feed_import_id) if feed_import_id else None,
            "state_fips": state_fips,
            "demographics_vintage": params.get("demographics_vintage"),
            "bbox": bbox,
            "coverage_model": "buffer",
            "weights": {
                "weight_population": w_pop,
                "weight_mobility_need": w_need,
                "weight_distance": w_dist,
            },
        },
    )

    try:
        stop_clause, stop_params = _stop_feed_clause(
            feed_import_id=feed_import_id, feed_ids=feed_ids
        )
        buffer_sql = text(
            f"""
            INSERT INTO service_buffers (id, analysis_run_id, buffer_meters, geom, created_at)
            SELECT
                gen_random_uuid(),
                :run_id,
                :buffer_m,
                ST_Multi(
                    ST_UnaryUnion(
                        ST_Collect(
                            ST_Buffer(st.geom::geography, :buffer_m)::geometry
                        )
                    )
                )::geometry(MultiPolygon, 4326),
                now()
            FROM stops st
            WHERE st.geom IS NOT NULL
              {stop_clause}
            """
        )
        if feed_ids and feed_import_id is None:
            buffer_sql = buffer_sql.bindparams(
                bindparam("feed_ids", type_=ARRAY(UUID(as_uuid=True)))
            )
        sql_params: dict[str, Any] = {
            "run_id": run.id,
            "buffer_m": buffer_m,
            **stop_params,
        }
        db.execute(buffer_sql, sql_params)
        stops_in_scope = int(
            db.scalar(
                text(
                    f"""
                    SELECT COUNT(*)::int
                      FROM stops st
                     WHERE st.geom IS NOT NULL
                       {stop_clause}
                    """
                ),
                {k: v for k, v in sql_params.items() if k != "run_id"},
            )
            or 0
        )
        buffer_row = db.execute(
            text(
                """
                SELECT COUNT(*)::int AS n,
                       BOOL_OR(ST_IsEmpty(geom)) AS any_empty
                  FROM service_buffers
                 WHERE analysis_run_id = :run_id
                """
            ),
            {"run_id": run.id},
        ).one()
        buffer_present = int(buffer_row.n or 0) > 0
        if stops_in_scope > 0 and not buffer_present:
            run_log.warn(
                "service_buffers",
                "stops in scope but no service buffer row was created",
                {"stops_in_scope": stops_in_scope},
            )
        elif buffer_present and buffer_row.any_empty:
            run_log.warn(
                "service_buffers",
                "service buffer geometry is empty",
                {"stops_in_scope": stops_in_scope},
            )
        run_log.info(
            "service_buffers",
            "stop-based service buffer built from GTFS stops",
            {
                "buffer_meters": buffer_m,
                "source": "stops",
                "stops_in_scope": stops_in_scope,
                "buffer_present": buffer_present,
            },
        )

        tract_filter = ""
        tract_params: dict[str, Any] = {
            "run_id": run.id,
            "vintage": demographics_vintage,
        }
        if state_fips:
            tract_filter = "AND cg.state_fips = :state_fips"
            tract_params["state_fips"] = state_fips

        db.execute(
            text(
                f"""
                INSERT INTO gap_findings (
                    id, analysis_run_id, severity, score,
                    population_uncovered, median_income, metrics, geom, created_at
                )
                WITH scoped AS (
                    SELECT
                        cg.geom,
                        cg.geoid,
                        cg.name,
                        cg.state_fips,
                        ci.population_count,
                        ci.median_household_income_usd,
                        ci.mobility_need_score,
                        ci.pct_households_no_vehicle,
                        ci.pct_population_65_plus,
                        ci.pct_below_poverty,
                        ci.underserved_flag,
                        hi.health_burden_score,
                        {composite_expr} AS composite_need_score,
                        EXISTS (
                            SELECT 1
                              FROM service_buffers sb
                             WHERE sb.analysis_run_id = :run_id
                               AND ST_Intersects(cg.geom, sb.geom)
                        ) AS within_service_buffer,
                        {_OUTSIDE_BUFFER_FRAC_EXPR} AS outside_buffer_frac
                      FROM census_geographies cg
                      LEFT JOIN census_indicators ci
                        ON ci.census_geography_id = cg.id
                       AND ci.vintage = :vintage
                      {_HEALTH_LATERAL_JOIN}
                     WHERE cg.geom IS NOT NULL
                       AND cg.geo_type = 'tract'
                       AND cg.vintage = :vintage
                       {tract_filter}
                )
                SELECT
                    gen_random_uuid(),
                    :run_id,
                    CASE
                      WHEN s.within_service_buffer THEN 'covered'
                      ELSE 'medium'
                    END,
                    NULL,
                    COALESCE(
                        ROUND(COALESCE(s.population_count, 0) * s.outside_buffer_frac),
                        0
                    )::int,
                    CASE
                      WHEN s.median_household_income_usd > 0
                      THEN s.median_household_income_usd
                      ELSE NULL
                    END,
                    jsonb_build_object(
                        'geoid', s.geoid,
                        'name', s.name,
                        'state_fips', s.state_fips,
                        'county_fips', LEFT(s.geoid, 5),
                        'population_count', COALESCE(s.population_count, 0),
                        'residual_outside_buffer_frac', s.outside_buffer_frac,
                        'mobility_need_score', s.mobility_need_score,
                        'health_burden_score', s.health_burden_score,
                        'composite_need_score', s.composite_need_score,
                        'pct_no_vehicle', s.pct_households_no_vehicle,
                        'pct_age_65_plus', s.pct_population_65_plus,
                        'pct_below_poverty', s.pct_below_poverty,
                        'underserved_flag', s.underserved_flag,
                        'priority_community', {priority_sql.strip()},
                        'within_service_buffer', s.within_service_buffer
                    ),
                    ST_Multi(s.geom)::geometry(MultiPolygon, 4326),
                    now()
                  FROM scoped s
                """
            ),
            tract_params,
        )
        gap_count = db.execute(
            text(
                """
                SELECT COUNT(*)::int
                  FROM gap_findings
                 WHERE analysis_run_id = :run_id
                   AND severity != 'covered'
                """
            ),
            {"run_id": run.id},
        ).scalar_one()
        covered_count = db.execute(
            text(
                """
                SELECT COUNT(*)::int
                  FROM gap_findings
                 WHERE analysis_run_id = :run_id
                   AND severity = 'covered'
                """
            ),
            {"run_id": run.id},
        ).scalar_one()
        tracts_intersecting_buffer = int(
            db.scalar(
                text(
                    """
                    SELECT COUNT(*)::int
                      FROM gap_findings
                     WHERE analysis_run_id = :run_id
                       AND COALESCE((metrics->>'within_service_buffer')::boolean, false)
                    """
                ),
                {"run_id": run.id},
            )
            or 0
        )
        run_log.info(
            "tract_gaps",
            "tract gap findings persisted",
            {
                "gap_count": gap_count,
                "covered_count": covered_count,
                "tracts_intersecting_buffer": tracts_intersecting_buffer,
                "state_fips": state_fips,
            },
        )

        _score_gap_findings(
            db,
            run.id,
            run_log,
            weights=(w_pop, w_need, w_dist),
            feed_import_id=feed_import_id,
            feed_ids=feed_ids,
        )

        bg_gap_count, bg_skipped = _compute_block_group_gaps(
            db,
            run.id,
            state_fips=state_fips,
            vintage=demographics_vintage,
            run_log=run_log,
            priority_sql=priority_sql,
            composite_expr=composite_expr,
        )
        if not bg_skipped:
            _score_block_group_gap_findings(
                db,
                run.id,
                run_log,
                weights=(w_pop, w_need, w_dist),
                feed_import_id=feed_import_id,
                feed_ids=feed_ids,
            )
            db.execute(
                text(
                    """
                    UPDATE gap_findings gf
                       SET population_uncovered = sub.uncov_pop
                      FROM (
                          SELECT LEFT(bgf.geoid, 11) AS tract_geoid,
                                 COALESCE(
                                   SUM(bgf.population_uncovered)
                                     FILTER (WHERE bgf.severity != 'covered'),
                                   0
                                 )::bigint AS uncov_pop
                            FROM block_group_gap_findings bgf
                           WHERE bgf.analysis_run_id = :run_id
                           GROUP BY LEFT(bgf.geoid, 11)
                      ) sub
                     WHERE gf.analysis_run_id = :run_id
                       AND gf.metrics->>'geoid' = sub.tract_geoid
                    """
                ),
                {"run_id": run.id},
            )
            db.flush()

        # --- TAZ gap step disabled pending official Kansas TAZ data (KDOT / MPOs) ---

        summary = _build_summary(
            db,
            run.id,
            buffer_m=buffer_m,
            feed_ids=feed_ids,
            feed_import_id=feed_import_id,
            state_fips=state_fips,
            gap_count=gap_count,
            covered_count=covered_count,
            block_group_gap_count=bg_gap_count if not bg_skipped else None,
            weights={"weight_population": w_pop, "weight_mobility_need": w_need, "weight_distance": w_dist},
        )
        summary["coverage_model"] = "buffer"
        summary["buffer_diagnostics"] = {
            "stops_in_scope": stops_in_scope,
            "buffer_present": buffer_present,
            "tracts_intersecting_buffer": tracts_intersecting_buffer,
        }
        from app.services.metric_validation import validate_gap_run

        summary["validation"] = validate_gap_run(
            db, analysis_run_id=run.id, summary=summary
        )

        run.summary = summary
        run.status = "succeeded"
        run_log.info(
            "complete",
            "gap analysis succeeded",
            {
                "gap_count": gap_count,
                "covered_count": covered_count,
                "tract_count": summary.get("tract_count"),
                "block_group_gap_count": bg_gap_count if not bg_skipped else None,
                "block_group_skipped": bg_skipped,
                "buffer_meters": buffer_m,
                "by_severity": summary.get("by_severity"),
                "top_tracts": summary.get("top_tracts"),
                "weights": summary.get("weights"),
            },
        )
    except Exception as exc:
        run.status = "failed"
        run.error_log = f"{type(exc).__name__}: {exc}"
        run_log.error("error", f"{type(exc).__name__}: {exc}")
        logger.exception("gap analysis failed")
    finally:
        run.finished_at = datetime.utcnow()


def _score_gap_findings(
    db: Session,
    run_id: uuid.UUID,
    run_log: RunLogger,
    *,
    weights: tuple[float, float, float],
    feed_import_id: uuid.UUID | None,
    feed_ids: list[uuid.UUID] | None,
) -> None:
    """Score tract gap findings using dynamic weights and nearest-stop distance."""
    w_pop, w_need, w_dist = weights
    stop_clause, stop_params = _stop_feed_clause(
        feed_import_id=feed_import_id, feed_ids=feed_ids, alias="st"
    )
    db.execute(
        text(
            f"""
            WITH stats AS (
                SELECT MAX(NULLIF(population_uncovered, 0))::float AS max_pop
                  FROM gap_findings
                 WHERE analysis_run_id = :run_id
                   AND COALESCE((metrics->>'within_service_buffer')::boolean, false) = false
            ),
            nearest AS (
                SELECT gf.id,
                       ns.stop_id AS nearest_stop_id,
                       LEAST(
                         ST_Distance(
                           ST_Centroid(gf.geom)::geography,
                           ns.geom::geography
                         ),
                         :max_dist
                       ) AS nearest_stop_m
                  FROM gap_findings gf
                  CROSS JOIN LATERAL (
                       SELECT st.stop_id, st.geom
                         FROM stops st
                        WHERE st.geom IS NOT NULL
                          {stop_clause}
                        ORDER BY st.geom <-> ST_Centroid(gf.geom)
                        LIMIT 1
                  ) ns
                 WHERE gf.analysis_run_id = :run_id
                   AND COALESCE((gf.metrics->>'within_service_buffer')::boolean, false) = false
            ),
            scored AS (
                SELECT gf.id,
                       LEAST(1.0, GREATEST(0.0,
                         :w_pop  * COALESCE(gf.population_uncovered::float / NULLIF((SELECT max_pop FROM stats), 0), 0)
                       + :w_need * COALESCE(
                           NULLIF((gf.metrics->>'composite_need_score')::float, 'NaN'::float),
                           NULLIF((gf.metrics->>'mobility_need_score')::float, 'NaN'::float),
                           0
                         )
                       + :w_dist * COALESCE(n.nearest_stop_m / :max_dist, 0)
                       )) AS score,
                       n.nearest_stop_id,
                       n.nearest_stop_m
                  FROM gap_findings gf
                  JOIN nearest n ON n.id = gf.id
                 WHERE gf.analysis_run_id = :run_id
                   AND COALESCE((gf.metrics->>'within_service_buffer')::boolean, false) = false
            )
            UPDATE gap_findings gf
               SET score = s.score,
                   severity = CASE
                     WHEN s.score >= :t_high
                       OR (s.nearest_stop_m / 1000.0) > :nearest_km_high THEN 'high'
                     WHEN s.score >= :t_medium
                       OR (s.nearest_stop_m / 1000.0) > :nearest_km_medium THEN 'medium'
                     ELSE 'low'
                   END,
                   metrics = gf.metrics || jsonb_build_object(
                       'nearest_stop_m', s.nearest_stop_m,
                       'nearest_stop_km', s.nearest_stop_m / 1000.0,
                       'nearest_stop_id', s.nearest_stop_id
                   )
              FROM scored s
             WHERE s.id = gf.id
            """
        ),
        {
            "run_id": run_id,
            "w_pop": w_pop,
            "w_need": w_need,
            "w_dist": w_dist,
            "t_high": _SEVERITY_SCORE_HIGH,
            "t_medium": _SEVERITY_SCORE_MEDIUM,
            "nearest_km_high": _NEAREST_STOP_KM_HIGH,
            "nearest_km_medium": _NEAREST_STOP_KM_MEDIUM,
            "max_dist": _MAX_DISTANCE_M,
            **stop_params,
        },
    )
    run_log.info(
        "scored",
        "scored tract gap findings with request weights + nearest stop",
        {
            "weight_population": w_pop,
            "weight_mobility_need": w_need,
            "weight_distance": w_dist,
        },
    )


def _ensure_block_groups(
    db: Session,
    *,
    state_fips: str,
    vintage: int,
) -> int:
    """Ensure block group polygons + ACS indicators exist for state/vintage."""
    return ensure_block_groups_loaded(
        db, state_fips=state_fips, vintage=vintage, overwrite_incomplete=True
    )


def _compute_block_group_gaps(
    db: Session,
    run_id: uuid.UUID,
    *,
    state_fips: str | None,
    vintage: int,
    run_log: RunLogger,
    priority_sql: str,
    composite_expr: str,
) -> tuple[int, bool]:
    if not state_fips:
        run_log.warn(
            "block_group_gaps",
            "block group gap step skipped — state_fips required",
        )
        return 0, True

    bg_available = _ensure_block_groups(db, state_fips=state_fips, vintage=vintage)
    if not bg_available:
        run_log.warn(
            "block_group_gaps",
            "block group gap step skipped — no block group polygons available",
            {"state_fips": state_fips},
        )
        return 0, True

    db.execute(
        text(
            f"""
            INSERT INTO block_group_gap_findings (
                id, analysis_run_id, geoid, severity, score,
                population_uncovered, median_income, metrics, geom, created_at
            )
            WITH scoped AS (
                SELECT
                    cg.geom,
                    cg.geoid,
                    cg.name,
                    cg.state_fips,
                    ci.population_count,
                    ci.median_household_income_usd,
                    ci.mobility_need_score,
                    ci.pct_households_no_vehicle,
                    ci.pct_population_65_plus,
                    ci.pct_below_poverty,
                    ci.underserved_flag,
                    hi.health_burden_score,
                    {composite_expr} AS composite_need_score,
                    EXISTS (
                        SELECT 1
                          FROM service_buffers sb
                         WHERE sb.analysis_run_id = :run_id
                           AND ST_Intersects(cg.geom, sb.geom)
                    ) AS within_service_buffer,
                    {_OUTSIDE_BUFFER_FRAC_EXPR} AS outside_buffer_frac
                  FROM census_geographies cg
                  LEFT JOIN census_indicators ci
                    ON ci.census_geography_id = cg.id
                   AND ci.vintage = :vintage
                  {_BG_HEALTH_LATERAL_JOIN}
                 WHERE cg.geom IS NOT NULL
                   AND cg.geo_type = 'block group'
                   AND cg.state_fips = :state_fips
                   AND cg.vintage = :vintage
            )
            SELECT
                gen_random_uuid(),
                :run_id,
                s.geoid,
                CASE
                  WHEN s.within_service_buffer THEN 'covered'
                  ELSE 'medium'
                END,
                NULL,
                COALESCE(
                    ROUND(COALESCE(s.population_count, 0) * s.outside_buffer_frac),
                    0
                )::int,
                CASE
                  WHEN s.median_household_income_usd > 0
                  THEN s.median_household_income_usd
                  ELSE NULL
                END,
                jsonb_build_object(
                    'geoid', s.geoid,
                    'name', s.name,
                    'state_fips', s.state_fips,
                    'county_fips', LEFT(s.geoid, 5),
                    'geo_type', 'block group',
                    'population_count', COALESCE(s.population_count, 0),
                    'residual_outside_buffer_frac', s.outside_buffer_frac,
                    'mobility_need_score', s.mobility_need_score,
                    'health_burden_score', s.health_burden_score,
                    'composite_need_score', s.composite_need_score,
                    'pct_no_vehicle', s.pct_households_no_vehicle,
                    'pct_age_65_plus', s.pct_population_65_plus,
                    'pct_below_poverty', s.pct_below_poverty,
                    'underserved_flag', s.underserved_flag,
                    'priority_community', {priority_sql.strip()},
                    'within_service_buffer', s.within_service_buffer
                ),
                ST_Multi(s.geom)::geometry(MultiPolygon, 4326),
                now()
              FROM scoped s
            """
        ),
        {"run_id": run_id, "state_fips": state_fips, "vintage": vintage},
    )
    bg_gap_count = db.execute(
        text(
            """
            SELECT COUNT(*)::int
              FROM block_group_gap_findings
             WHERE analysis_run_id = :run_id
               AND severity != 'covered'
            """
        ),
        {"run_id": run_id},
    ).scalar_one()

    run_log.info(
        "block_group_gaps",
        "block group gap findings persisted",
        {"block_group_gap_count": int(bg_gap_count or 0), "state_fips": state_fips},
    )
    return int(bg_gap_count or 0), False


def _score_block_group_gap_findings(
    db: Session,
    run_id: uuid.UUID,
    run_log: RunLogger,
    *,
    weights: tuple[float, float, float],
    feed_import_id: uuid.UUID | None,
    feed_ids: list[uuid.UUID] | None,
) -> None:
    w_pop, w_need, w_dist = weights
    stop_clause, stop_params = _stop_feed_clause(
        feed_import_id=feed_import_id, feed_ids=feed_ids, alias="st"
    )
    db.execute(
        text(
            f"""
            WITH stats AS (
                SELECT MAX(NULLIF(population_uncovered, 0))::float AS max_pop
                  FROM block_group_gap_findings
                 WHERE analysis_run_id = :run_id
                   AND COALESCE((metrics->>'within_service_buffer')::boolean, false) = false
            ),
            nearest AS (
                SELECT bg.id,
                       ns.stop_id AS nearest_stop_id,
                       LEAST(
                         ST_Distance(
                           ST_Centroid(bg.geom)::geography,
                           ns.geom::geography
                         ),
                         :max_dist
                       ) AS nearest_stop_m
                  FROM block_group_gap_findings bg
                  CROSS JOIN LATERAL (
                       SELECT st.stop_id, st.geom
                         FROM stops st
                        WHERE st.geom IS NOT NULL
                          {stop_clause}
                        ORDER BY st.geom <-> ST_Centroid(bg.geom)
                        LIMIT 1
                  ) ns
                 WHERE bg.analysis_run_id = :run_id
                   AND COALESCE((bg.metrics->>'within_service_buffer')::boolean, false) = false
            ),
            scored AS (
                SELECT bg.id,
                       LEAST(1.0, GREATEST(0.0,
                         :w_pop  * COALESCE(bg.population_uncovered::float / NULLIF((SELECT max_pop FROM stats), 0), 0)
                       + :w_need * COALESCE(
                           NULLIF((bg.metrics->>'composite_need_score')::float, 'NaN'::float),
                           NULLIF((bg.metrics->>'mobility_need_score')::float, 'NaN'::float),
                           0
                         )
                       + :w_dist * COALESCE(n.nearest_stop_m / :max_dist, 0)
                       )) AS score,
                       n.nearest_stop_id,
                       n.nearest_stop_m
                  FROM block_group_gap_findings bg
                  JOIN nearest n ON n.id = bg.id
                 WHERE bg.analysis_run_id = :run_id
                   AND COALESCE((bg.metrics->>'within_service_buffer')::boolean, false) = false
            )
            UPDATE block_group_gap_findings bg
               SET score = s.score,
                   severity = CASE
                     WHEN s.score >= :t_high
                       OR (s.nearest_stop_m / 1000.0) > :nearest_km_high THEN 'high'
                     WHEN s.score >= :t_medium
                       OR (s.nearest_stop_m / 1000.0) > :nearest_km_medium THEN 'medium'
                     ELSE 'low'
                   END,
                   metrics = bg.metrics || jsonb_build_object(
                       'nearest_stop_m', s.nearest_stop_m,
                       'nearest_stop_km', s.nearest_stop_m / 1000.0,
                       'nearest_stop_id', s.nearest_stop_id
                   )
              FROM scored s
             WHERE s.id = bg.id
            """
        ),
        {
            "run_id": run_id,
            "w_pop": w_pop,
            "w_need": w_need,
            "w_dist": w_dist,
            "t_high": _SEVERITY_SCORE_HIGH,
            "t_medium": _SEVERITY_SCORE_MEDIUM,
            "nearest_km_high": _NEAREST_STOP_KM_HIGH,
            "nearest_km_medium": _NEAREST_STOP_KM_MEDIUM,
            "max_dist": _MAX_DISTANCE_M,
            **stop_params,
        },
    )
    run_log.info(
        "block_group_scored",
        "scored block group gap findings",
        {
            "weight_population": w_pop,
            "weight_mobility_need": w_need,
            "weight_distance": w_dist,
        },
    )


def load_block_group_gap_summary(
    db: Session,
    run_id: uuid.UUID,
) -> dict[str, Any] | None:
    """Aggregate block-group gap findings for KPI cards and summaries."""

    totals = db.execute(
        text(
            """
            SELECT
                COUNT(*)::int AS total_count,
                COUNT(*) FILTER (WHERE severity = 'covered')::int AS covered_count,
                COUNT(*) FILTER (WHERE severity != 'covered')::int AS gap_count,
                COALESCE(
                    SUM(population_uncovered) FILTER (WHERE severity != 'covered'),
                    0
                )::bigint AS population_uncovered,
                AVG(score) FILTER (WHERE severity != 'covered') AS average_score
              FROM block_group_gap_findings
             WHERE analysis_run_id = :run_id
            """
        ),
        {"run_id": run_id},
    ).one()
    total_count = int(totals.total_count or 0)
    if total_count <= 0:
        return None

    by_severity = {
        str(k): int(v)
        for k, v in db.execute(
            text(
                """
                SELECT severity, COUNT(*) AS n
                  FROM block_group_gap_findings
                 WHERE analysis_run_id = :run_id
                 GROUP BY severity
                """
            ),
            {"run_id": run_id},
        ).all()
    }
    covered_count = int(totals.covered_count or by_severity.get("covered", 0))
    gap_count = int(totals.gap_count or 0)
    return {
        "gap_count": gap_count,
        "covered_count": covered_count,
        "total_count": total_count,
        "population_uncovered": int(totals.population_uncovered or 0),
        "average_score": (
            float(totals.average_score) if totals.average_score is not None else None
        ),
        "by_severity": by_severity,
    }


def load_scoped_block_group_gap_summary(
    db: Session,
    run_id: uuid.UUID,
    scope: "GapGeoScope",
) -> dict[str, Any] | None:
    extra_clauses, extra_params = scope.block_group_sql_clauses()
    where = " AND ".join(["analysis_run_id = :run_id", *extra_clauses])
    params: dict[str, Any] = {"run_id": run_id, **extra_params}

    totals = db.execute(
        text(
            f"""
            SELECT
                COUNT(*)::int AS total_count,
                COUNT(*) FILTER (WHERE severity = 'covered')::int AS covered_count,
                COUNT(*) FILTER (WHERE severity != 'covered')::int AS gap_count,
                COALESCE(
                    SUM(population_uncovered) FILTER (WHERE severity != 'covered'),
                    0
                )::bigint AS population_uncovered,
                AVG(score) FILTER (WHERE severity != 'covered') AS average_score
              FROM block_group_gap_findings
             WHERE {where}
            """
        ),
        params,
    ).one()
    total_count = int(totals.total_count or 0)
    if total_count <= 0:
        return None

    by_severity = {
        str(k): int(v)
        for k, v in db.execute(
            text(
                f"""
                SELECT severity, COUNT(*) AS n
                  FROM block_group_gap_findings
                 WHERE {where}
                 GROUP BY severity
                """
            ),
            params,
        ).all()
    }
    return {
        "gap_count": int(totals.gap_count or 0),
        "covered_count": int(totals.covered_count or by_severity.get("covered", 0)),
        "total_count": total_count,
        "population_uncovered": int(totals.population_uncovered or 0),
        "average_score": (
            float(totals.average_score) if totals.average_score is not None else None
        ),
        "by_severity": by_severity,
    }


def load_scoped_gap_summary(
    db: Session,
    run_id: uuid.UUID,
    scope: "GapGeoScope",
) -> dict[str, Any]:
    extra_clauses, extra_params = scope.tract_sql_clauses()
    where = " AND ".join(["analysis_run_id = :run_id", *extra_clauses])
    params: dict[str, Any] = {"run_id": run_id, **extra_params}

    totals = db.execute(
        text(
            f"""
            SELECT
                COUNT(*)::int AS tract_count,
                COUNT(*) FILTER (WHERE severity = 'covered')::int AS covered_count,
                COUNT(*) FILTER (WHERE severity != 'covered')::int AS gap_count,
                COUNT(DISTINCT metrics->>'county_fips')
                    FILTER (WHERE metrics ? 'county_fips')::int AS county_count,
                COALESCE(
                    SUM(population_uncovered) FILTER (WHERE severity != 'covered'),
                    0
                )::bigint AS population_uncovered,
                COALESCE(
                    SUM((metrics->>'population_count')::bigint),
                    0
                )::bigint AS population_total,
                AVG(score) FILTER (WHERE severity != 'covered') AS average_score
              FROM gap_findings
             WHERE {where}
            """
        ),
        params,
    ).one()

    by_severity = {
        str(k): int(v)
        for k, v in db.execute(
            text(
                f"""
                SELECT severity, COUNT(*) AS n
                  FROM gap_findings
                 WHERE {where}
                 GROUP BY severity
                """
            ),
            params,
        ).all()
    }

    top_tracts = [
        {
            "geoid": row.geoid,
            "population_uncovered": int(row.population_uncovered or 0),
            "score": float(row.score) if row.score is not None else None,
            "severity": row.severity,
            "nearest_stop_km": (
                float(row.nearest_stop_km) if row.nearest_stop_km is not None else None
            ),
        }
        for row in db.execute(
            text(
                f"""
                SELECT metrics->>'geoid' AS geoid,
                       population_uncovered,
                       score,
                       severity,
                       (metrics->>'nearest_stop_km')::float AS nearest_stop_km
                  FROM gap_findings
                 WHERE {where}
                   AND severity != 'covered'
                 ORDER BY score DESC NULLS LAST, population_uncovered DESC NULLS LAST
                 LIMIT 10
                """
            ),
            params,
        ).all()
        if row.geoid
    ]

    block_groups = load_scoped_block_group_gap_summary(db, run_id, scope)

    return {
        "tract_count": int(totals.tract_count or 0),
        "covered_count": int(totals.covered_count or 0),
        "gap_count": int(totals.gap_count or 0),
        "county_count": int(totals.county_count or 0),
        "population_uncovered": int(totals.population_uncovered or 0),
        "population_total": int(totals.population_total or 0),
        "average_score": (
            float(totals.average_score) if totals.average_score is not None else None
        ),
        "by_severity": by_severity,
        "top_tracts": top_tracts,
        "block_groups": block_groups,
        "block_group_count": int(block_groups["total_count"]) if block_groups else 0,
    }


def _build_summary(
    db: Session,
    run_id: uuid.UUID,
    *,
    buffer_m: float,
    feed_ids: list[uuid.UUID] | None,
    feed_import_id: uuid.UUID | None,
    state_fips: str | None,
    gap_count: int,
    covered_count: int | None = None,
    block_group_gap_count: int | None = None,
    weights: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Aggregate gap_findings into KPI-card payload for the gap dashboard."""
    tract_row = db.execute(
        text(
            """
            SELECT COUNT(*)::int AS tract_count,
                   COUNT(*) FILTER (WHERE severity = 'covered')::int AS covered_n
              FROM gap_findings
             WHERE analysis_run_id = :run_id
            """
        ),
        {"run_id": run_id},
    ).one()
    tract_count = int(tract_row.tract_count or 0)
    covered_n = (
        int(covered_count)
        if covered_count is not None
        else int(tract_row.covered_n or 0)
    )
    county_count = int(
        db.scalar(
            text(
                """
                SELECT COUNT(DISTINCT metrics->>'county_fips')::int
                  FROM gap_findings
                 WHERE analysis_run_id = :run_id
                   AND metrics ? 'county_fips'
                """
            ),
            {"run_id": run_id},
        )
        or 0
    )
    by_severity = dict(
        db.execute(
            text(
                """
                SELECT severity, COUNT(*) AS n
                  FROM gap_findings
                 WHERE analysis_run_id = :run_id
                 GROUP BY severity
                """
            ),
            {"run_id": run_id},
        ).all()
    )

    totals = db.execute(
        text(
            """
            SELECT
                COUNT(*) FILTER (WHERE severity != 'covered') AS gap_total,
                COALESCE(SUM(population_uncovered), 0) AS population_uncovered,
                AVG(score) FILTER (WHERE severity != 'covered') AS avg_score
              FROM gap_findings
             WHERE analysis_run_id = :run_id
            """
        ),
        {"run_id": run_id},
    ).one()

    population_total = int(
        db.scalar(
            text(
                """
                SELECT COALESCE(SUM((metrics->>'population_count')::bigint), 0)::bigint
                  FROM gap_findings
                 WHERE analysis_run_id = :run_id
                """
            ),
            {"run_id": run_id},
        )
        or 0
    )

    counties = db.execute(
        text(
            """
            SELECT metrics->>'county_fips' AS county_fips,
                   COUNT(*) FILTER (WHERE severity != 'covered') AS gap_count,
                   COALESCE(SUM(population_uncovered), 0)::bigint AS population_uncovered,
                   AVG(score) FILTER (WHERE severity != 'covered') AS avg_score
              FROM gap_findings
             WHERE analysis_run_id = :run_id
               AND metrics ? 'county_fips'
             GROUP BY metrics->>'county_fips'
             ORDER BY population_uncovered DESC NULLS LAST
            """
        ),
        {"run_id": run_id},
    ).all()

    top_tracts = db.execute(
        text(
            """
            SELECT metrics->>'geoid' AS geoid,
                   population_uncovered,
                   score,
                   severity,
                   (metrics->>'nearest_stop_km')::float AS nearest_stop_km
              FROM gap_findings
             WHERE analysis_run_id = :run_id
               AND severity != 'covered'
             ORDER BY score DESC NULLS LAST, population_uncovered DESC NULLS LAST
             LIMIT 10
            """
        ),
        {"run_id": run_id},
    ).all()

    bg_summary: dict[str, Any] | None = None
    if block_group_gap_count is not None:
        bg_summary = load_block_group_gap_summary(db, run_id)

    counties_enriched: list[dict[str, Any]] = []
    if state_fips:
        try:
            rollups = aggregate_counties_for_run(
                db,
                analysis_run_id=run_id,
                state_fips=state_fips,
            )
            counties_enriched = counties_enriched_snapshot(rollups)
            enriched_by_fips = {c["county_fips"]: c for c in counties_enriched}
        except Exception:  # noqa: BLE001
            logger.exception("county enrichment failed for run %s", run_id)
            enriched_by_fips = {}
    else:
        enriched_by_fips = {}

    county_rows = [
        {
            "county_fips": row.county_fips,
            "gap_count": int(row.gap_count or 0),
            "population_uncovered": int(row.population_uncovered or 0),
            "avg_score": float(row.avg_score) if row.avg_score is not None else None,
            **{
                k: enriched_by_fips.get(row.county_fips, {}).get(k)
                for k in (
                    "county_name",
                    "population",
                    "average_health_burden",
                    "average_composite_need",
                    "average_jobs_reachable_share",
                    "jobs_density_per_capita",
                )
            },
        }
        for row in counties
        if row.county_fips
    ]

    return {
        "buffer_meters": buffer_m,
        "state_fips": state_fips,
        "feeds": [str(f) for f in feed_ids] if feed_ids else None,
        "feed_import_id": str(feed_import_id) if feed_import_id else None,
        "tract_count": tract_count,
        "county_count": county_count,
        "covered_count": covered_n,
        "gap_count": int(gap_count or 0),
        "population_uncovered": int(totals.population_uncovered or 0),
        "population_total": population_total,
        "average_score": float(totals.avg_score) if totals.avg_score is not None else None,
        "by_severity": {k: int(v) for k, v in by_severity.items()},
        "counties": county_rows,
        "counties_enriched": counties_enriched,
        "block_groups": bg_summary,
        "weights": weights,
        "top_tracts": [
            {
                "geoid": row.geoid,
                "population_uncovered": int(row.population_uncovered or 0),
                "score": float(row.score) if row.score is not None else None,
                "severity": row.severity,
                "nearest_stop_km": float(row.nearest_stop_km) if row.nearest_stop_km is not None else None,
            }
            for row in top_tracts
            if row.geoid
        ],
    }

