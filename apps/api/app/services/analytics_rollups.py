"""Cross-cutting county + block-group rollups for gap, accessibility, performance.

Extends :mod:`county_scores` (which is canonical for gap-only county aggregates)
with helpers that join the new ``accessibility_findings`` table and the
``input_snapshot.performance`` block on ``llm_insight_runs``.

Used by:

* ``GET /rankings`` — order counties, tracts, or agencies by performance / gap / accessibility.
* ``/rankings/tracts`` — top/bottom tracts within a county.
* ``/rankings/agencies`` — agency-level frequency or coverage rankings.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


@dataclass
class CountyAccessibilityRollup:
    county_fips: str
    state_fips: str | None
    origin_count: int
    population: int
    average_connectivity: float | None
    population_weighted_connectivity: float | None
    population_weighted_transit_connectivity: float | None
    average_jobs_reachable_share: float | None
    jobs_reachable_total: int
    median_travel_time_min: float | None
    avg_transit_travel_time_min: float | None = None
    avg_walking_travel_time_min: float | None = None
    all_tracts_no_transit: bool = False


@dataclass
class CountyPerformanceRollup:
    county_fips: str
    state_fips: str | None
    population: int
    gap_count: int
    population_uncovered: int
    average_gap_score: float | None
    average_connectivity: float | None
    average_jobs_reachable_share: float | None
    performance_score: float | None
    components: dict[str, float | None] = field(default_factory=dict)


def county_accessibility_rollup(
    db: Session, *, accessibility_run_id: uuid.UUID
) -> list[CountyAccessibilityRollup]:
    try:
        with db.begin_nested():
            rows = db.execute(
                text(
                    """
                    SELECT county_fips,
                           MAX(state_fips) AS state_fips,
                           COUNT(*)::int AS origin_count,
                           COALESCE(SUM(population), 0)::bigint AS population,
                           AVG(connectivity_score) AS average_connectivity,
                           CASE
                             WHEN SUM(population) > 0
                             THEN SUM(
                               population
                               * COALESCE(connectivity_score, 0.0)
                             ) / SUM(population)
                           END AS pop_weighted_connectivity,
                           CASE
                             WHEN SUM(population) > 0
                             THEN SUM(
                               population
                               * COALESCE(
                                   (metrics->>'transit_connectivity_score')::float,
                                   0.0
                                 )
                             ) / SUM(population)
                           END AS pop_weighted_transit_connectivity,
                           AVG(jobs_reachable_share) AS avg_jobs_share,
                           COALESCE(SUM(jobs_reachable), 0)::bigint AS jobs_reachable_total,
                           AVG(median_travel_time_min) AS median_travel_time_min,
                           AVG(transit_travel_time_min) FILTER (WHERE transit_travel_time_min > 0)
                             AS avg_transit_travel_time_min,
                           COUNT(*) FILTER (WHERE transit_travel_time_min > 0)::int
                             AS transit_tract_count,
                           AVG(walking_travel_time_min) AS avg_walking_travel_time_min
                      FROM accessibility_findings
                     WHERE accessibility_run_id = :run_id
                       AND county_fips IS NOT NULL
                     GROUP BY county_fips
                     ORDER BY average_connectivity DESC NULLS LAST
                    """
                ),
                {"run_id": accessibility_run_id},
            ).all()
    except Exception:
        rows = db.execute(
            text(
                """
                SELECT county_fips,
                       MAX(state_fips) AS state_fips,
                       COUNT(*)::int AS origin_count,
                       COALESCE(SUM(population), 0)::bigint AS population,
                       AVG(connectivity_score) AS average_connectivity,
                       CASE
                         WHEN SUM(population) > 0
                         THEN SUM(
                           population * COALESCE(connectivity_score, 0.0)
                         ) / SUM(population)
                       END AS pop_weighted_connectivity,
                       CASE
                         WHEN SUM(population) > 0
                         THEN SUM(
                           population
                           * COALESCE(
                               (metrics->>'transit_connectivity_score')::float,
                               0.0
                             )
                         ) / SUM(population)
                       END AS pop_weighted_transit_connectivity,
                       AVG(jobs_reachable_share) AS avg_jobs_share,
                       COALESCE(SUM(jobs_reachable), 0)::bigint AS jobs_reachable_total,
                       AVG(median_travel_time_min) AS median_travel_time_min,
                       NULL::float AS avg_transit_travel_time_min,
                       NULL::int AS transit_tract_count,
                       NULL::float AS avg_walking_travel_time_min
                  FROM accessibility_findings
                 WHERE accessibility_run_id = :run_id
                   AND county_fips IS NOT NULL
                 GROUP BY county_fips
                 ORDER BY average_connectivity DESC NULLS LAST
                """
            ),
            {"run_id": accessibility_run_id},
        ).all()
    out: list[CountyAccessibilityRollup] = []
    for r in rows:
        out.append(
            CountyAccessibilityRollup(
                county_fips=str(r.county_fips),
                state_fips=r.state_fips,
                origin_count=int(r.origin_count or 0),
                population=int(r.population or 0),
                average_connectivity=(
                    float(r.average_connectivity) if r.average_connectivity is not None else None
                ),
                population_weighted_connectivity=(
                    float(r.pop_weighted_connectivity)
                    if r.pop_weighted_connectivity is not None
                    else None
                ),
                population_weighted_transit_connectivity=(
                    float(r.pop_weighted_transit_connectivity)
                    if r.pop_weighted_transit_connectivity is not None
                    else None
                ),
                average_jobs_reachable_share=(
                    float(r.avg_jobs_share) if r.avg_jobs_share is not None else None
                ),
                jobs_reachable_total=int(r.jobs_reachable_total or 0),
                median_travel_time_min=(
                    float(r.median_travel_time_min)
                    if r.median_travel_time_min is not None
                    else None
                ),
                avg_transit_travel_time_min=(
                    float(r.avg_transit_travel_time_min)
                    if r.avg_transit_travel_time_min is not None
                    else None
                ),
                avg_walking_travel_time_min=(
                    float(r.avg_walking_travel_time_min)
                    if r.avg_walking_travel_time_min is not None
                    else None
                ),
                all_tracts_no_transit=(
                    r.transit_tract_count is not None
                    and int(r.transit_tract_count or 0) == 0
                ),
            )
        )
    return out


def county_tract_metric_rollup(
    db: Session, *, analysis_run_id: uuid.UUID, state_fips: str | None = None
) -> dict[str, dict[str, Any]]:
    """Population-weighted per-county frequency / connectivity / coverage scores.

    Aggregates the per-tract ``tract_metrics`` columns (frequency_score,
    connectivity_score, coverage_score, nearest_stop_distance_m) up to the
    county level using ``population_in_tract_count`` as the weight, so the AI
    insight pipeline can rank counties on frequency / accessibility even though
    the headline :class:`~app.schemas.analyses.ScoreSet` only carries statewide
    scores. Returns a mapping ``{county_fips: {..scores..}}``.

    Note: the per-county ``frequency_score`` produced here is no longer used for
    county rankings (frequency reverted to a single statewide score); the
    connectivity / coverage rollups remain in use.
    """
    params: dict[str, Any] = {"run_id": analysis_run_id}
    state_clause = ""
    if state_fips:
        state_clause = "AND tm.state_fips = :state_fips"
        params["state_fips"] = state_fips.zfill(2)

    rows = db.execute(
        text(
            f"""
            SELECT LEFT(tm.geoid, 5) AS county_fips,
                   COALESCE(SUM(tm.population_in_tract_count), 0)::bigint AS population,
                   CASE WHEN SUM(tm.population_in_tract_count) > 0
                        THEN SUM(tm.population_in_tract_count * tm.frequency_score)
                             / NULLIF(SUM(tm.population_in_tract_count)
                                      FILTER (WHERE tm.frequency_score IS NOT NULL
                                                AND tm.frequency_score > 0), 0)
                   END AS frequency_score,
                   CASE WHEN SUM(tm.population_in_tract_count) > 0
                        THEN SUM(tm.population_in_tract_count * tm.connectivity_score)
                             / NULLIF(SUM(tm.population_in_tract_count)
                                      FILTER (WHERE tm.connectivity_score IS NOT NULL), 0)
                   END AS connectivity_score,
                   CASE WHEN SUM(tm.population_in_tract_count) > 0
                        THEN SUM(tm.population_in_tract_count * tm.coverage_score)
                             / NULLIF(SUM(tm.population_in_tract_count)
                                      FILTER (WHERE tm.coverage_score IS NOT NULL), 0)
                   END AS coverage_score,
                   CASE WHEN SUM(tm.population_in_tract_count) > 0
                        THEN SUM(tm.population_in_tract_count * tm.nearest_stop_distance_m)
                             / NULLIF(SUM(tm.population_in_tract_count)
                                      FILTER (WHERE tm.nearest_stop_distance_m IS NOT NULL), 0)
                   END AS nearest_stop_distance_m
              FROM tract_metrics tm
             WHERE tm.analysis_run_id = :run_id
               AND tm.geoid IS NOT NULL
               {state_clause}
             GROUP BY LEFT(tm.geoid, 5)
            """
        ),
        params,
    ).all()

    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        if not r.county_fips:
            continue
        out[str(r.county_fips)] = {
            "population": int(r.population or 0),
            "frequency_score": _round(r.frequency_score),
            "connectivity_score": _round(r.connectivity_score),
            "coverage_score": _round(r.coverage_score),
            "nearest_stop_distance_m": _round(r.nearest_stop_distance_m),
        }
    return out


def county_gap_rollup(
    db: Session, *, analysis_run_id: uuid.UUID
) -> list[dict[str, Any]]:
    rows = db.execute(
        text(
            """
            SELECT metrics->>'county_fips' AS county_fips,
                   MAX(metrics->>'state_fips') AS state_fips,
                   COUNT(*)::int AS gap_count,
                   COALESCE(SUM(population_uncovered), 0)::bigint AS population_uncovered,
                   AVG(score) AS average_score
              FROM gap_findings
             WHERE analysis_run_id = :run_id
               AND severity != 'covered'
               AND metrics ? 'county_fips'
             GROUP BY metrics->>'county_fips'
            """
        ),
        {"run_id": analysis_run_id},
    ).all()
    out: list[dict[str, Any]] = []
    for r in rows:
        if not r.county_fips:
            continue
        out.append(
            {
                "county_fips": str(r.county_fips),
                "state_fips": r.state_fips,
                "gap_count": int(r.gap_count or 0),
                "population_uncovered": int(r.population_uncovered or 0),
                "average_gap_score": float(r.average_score) if r.average_score is not None else None,
            }
        )
    return out


def county_performance_rollup(
    db: Session,
    *,
    accessibility_run_id: uuid.UUID | None,
    analysis_run_id: uuid.UUID | None,
    llm_run_id: uuid.UUID | None = None,
) -> list[CountyPerformanceRollup]:
    """Join accessibility + gap rollups and apply the performance score formula.

    When ``llm_run_id`` is provided we use the per-component weights stored on
    that insight run's snapshot (``input_snapshot.performance.weights``);
    otherwise default :class:`performance_score.PerformanceWeights` are used.
    """
    from app.services.performance_score import (
        DEFAULT_WEIGHTS,
        PerformanceWeights,
    )

    weights = DEFAULT_WEIGHTS
    if llm_run_id is not None:
        snapshot = db.execute(
            text("SELECT input_snapshot FROM llm_insight_runs WHERE id = :id"),
            {"id": llm_run_id},
        ).scalar_one_or_none()
        if snapshot:
            weights_payload = (
                ((snapshot or {}).get("performance") or {}).get("weights") or {}
            )
            if isinstance(weights_payload, dict) and weights_payload:
                weights = PerformanceWeights(
                    connectivity=float(weights_payload.get("connectivity", DEFAULT_WEIGHTS.connectivity)),
                    jobs_access=float(weights_payload.get("jobs_access", DEFAULT_WEIGHTS.jobs_access)),
                    frequency=float(weights_payload.get("frequency", DEFAULT_WEIGHTS.frequency)),
                    coverage=float(weights_payload.get("coverage", DEFAULT_WEIGHTS.coverage)),
                    equity=float(weights_payload.get("equity", DEFAULT_WEIGHTS.equity)),
                    gap_inverse=float(weights_payload.get("gap_inverse", DEFAULT_WEIGHTS.gap_inverse)),
                )

    access_rows: dict[str, CountyAccessibilityRollup] = {}
    if accessibility_run_id is not None:
        for row in county_accessibility_rollup(db, accessibility_run_id=accessibility_run_id):
            access_rows[row.county_fips] = row

    gap_rows: dict[str, dict[str, Any]] = {}
    if analysis_run_id is not None:
        for row in county_gap_rollup(db, analysis_run_id=analysis_run_id):
            gap_rows[row["county_fips"]] = row

    population_rows = db.execute(
        text(
            """
            SELECT LEFT(cg.geoid, 5) AS county_fips,
                   MAX(cg.state_fips) AS state_fips,
                   COALESCE(SUM(ci.population_count), 0)::bigint AS population
              FROM census_geographies cg
              LEFT JOIN census_indicators ci ON ci.census_geography_id = cg.id
             WHERE cg.geo_type = 'tract'
             GROUP BY LEFT(cg.geoid, 5)
            """
        )
    ).all()
    population_index = {
        str(r.county_fips): {
            "state_fips": r.state_fips,
            "population": int(r.population or 0),
        }
        for r in population_rows
        if r.county_fips
    }

    counties = sorted({*access_rows.keys(), *gap_rows.keys(), *population_index.keys()})
    out: list[CountyPerformanceRollup] = []
    for county_fips in counties:
        access = access_rows.get(county_fips)
        gap = gap_rows.get(county_fips)
        pop_info = population_index.get(county_fips) or {}
        state_fips = (
            (access.state_fips if access else None)
            or (gap.get("state_fips") if gap else None)
            or pop_info.get("state_fips")
        )

        connectivity = (
            access.population_weighted_connectivity or access.average_connectivity
            if access
            else None
        )
        jobs_share = access.average_jobs_reachable_share if access else None
        jobs_access = (
            round(jobs_share * 100.0, 2)
            if jobs_share is not None
            else None
        )
        gap_avg = gap.get("average_gap_score") if gap else None
        gap_inverse = (
            round((1.0 - max(0.0, min(1.0, float(gap_avg)))) * 100.0, 2)
            if gap_avg is not None
            else None
        )

        components: dict[str, float | None] = {
            "connectivity": _round(connectivity),
            "jobs_access": jobs_access,
            "coverage": _round(connectivity),
            "gap_inverse": gap_inverse,
        }
        weighted_score = _weighted(components, weights.as_dict())

        out.append(
            CountyPerformanceRollup(
                county_fips=county_fips,
                state_fips=state_fips,
                population=int(pop_info.get("population", 0)),
                gap_count=int((gap or {}).get("gap_count") or 0),
                population_uncovered=int((gap or {}).get("population_uncovered") or 0),
                average_gap_score=float(gap_avg) if gap_avg is not None else None,
                average_connectivity=_round(connectivity),
                average_jobs_reachable_share=jobs_share,
                performance_score=weighted_score,
                components=components,
            )
        )

    out.sort(key=lambda r: (r.performance_score or 0), reverse=True)
    return out


def block_group_accessibility_rollup(
    db: Session, *, accessibility_run_id: uuid.UUID, limit: int = 10_000
) -> list[dict[str, Any]]:
    rows = db.execute(
        text(
            """
            SELECT geoid, state_fips, county_fips, population,
                   connectivity_score, jobs_reachable, jobs_reachable_share,
                   median_travel_time_min
              FROM accessibility_findings
             WHERE accessibility_run_id = :run_id
               AND geo_type = 'block group'
             ORDER BY connectivity_score DESC NULLS LAST
             LIMIT :limit
            """
        ),
        {"run_id": accessibility_run_id, "limit": limit},
    ).all()
    return [
        {
            "geoid": str(r.geoid),
            "state_fips": r.state_fips,
            "county_fips": r.county_fips,
            "population": r.population,
            "connectivity_score": r.connectivity_score,
            "jobs_reachable": r.jobs_reachable,
            "jobs_reachable_share": r.jobs_reachable_share,
            "median_travel_time_min": r.median_travel_time_min,
        }
        for r in rows
    ]


def agency_frequency_rollup(db: Session) -> list[dict[str, Any]]:
    """Per-feed average headway / service span aggregate (used by /rankings/agencies)."""
    from app.services.frequency_metrics import per_feed_frequency

    return per_feed_frequency(db)


def _round(value: float | None, digits: int = 2) -> float | None:
    if value is None:
        return None
    return round(float(value), digits)


def _weighted(
    components: dict[str, float | None], weights: dict[str, float]
) -> float | None:
    numerator = 0.0
    denominator = 0.0
    for key, weight in weights.items():
        value = components.get(key)
        if value is None or weight <= 0:
            continue
        numerator += weight * float(value)
        denominator += weight
    if denominator <= 0:
        return None
    return round(numerator / denominator, 2)
