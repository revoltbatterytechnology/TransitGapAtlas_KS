"""Derive census indicator percentages and scores from persisted source counts.

Derive jobs never fetch external data — they read ``census_indicators`` source
columns (+ geography area for density) and write derived columns only.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

UNDERSERVED_THRESHOLD = 0.25


@dataclass
class CensusSourceCounts:
    population_count: int | None
    median_household_income_usd: int | None
    below_poverty_count: int | None
    poverty_universe_count: int | None
    households_no_vehicle_count: int | None
    households_total_count: int | None
    population_under_18_count: int | None
    population_65_plus_count: int | None
    population_with_disability_count: int | None
    disability_universe_count: int | None
    veteran_count: int | None
    veteran_universe_count: int | None


@dataclass
class CensusDerived:
    pct_population_under_18: float | None
    pct_population_65_plus: float | None
    pct_population_18_64: float | None
    pct_households_no_vehicle: float | None
    pct_below_poverty: float | None
    pct_population_with_disability: float | None
    pct_veteran: float | None
    population_density_per_km2: float | None
    mobility_need_score: float | None
    underserved_flag: bool


def _ratio(numerator: int | None, denominator: int | None) -> float | None:
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return float(numerator) / float(denominator)


def derive_census_from_source(
    source: CensusSourceCounts,
    *,
    area_km2: float | None = None,
) -> CensusDerived:
    pop = source.population_count
    if pop is not None and pop <= 0:
        pop = None

    pct_under_18 = _ratio(source.population_under_18_count, pop)
    pct_65_plus = _ratio(source.population_65_plus_count, pop)
    pct_18_64 = (
        max(0.0, 1.0 - (pct_under_18 or 0) - (pct_65_plus or 0)) if pop else None
    )
    pct_no_vehicle = _ratio(
        source.households_no_vehicle_count, source.households_total_count
    )
    pct_poverty = _ratio(source.below_poverty_count, source.poverty_universe_count)
    pct_disability = _ratio(
        source.population_with_disability_count, source.disability_universe_count
    )
    pct_veteran = _ratio(source.veteran_count, source.veteran_universe_count)

    density = None
    if pop and area_km2 and area_km2 > 0:
        density = pop / area_km2

    components = [x for x in (pct_no_vehicle, pct_65_plus, pct_under_18, pct_poverty) if x is not None]
    mobility = sum(components) / len(components) if components else None
    underserved = bool(mobility is not None and mobility >= UNDERSERVED_THRESHOLD)

    return CensusDerived(
        pct_population_under_18=pct_under_18,
        pct_population_65_plus=pct_65_plus,
        pct_population_18_64=pct_18_64,
        pct_households_no_vehicle=pct_no_vehicle,
        pct_below_poverty=pct_poverty,
        pct_population_with_disability=pct_disability,
        pct_veteran=pct_veteran,
        population_density_per_km2=density,
        mobility_need_score=mobility,
        underserved_flag=underserved,
    )


def derive_census_indicators_for_state(
    db: Session,
    *,
    state_fips: str,
    vintage: int | None = None,
    geography_ids: list[uuid.UUID] | None = None,
) -> int:
    """Recompute derived columns for all indicators in scope. Returns rows updated."""
    params: dict[str, Any] = {"state_fips": state_fips.zfill(2)}
    vintage_clause = ""
    if vintage is not None:
        vintage_clause = "AND ci.vintage = :vintage"
        params["vintage"] = vintage
    geo_clause = ""
    if geography_ids:
        geo_clause = "AND ci.census_geography_id = ANY(:geo_ids)"
        params["geo_ids"] = geography_ids

    rows = db.execute(
        text(
            f"""
            SELECT ci.id,
                   ci.population_count,
                   ci.median_household_income_usd,
                   ci.below_poverty_count,
                   ci.poverty_universe_count,
                   ci.households_no_vehicle_count,
                   ci.households_total_count,
                   ci.population_under_18_count,
                   ci.population_65_plus_count,
                   ci.population_with_disability_count,
                   ci.disability_universe_count,
                   ci.veteran_count,
                   ci.veteran_universe_count,
                   ST_Area(cg.geom::geography) / 1000000.0 AS area_km2
              FROM census_indicators ci
              JOIN census_geographies cg ON cg.id = ci.census_geography_id
             WHERE ci.state_fips = :state_fips
               {vintage_clause}
               {geo_clause}
            """
        ),
        params,
    ).mappings().all()

    now = datetime.now(UTC)
    updated = 0
    for row in rows:
        source = CensusSourceCounts(
            population_count=row["population_count"],
            median_household_income_usd=row["median_household_income_usd"],
            below_poverty_count=row["below_poverty_count"],
            poverty_universe_count=row["poverty_universe_count"],
            households_no_vehicle_count=row["households_no_vehicle_count"],
            households_total_count=row["households_total_count"],
            population_under_18_count=row["population_under_18_count"],
            population_65_plus_count=row["population_65_plus_count"],
            population_with_disability_count=row["population_with_disability_count"],
            disability_universe_count=row["disability_universe_count"],
            veteran_count=row["veteran_count"],
            veteran_universe_count=row["veteran_universe_count"],
        )
        derived = derive_census_from_source(source, area_km2=row["area_km2"])
        db.execute(
            text(
                """
                UPDATE census_indicators
                   SET pct_population_under_18 = :pct_population_under_18,
                       pct_population_65_plus = :pct_population_65_plus,
                       pct_population_18_64 = :pct_population_18_64,
                       pct_households_no_vehicle = :pct_households_no_vehicle,
                       pct_below_poverty = :pct_below_poverty,
                       pct_population_with_disability = :pct_population_with_disability,
                       pct_veteran = :pct_veteran,
                       population_density_per_km2 = :population_density_per_km2,
                       mobility_need_score = :mobility_need_score,
                       underserved_flag = :underserved_flag,
                       derived_at = :derived_at
                 WHERE id = :id
                """
            ),
            {"id": row["id"], "derived_at": now, **derived.__dict__},
        )
        updated += 1
    db.commit()
    logger.info(
        "census derive complete state_fips=%s vintage=%s updated=%s",
        state_fips,
        vintage,
        updated,
    )
    return updated
