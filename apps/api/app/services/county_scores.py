"""County-level rollups derived from ACS, CDC PLACES, gap findings, and accessibility."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import models
from app.services.analytics_rollups import county_accessibility_rollup
from app.services.need_score import composite_need_sql


@dataclass
class CountyRollup:
    state_fips: str
    county_fips: str
    county_name: str | None
    population: int
    median_household_income: int | None
    pct_age_65_plus: float | None
    pct_below_poverty: float | None
    pct_population_with_disability: float | None
    pct_veteran: float | None
    average_mobility_need: float | None
    average_health_burden: float | None
    average_composite_need: float | None
    underserved_share: float | None
    gap_count: int
    population_uncovered: int
    average_gap_score: float | None
    average_jobs_reachable_share: float | None = None
    jobs_reachable_total: int | None = None
    population_weighted_connectivity: float | None = None
    jobs_density_per_capita: float | None = None
    accessibility_run_id: str | None = None
    avg_transit_travel_time_min: float | None = None
    avg_walking_travel_time_min: float | None = None


def latest_accessibility_run_id(
    db: Session,
    *,
    state_fips: str,
) -> uuid.UUID | None:
    """Most recent succeeded accessibility run for a state."""
    row = db.execute(
        text(
            """
            SELECT id
              FROM accessibility_runs
             WHERE state_fips = :state_fips
               AND status = 'succeeded'
             ORDER BY finished_at DESC NULLS LAST, created_at DESC
             LIMIT 1
            """
        ),
        {"state_fips": state_fips.zfill(2)},
    ).scalar_one_or_none()
    return row if row is None else uuid.UUID(str(row))


def aggregate_counties_for_run(
    db: Session,
    *,
    analysis_run_id: uuid.UUID,
    state_fips: str | None = None,
    vintage: int | None = None,
    accessibility_run_id: uuid.UUID | None = None,
) -> list[CountyRollup]:
    """Return per-county aggregates joining ACS, PLACES, gap, LEHD, and accessibility."""
    if vintage is None:
        gap_run = db.get(models.AnalysisRun, analysis_run_id)
        if gap_run and gap_run.params and gap_run.params.get("demographics_vintage") is not None:
            vintage = int(gap_run.params["demographics_vintage"])
        else:
            vintage = get_settings().census_acs_vintage

    resolved_state = state_fips
    if resolved_state is None:
        gap_run = db.get(models.AnalysisRun, analysis_run_id)
        if gap_run and gap_run.state_fips:
            resolved_state = gap_run.state_fips

    if accessibility_run_id is None and resolved_state:
        accessibility_run_id = latest_accessibility_run_id(
            db, state_fips=resolved_state
        )

    params: dict[str, Any] = {"run_id": analysis_run_id, "vintage": vintage}
    where_state = ""
    if state_fips:
        where_state = "AND cg.state_fips = :state_fips"
        params["state_fips"] = state_fips

    composite_expr = composite_need_sql("ci.mobility_need_score", "hi.health_burden_score")

    sql = text(
        f"""
        WITH county_demo AS (
            SELECT cg.state_fips,
                   cg.geoid AS county_fips,
                   cg.name AS county_name,
                   ci.population_count AS population,
                   ci.median_household_income_usd AS median_household_income,
                   ci.pct_population_65_plus AS pct_age_65_plus,
                   ci.pct_below_poverty,
                   ci.pct_population_with_disability,
                   ci.pct_veteran,
                   ci.mobility_need_score,
                   ci.underserved_flag
              FROM census_geographies cg
              LEFT JOIN census_indicators ci
                ON ci.census_geography_id = cg.id
               AND ci.vintage = :vintage
             WHERE cg.geo_type = 'county'
               AND cg.vintage = :vintage
               {where_state}
        ),
        tract_health AS (
            SELECT LEFT(cg.geoid, 5) AS county_fips,
                   SUM(COALESCE(ci.population_count, 0))::bigint AS pop,
                   SUM(COALESCE(ci.population_count, 0) * hi.health_burden_score)
                       FILTER (WHERE hi.health_burden_score IS NOT NULL)
                     / NULLIF(SUM(COALESCE(ci.population_count, 0))
                       FILTER (WHERE hi.health_burden_score IS NOT NULL), 0) AS avg_health,
                   SUM(COALESCE(ci.population_count, 0) * ({composite_expr}))
                     / NULLIF(SUM(COALESCE(ci.population_count, 0)), 0) AS avg_composite,
                   SUM(
                       CASE WHEN ci.underserved_flag THEN COALESCE(ci.population_count, 0) ELSE 0 END
                   )::float
                     / NULLIF(SUM(COALESCE(ci.population_count, 0)), 0) AS underserved_share
              FROM census_geographies cg
              LEFT JOIN census_indicators ci
                ON ci.census_geography_id = cg.id
               AND ci.vintage = :vintage
              LEFT JOIN LATERAL (
                SELECT health_burden_score
                  FROM health_indicators
                 WHERE census_geography_id = cg.id
                 ORDER BY vintage DESC
                 LIMIT 1
              ) hi ON true
             WHERE cg.geo_type = 'tract'
               AND cg.vintage = :vintage
               {where_state}
             GROUP BY LEFT(cg.geoid, 5)
        ),
        gap_county AS (
            SELECT metrics->>'county_fips' AS county_fips,
                   COUNT(*) FILTER (WHERE severity != 'covered') AS gap_count,
                   COALESCE(SUM(population_uncovered), 0)::bigint AS population_uncovered,
                   AVG(score) FILTER (WHERE severity != 'covered') AS average_gap_score
              FROM gap_findings
             WHERE analysis_run_id = :run_id
               AND metrics ? 'county_fips'
             GROUP BY metrics->>'county_fips'
        ),
        lehd_county AS (
            SELECT LEFT(geoid, 5) AS county_fips,
                   SUM(jobs_total)::bigint AS jobs_total
              FROM employment_workplaces
             WHERE geo_type = 'block group'
               {"AND state_fips = :state_fips" if state_fips else ""}
             GROUP BY LEFT(geoid, 5)
        )
        SELECT d.state_fips,
               d.county_fips,
               d.county_name,
               COALESCE(d.population, 0)::bigint AS population,
               d.median_household_income,
               d.pct_age_65_plus,
               d.pct_below_poverty,
               d.pct_population_with_disability,
               d.pct_veteran,
               d.mobility_need_score AS county_mobility_need_score,
               th.avg_health AS average_health_burden,
               th.avg_composite AS average_composite_need,
               th.underserved_share,
               COALESCE(g.gap_count, 0)::int AS gap_count,
               COALESCE(g.population_uncovered, 0)::bigint AS population_uncovered,
               g.average_gap_score,
               CASE
                 WHEN COALESCE(d.population, 0) > 0 AND lc.jobs_total IS NOT NULL
                 THEN lc.jobs_total::float / d.population
               END AS jobs_density_per_capita
          FROM county_demo d
          LEFT JOIN tract_health th ON th.county_fips = d.county_fips
          LEFT JOIN gap_county g ON g.county_fips = d.county_fips
          LEFT JOIN lehd_county lc ON lc.county_fips = d.county_fips
         ORDER BY g.population_uncovered DESC NULLS LAST, d.population DESC
        """
    )
    rows = db.execute(sql, params).all()

    access_by_county: dict[str, Any] = {}
    if accessibility_run_id is not None:
        for item in county_accessibility_rollup(
            db, accessibility_run_id=accessibility_run_id
        ):
            access_by_county[item.county_fips] = item

    rollups: list[CountyRollup] = []
    for r in rows:
        access = access_by_county.get(r.county_fips)
        rollups.append(
            CountyRollup(
                state_fips=r.state_fips,
                county_fips=r.county_fips,
                county_name=r.county_name,
                population=int(r.population or 0),
                median_household_income=(
                    int(r.median_household_income)
                    if r.median_household_income is not None
                    else None
                ),
                pct_age_65_plus=(
                    float(r.pct_age_65_plus) if r.pct_age_65_plus is not None else None
                ),
                pct_below_poverty=(
                    float(r.pct_below_poverty) if r.pct_below_poverty is not None else None
                ),
                pct_population_with_disability=(
                    float(r.pct_population_with_disability)
                    if r.pct_population_with_disability is not None
                    else None
                ),
                pct_veteran=(
                    float(r.pct_veteran) if r.pct_veteran is not None else None
                ),
                average_mobility_need=(
                    float(r.county_mobility_need_score)
                    if r.county_mobility_need_score is not None
                    else None
                ),
                average_health_burden=(
                    float(r.average_health_burden)
                    if r.average_health_burden is not None
                    else None
                ),
                average_composite_need=(
                    float(r.average_composite_need)
                    if r.average_composite_need is not None
                    else None
                ),
                underserved_share=(
                    float(r.underserved_share) if r.underserved_share is not None else None
                ),
                gap_count=int(r.gap_count or 0),
                population_uncovered=int(r.population_uncovered or 0),
                average_gap_score=(
                    float(r.average_gap_score) if r.average_gap_score is not None else None
                ),
                average_jobs_reachable_share=(
                    float(access.average_jobs_reachable_share)
                    if access and access.average_jobs_reachable_share is not None
                    else None
                ),
                jobs_reachable_total=(
                    int(access.jobs_reachable_total)
                    if access and access.jobs_reachable_total is not None
                    else None
                ),
                population_weighted_connectivity=(
                    float(access.population_weighted_connectivity)
                    if access and access.population_weighted_connectivity is not None
                    else None
                ),
                jobs_density_per_capita=(
                    float(r.jobs_density_per_capita)
                    if r.jobs_density_per_capita is not None
                    else None
                ),
                accessibility_run_id=(
                    str(accessibility_run_id) if accessibility_run_id else None
                ),
                avg_transit_travel_time_min=(
                    float(access.avg_transit_travel_time_min)
                    if access and access.avg_transit_travel_time_min is not None
                    else None
                ),
                avg_walking_travel_time_min=(
                    float(access.avg_walking_travel_time_min)
                    if access and access.avg_walking_travel_time_min is not None
                    else None
                ),
            )
        )
    return rollups


def counties_enriched_snapshot(counties: list[CountyRollup]) -> list[dict[str, Any]]:
    """JSON-serializable county rollup for analysis_run.summary."""
    return [
        {
            "county_fips": c.county_fips,
            "county_name": c.county_name,
            "population": c.population,
            "median_household_income": c.median_household_income,
            "pct_below_poverty": c.pct_below_poverty,
            "pct_age_65_plus": c.pct_age_65_plus,
            "pct_population_with_disability": c.pct_population_with_disability,
            "pct_veteran": c.pct_veteran,
            "underserved_share": c.underserved_share,
            "county_mobility_need_score": c.average_mobility_need,
            "gap_count": c.gap_count,
            "population_uncovered": c.population_uncovered,
            "average_gap_score": c.average_gap_score,
            "average_mobility_need": c.average_mobility_need,
            "average_health_burden": c.average_health_burden,
            "average_composite_need": c.average_composite_need,
            "average_jobs_reachable_share": c.average_jobs_reachable_share,
            "jobs_reachable_total": c.jobs_reachable_total,
            "population_weighted_connectivity": c.population_weighted_connectivity,
            "jobs_density_per_capita": c.jobs_density_per_capita,
            "accessibility_run_id": c.accessibility_run_id,
            "avg_transit_travel_time_min": c.avg_transit_travel_time_min,
            "avg_walking_travel_time_min": c.avg_walking_travel_time_min,
        }
        for c in counties
    ]
