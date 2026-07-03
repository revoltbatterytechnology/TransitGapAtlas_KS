"""Post-run metric sanity checks for gap analysis and insight KPI runs."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

MAX_PLAUSIBLE_TRAVEL_MINUTES = 300.0


def validate_gap_run(
    db: Session,
    *,
    analysis_run_id: uuid.UUID,
    summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return structured validation report for a gap analysis run."""
    issues: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []

    pop_violations = db.scalar(
        text(
            """
            SELECT COUNT(*)::int
              FROM gap_findings gf
             WHERE gf.analysis_run_id = :run_id
               AND gf.population_uncovered > COALESCE((gf.metrics->>'population_count')::bigint, 0)
            """
        ),
        {"run_id": analysis_run_id},
    )
    if pop_violations and int(pop_violations) > 0:
        issues.append(
            {
                "code": "population_uncovered_exceeds_tract",
                "message": f"{pop_violations} tracts have uncovered population above tract total",
            }
        )

    negative_income = db.scalar(
        text(
            """
            SELECT COUNT(*)::int
              FROM gap_findings
             WHERE analysis_run_id = :run_id
               AND median_income IS NOT NULL
               AND median_income <= 0
            """
        ),
        {"run_id": analysis_run_id},
    )
    if negative_income and int(negative_income) > 0:
        issues.append(
            {
                "code": "negative_income",
                "message": f"{negative_income} gap rows have non-positive median_income",
            }
        )

    county_violations = db.scalar(
        text(
            """
            WITH county_gap AS (
                SELECT metrics->>'county_fips' AS county_fips,
                       SUM(population_uncovered) FILTER (WHERE severity != 'covered') AS uncovered
                  FROM gap_findings
                 WHERE analysis_run_id = :run_id
                   AND metrics ? 'county_fips'
                 GROUP BY metrics->>'county_fips'
            ),
            county_pop AS (
                SELECT LEFT(cg.geoid, 5) AS county_fips,
                       MAX(ci.population_count)::bigint AS population
                  FROM census_geographies cg
                  JOIN census_indicators ci ON ci.census_geography_id = cg.id
                 WHERE cg.geo_type = 'county'
                 GROUP BY LEFT(cg.geoid, 5)
            )
            SELECT COUNT(*)::int
              FROM county_gap g
              JOIN county_pop p ON p.county_fips = g.county_fips
             WHERE g.uncovered > p.population
            """
        ),
        {"run_id": analysis_run_id},
    )
    if county_violations and int(county_violations) > 0:
        issues.append(
            {
                "code": "county_uncovered_exceeds_total",
                "message": f"{county_violations} counties have uncovered population above county ACS total",
            }
        )

    poverty_out_of_range = db.scalar(
        text(
            """
            SELECT COUNT(DISTINCT cg.id)::int
              FROM gap_findings gf
              JOIN census_geographies cg
                ON cg.geoid = gf.metrics->>'geoid'
               AND cg.geo_type = 'tract'
              JOIN census_indicators ci
                ON ci.census_geography_id = cg.id
             WHERE gf.analysis_run_id = :run_id
               AND gf.metrics ? 'geoid'
               AND ci.pct_below_poverty IS NOT NULL
               AND (ci.pct_below_poverty < 0 OR ci.pct_below_poverty > 1)
            """
        ),
        {"run_id": analysis_run_id},
    )
    if poverty_out_of_range and int(poverty_out_of_range) > 0:
        issues.append(
            {
                "code": "poverty_rate_out_of_range",
                "message": (
                    f"{poverty_out_of_range} tracts have pct_below_poverty outside the "
                    "valid 0–1 fraction range"
                ),
            }
        )

    invalid_tract_geoid = db.scalar(
        text(
            """
            SELECT COUNT(*)::int
              FROM gap_findings
             WHERE analysis_run_id = :run_id
               AND metrics ? 'geoid'
               AND metrics->>'geoid' !~ '^[0-9]{11}$'
            """
        ),
        {"run_id": analysis_run_id},
    )
    if invalid_tract_geoid and int(invalid_tract_geoid) > 0:
        issues.append(
            {
                "code": "invalid_tract_geoid",
                "message": (
                    f"{invalid_tract_geoid} gap rows have a tract geoid that is not 11 digits"
                ),
            }
        )

    diag = (summary or {}).get("buffer_diagnostics") or {}
    stops_in_scope = int(diag.get("stops_in_scope") or 0)
    buffer_present = bool(diag.get("buffer_present"))
    if stops_in_scope > 0 and not buffer_present:
        warnings.append(
            {
                "code": "missing_service_buffer",
                "message": "GTFS stops exist in scope but no service buffer geometry was stored",
            }
        )

    pop_total = int((summary or {}).get("population_total") or 0)
    pop_uncovered = int((summary or {}).get("population_uncovered") or 0)
    if pop_total > 0 and pop_uncovered > pop_total:
        issues.append(
            {
                "code": "state_uncovered_exceeds_total",
                "message": "Run summary uncovered population exceeds analyzed population total",
            }
        )

    return {
        "ok": not issues,
        "issues": issues,
        "warnings": warnings,
    }


def validate_insight_scores(
    *,
    scores: dict[str, Any],
    county_rollups: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Validate KPI score snapshot after insight foundation run."""
    issues: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []

    def _check_bound(name: str, value: Any, lo: float, hi: float) -> None:
        if value is None:
            return
        try:
            n = float(value)
        except (TypeError, ValueError):
            return
        if n < lo or n > hi:
            issues.append(
                {
                    "code": f"{name}_out_of_bounds",
                    "message": f"{name}={n} outside [{lo}, {hi}]",
                }
            )

    _check_bound("equity_score", scores.get("equity_score"), 0.0, 100.0)
    _check_bound("frequency_score", scores.get("frequency_score"), 0.0, 100.0)
    _check_bound("travel_time_score", scores.get("travel_time_score"), 0.0, 100.0)
    _check_bound("need_score", scores.get("need_score"), 0.0, 100.0)

    tt = (scores.get("details") or {}).get("travel_time") or {}
    median_min = tt.get("median_minutes")
    if median_min is not None and float(median_min) > MAX_PLAUSIBLE_TRAVEL_MINUTES:
        issues.append(
            {
                "code": "travel_time_median_excessive",
                "message": f"Median travel time {median_min} min exceeds {MAX_PLAUSIBLE_TRAVEL_MINUTES} min cap",
            }
        )

    if county_rollups:
        underserved = [
            float(c["underserved_share"])
            for c in county_rollups
            if c.get("underserved_share") is not None
        ]
        if underserved and len({round(v, 4) for v in underserved}) == 1:
            warnings.append(
                {
                    "code": "underserved_share_constant",
                    "message": "Underserved share is identical across all counties",
                }
            )

    return {
        "ok": not issues,
        "issues": issues,
        "warnings": warnings,
    }
