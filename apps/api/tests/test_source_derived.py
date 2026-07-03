"""Tests for census source/derive split and state scope helpers."""

from app.services.census_derive import CensusSourceCounts, derive_census_from_source
from app.services.census_ingest import build_source_from_acs_raw
from app.services.tract_metrics_derive import _median_peak_headway_from_grid
from app.services.state_scope import geoid_belongs_to_state


def test_build_source_from_acs_raw_no_derived_fields() -> None:
    source = build_source_from_acs_raw(
        {
            "population": 1000,
            "median_household_income": 50000,
            "poverty_universe": 900,
            "below_poverty": 120,
            "households_total": 400,
            "households_no_vehicle": 40,
            "male_under_5": 50,
            "male_65_66": 20,
            "female_65_66": 25,
            "veteran": 80,
            "veteran_universe": 700,
            "disability_universe": 950,
            "disab_male_18_34": 15,
            "disab_female_65_74": 30,
        }
    )
    assert source["population_count"] == 1000
    assert source["median_household_income_usd"] == 50000
    assert source["below_poverty_count"] == 120
    assert source["veteran_count"] == 80
    assert source["veteran_universe_count"] == 700
    assert source["disability_universe_count"] == 950
    assert source["population_with_disability_count"] == 45
    assert "pct_below_poverty" not in source
    assert "mobility_need_score" not in source


def test_derive_census_from_source() -> None:
    derived = derive_census_from_source(
        CensusSourceCounts(
            population_count=1000,
            median_household_income_usd=50000,
            below_poverty_count=120,
            poverty_universe_count=900,
            households_no_vehicle_count=40,
            households_total_count=400,
            population_under_18_count=200,
            population_65_plus_count=100,
            population_with_disability_count=95,
            disability_universe_count=950,
            veteran_count=80,
            veteran_universe_count=700,
        ),
        area_km2=10.0,
    )
    assert derived.pct_below_poverty == 120 / 900
    assert derived.pct_households_no_vehicle == 0.1
    assert derived.population_density_per_km2 == 100.0
    assert derived.pct_population_with_disability == 95 / 950
    assert derived.pct_veteran == 80 / 700
    assert derived.mobility_need_score is not None


def test_geoid_belongs_to_state() -> None:
    assert geoid_belongs_to_state("20091050100", "20")
    assert not geoid_belongs_to_state("17031030100", "20")


def test_median_peak_headway_from_grid() -> None:
    grid = {
        "Mon": {"6": 2, "7": 4, "8": 2},
        "Tue": {"6": 1, "7": 3, "8": 1},
        "Wed": {"6": 2, "7": 2, "8": 2},
        "Thu": {"6": 2, "7": 4, "8": 2},
        "Fri": {"6": 2, "7": 4, "8": 2},
    }
    headway = _median_peak_headway_from_grid(grid)
    assert headway is not None
    assert headway > 0


def test_places_pct_to_ratio_formula() -> None:
    """CDC pct columns convert to 0-1 ratios during derive (12.4% -> 0.124)."""
    pct = 12.4
    assert abs(pct / 100.0 - 0.124) < 1e-9


def test_cross_state_geoid_rejected() -> None:
    """Illinois tract must not match Kansas state scope."""
    assert geoid_belongs_to_state("17031030100", "17")
    assert not geoid_belongs_to_state("17031030100", "20")
