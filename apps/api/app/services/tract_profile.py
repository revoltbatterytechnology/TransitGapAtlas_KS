"""Build composite tract profile from census, health, gap, and tract_metrics."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services.state_scope import geoid_belongs_to_state


def build_tract_profile(
    db: Session,
    *,
    geoid: str,
    state_fips: str,
    analysis_run_id: uuid.UUID | None = None,
    accessibility_run_id: uuid.UUID | None = None,
    demographics_vintage: int | None = None,
) -> dict[str, Any] | None:
    state_fips = state_fips.zfill(2)
    geoid = geoid.strip()
    if not geoid_belongs_to_state(geoid, state_fips):
        return None

    geo = db.execute(
        text(
            """
            SELECT cg.geoid, cg.name, cg.state_fips, ci.vintage,
                   ci.population_count, ci.median_household_income_usd,
                   ci.below_poverty_count, ci.poverty_universe_count,
                   ci.households_no_vehicle_count, ci.households_total_count,
                   ci.population_under_18_count, ci.population_65_plus_count,
                   ci.pct_population_under_18, ci.pct_population_18_64,
                   ci.pct_population_65_plus, ci.pct_households_no_vehicle,
                   ci.pct_below_poverty, ci.mobility_need_score,
                   ci.underserved_flag, ci.population_density_per_km2,
                   ci.derived_at
              FROM census_geographies cg
              LEFT JOIN census_indicators ci ON ci.census_geography_id = cg.id
             WHERE cg.geoid = :geoid AND cg.state_fips = :state_fips AND cg.geo_type = 'tract'
               AND (CAST(:vintage AS integer) IS NULL OR ci.vintage = :vintage)
             ORDER BY ci.vintage DESC NULLS LAST
             LIMIT 1
            """
        ),
        {"geoid": geoid, "state_fips": state_fips, "vintage": demographics_vintage},
    ).mappings().first()
    if geo is None:
        return None

    health = db.execute(
        text(
            """
            SELECT adult_diabetes_prevalence_pct, adult_obesity_prevalence_pct,
                   adult_high_blood_pressure_prevalence_pct,
                   adult_no_health_insurance_prevalence_pct,
                   adult_disability_prevalence_pct,
                   adult_frequent_mental_distress_prevalence_pct,
                   adult_diabetes_prevalence_ratio, adult_obesity_prevalence_ratio,
                   adult_high_blood_pressure_prevalence_ratio,
                   adult_no_health_insurance_prevalence_ratio,
                   adult_disability_prevalence_ratio,
                   adult_frequent_mental_distress_prevalence_ratio,
                   health_burden_score, derived_at
              FROM health_indicators hi
              JOIN census_geographies cg ON cg.id = hi.census_geography_id
             WHERE cg.geoid = :geoid AND hi.state_fips = :state_fips
             ORDER BY hi.vintage DESC
             LIMIT 1
            """
        ),
        {"geoid": geoid, "state_fips": state_fips},
    ).mappings().first()

    gap = None
    if analysis_run_id:
        gap = db.execute(
            text(
                """
                SELECT severity, score, population_uncovered, median_income, metrics
                  FROM gap_findings
                 WHERE analysis_run_id = :run_id
                   AND metrics->>'geoid' = :geoid
                 LIMIT 1
                """
            ),
            {"run_id": analysis_run_id, "geoid": geoid},
        ).mappings().first()

    metrics = None
    if analysis_run_id:
        metrics = db.execute(
            text(
                """
                SELECT * FROM tract_metrics
                 WHERE geoid = :geoid AND state_fips = :state_fips
                   AND analysis_run_id = :run_id
                 LIMIT 1
                """
            ),
            {"geoid": geoid, "state_fips": state_fips, "run_id": analysis_run_id},
        ).mappings().first()

    energy_routes: list[dict[str, Any]] = []
    if analysis_run_id:
        rows = db.execute(
            text(
                """
                SELECT DISTINCT r.route_id, r.short_name, r.long_name,
                       rer.energy_kwh, rer.energy_per_km_kwh, rer.distance_km
                  FROM routes r
                  JOIN stops s ON s.feed_id = r.feed_id
                  JOIN census_geographies cg ON cg.geoid = :geoid AND cg.geo_type = 'tract'
                  LEFT JOIN route_energy_results rer ON rer.route_id = r.route_id
                 WHERE s.geom IS NOT NULL AND ST_Intersects(s.geom, cg.geom)
                 LIMIT 25
                """
            ),
            {"geoid": geoid},
        ).mappings().all()
        energy_routes = [dict(r) for r in rows]

    return {
        "geoid": geoid,
        "name": geo.get("name"),
        "state_fips": state_fips,
        "gap": dict(gap) if gap else None,
        "demographics": {
            "source": {
                "population_count": geo.get("population_count"),
                "median_household_income_usd": geo.get("median_household_income_usd"),
                "below_poverty_count": geo.get("below_poverty_count"),
                "poverty_universe_count": geo.get("poverty_universe_count"),
                "households_no_vehicle_count": geo.get("households_no_vehicle_count"),
                "households_total_count": geo.get("households_total_count"),
                "population_under_18_count": geo.get("population_under_18_count"),
                "population_65_plus_count": geo.get("population_65_plus_count"),
            },
            "derived": {
                "pct_population_under_18": geo.get("pct_population_under_18"),
                "pct_population_18_64": geo.get("pct_population_18_64"),
                "pct_population_65_plus": geo.get("pct_population_65_plus"),
                "pct_households_no_vehicle": geo.get("pct_households_no_vehicle"),
                "pct_below_poverty": geo.get("pct_below_poverty"),
                "mobility_need_score": geo.get("mobility_need_score"),
                "underserved_flag": geo.get("underserved_flag"),
                "population_density_per_km2": geo.get("population_density_per_km2"),
                "derived_at": geo.get("derived_at").isoformat() if geo.get("derived_at") else None,
            },
        },
        "health": {
            "source": {
                k: health.get(k)
                for k in (
                    "adult_diabetes_prevalence_pct",
                    "adult_obesity_prevalence_pct",
                    "adult_high_blood_pressure_prevalence_pct",
                    "adult_no_health_insurance_prevalence_pct",
                    "adult_disability_prevalence_pct",
                    "adult_frequent_mental_distress_prevalence_pct",
                )
            }
            if health
            else {},
            "derived": {
                k: health.get(k)
                for k in (
                    "adult_diabetes_prevalence_ratio",
                    "adult_obesity_prevalence_ratio",
                    "adult_high_blood_pressure_prevalence_ratio",
                    "adult_no_health_insurance_prevalence_ratio",
                    "adult_disability_prevalence_ratio",
                    "adult_frequent_mental_distress_prevalence_ratio",
                    "health_burden_score",
                )
            }
            if health
            else {},
        },
        "operational": {
            "source": {
                k: metrics.get(k)
                for k in (
                    "stops_in_tract_count",
                    "routes_serving_tract_count",
                    "active_routes_count",
                    "weekday_trip_departures_count",
                    "population_in_tract_count",
                    "population_within_500m_count",
                    "nearest_stop_distance_m",
                    "nearest_stop_distance_km",
                    "jobs_reachable_count",
                    "jobs_total_in_scope_count",
                    "frequency_by_dow_hour",
                    "source_computed_at",
                )
            }
            if metrics
            else {},
            "derived": {
                **{
                    k: metrics.get(k)
                    for k in (
                        "coverage_500m_pct",
                        "avg_headway_min",
                        "frequency_score",
                        "coverage_score",
                        "connectivity_score",
                        "population_need_index",
                        "first_last_mile_km",
                        "derived_at",
                        "derive_version",
                    )
                },
                **(
                    {
                        "jobs_reachable_share": (
                            float(metrics["jobs_reachable_count"])
                            / float(metrics["jobs_total_in_scope_count"])
                            if metrics.get("jobs_reachable_count") is not None
                            and metrics.get("jobs_total_in_scope_count")
                            and int(metrics["jobs_total_in_scope_count"]) > 0
                            else None
                        )
                    }
                    if metrics
                    else {}
                ),
            }
            if metrics
            else {},
        },
        "energy": {"routes": energy_routes},
        "ai_analysis": {"insights": []},
    }
