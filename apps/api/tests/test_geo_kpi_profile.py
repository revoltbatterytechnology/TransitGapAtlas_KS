"""Unit tests for the canonical operational KPI profile (no DB required).

Covers:
* tract-level 2-factor connectivity blend,
* county/state connectivity from separate aggregate components,
* jobs-reachable-share recalculated from aggregates (not a mean of shares),
* zero-filled tract profiles,
* connectivity calibration so Kansas statewide connectivity exceeds 20%.
"""

from __future__ import annotations

import pytest

from app.services.geo_kpi_profile import (
    COUNTY_ROUTE_CAP,
    DEFAULT_NEED_SCORE,
    STATE_ROUTE_CAP,
    TRACT_ROUTE_CAP,
    aggregate_connectivity_score,
    county_accessibility_equity,
    normalize_tract_profile,
    rollup_county,
    rollup_state,
    tract_connectivity_score,
    tract_need_score,
)


def test_tract_connectivity_blends_coverage_and_routes() -> None:
    out = tract_connectivity_score(coverage_500m_pct=0.5, routes_serving_tract_count=4)
    assert out["stop_coverage"] == pytest.approx(50.0)
    assert out["route_availability"] == pytest.approx(50.0)
    assert out["connectivity_score"] == pytest.approx(50.0)


def test_tract_connectivity_zero_inputs() -> None:
    out = tract_connectivity_score(coverage_500m_pct=None, routes_serving_tract_count=None)
    assert out["connectivity_score"] == 0.0


def test_tract_route_availability_caps_at_100() -> None:
    out = tract_connectivity_score(
        coverage_500m_pct=1.0, routes_serving_tract_count=TRACT_ROUTE_CAP * 5
    )
    assert out["route_availability"] == pytest.approx(100.0)
    assert out["connectivity_score"] == pytest.approx(100.0)


def test_aggregate_connectivity_uses_separate_components() -> None:
    tract_rows = [
        {
            "population_within_500m_count": 800,
            "population_in_tract_count": 1000,
            "routes_serving_tract_count": 10,
        },
        {
            "population_within_500m_count": 200,
            "population_in_tract_count": 1000,
            "routes_serving_tract_count": 10,
        },
    ]
    out = aggregate_connectivity_score(tract_rows, route_cap=COUNTY_ROUTE_CAP)
    assert out["stop_coverage"] == pytest.approx(0.5)
    assert out["route_availability"] == pytest.approx(40.0)
    assert out["connectivity_score"] == pytest.approx(45.0)
    assert out["population_within_500m_count"] == 1000
    assert out["routes_serving_tract_count"] == 20


def test_aggregate_connectivity_is_not_mean_of_tract_scores() -> None:
    tract_rows = [
        {
            "population_within_500m_count": 100,
            "population_in_tract_count": 100,
            "routes_serving_tract_count": 0,
        },
        {
            "population_within_500m_count": 0,
            "population_in_tract_count": 9900,
            "routes_serving_tract_count": 0,
        },
    ]
    out = aggregate_connectivity_score(tract_rows, route_cap=COUNTY_ROUTE_CAP)
    assert out["stop_coverage"] == pytest.approx(0.01)
    assert out["connectivity_score"] == pytest.approx(0.5)


def test_normalize_tract_profile_zero_fills() -> None:
    profile = normalize_tract_profile({"geoid": "20091000100"})
    assert profile["county_fips"] == "20091"
    for field in (
        "population",
        "jobs_reachable",
        "jobs_reachable_share",
        "median_travel_time_min",
        "transit_travel_time_min",
        "walking_travel_time_min",
    ):
        assert profile[field] == 0.0
    assert profile["connectivity_score"] == 0.0


def test_rollup_county_recalculates_jobs_share_from_aggregates() -> None:
    tracts = [
        normalize_tract_profile(
            {
                "geoid": "20091000100",
                "population": 100,
                "jobs_reachable": 100,
                "jobs_reachable_share": 1.0,
                "population_within_500m_count": 80,
                "population_in_tract_count": 100,
                "routes_serving_tract_count": 5,
                "coverage_500m_pct": 0.8,
            }
        ),
        normalize_tract_profile(
            {
                "geoid": "20091000200",
                "population": 900,
                "jobs_reachable": 0,
                "jobs_reachable_share": 0.0,
                "population_within_500m_count": 0,
                "population_in_tract_count": 900,
                "routes_serving_tract_count": 0,
                "coverage_500m_pct": 0.0,
            }
        ),
    ]
    county = rollup_county(tracts)
    assert county["jobs_reachable"] == 100
    assert county["population"] == 1000
    assert county["jobs_reachable_share"] == pytest.approx(0.1)
    assert "county_stop_coverage" in county
    assert "county_route_availability" in county
    assert county["county_stop_coverage"] == pytest.approx(0.08)


def _representative_kansas_tracts(
    *, n: int = 770, served_fraction: float = 0.5
) -> list[dict]:
    """Synthetic statewide tract set sized like Kansas for calibration.

    Half the tracts are served (coverage 0.5, 2 routes each); the rest are
    zero-filled. Deliberately conservative so the >20% assertion is meaningful.
    """
    profiles: list[dict] = []
    served = int(n * served_fraction)
    for i in range(n):
        is_served = i < served
        profiles.append(
            normalize_tract_profile(
                {
                    "geoid": f"20001{i:06d}",
                    "population": 1500,
                    "population_in_tract_count": 1500,
                    "population_within_500m_count": 750 if is_served else 0,
                    "routes_serving_tract_count": 2 if is_served else 0,
                    "coverage_500m_pct": 0.5 if is_served else 0.0,
                }
            )
        )
    return profiles


def test_statewide_connectivity_exceeds_20_percent() -> None:
    """Calibration: Kansas statewide connectivity must exceed 20%."""
    state = rollup_state(_representative_kansas_tracts())
    assert state["connectivity_score"] > 20.0
    assert "state_stop_coverage" in state
    assert "state_route_availability" in state


def test_state_route_cap_is_larger_than_county_cap() -> None:
    assert TRACT_ROUTE_CAP < COUNTY_ROUTE_CAP < STATE_ROUTE_CAP


def test_need_blends_socioeconomic_and_access_deficit() -> None:
    out = tract_need_score(population_need_index=0.6, jobs_reachable_share=0.5)
    assert out == pytest.approx(57.0)


def test_need_zero_fills_missing_accessibility() -> None:
    out = tract_need_score(population_need_index=0.6, jobs_reachable_share=None)
    assert out == pytest.approx(42.0)


def test_need_builds_socioeconomic_from_raw_acs_places() -> None:
    out = tract_need_score(
        mobility_need_score=0.4, health_burden_score=0.6, jobs_reachable_share=1.0
    )
    assert out == pytest.approx(35.0)


def test_need_higher_for_tracts_without_gtfs_service() -> None:
    """No stops AND no routes → access need fully unmet (higher score) than a
    served tract with identical demographics and no accessibility data."""
    served = tract_need_score(
        population_need_index=0.4,
        jobs_reachable_share=None,
        stops_in_tract_count=3,
        routes_serving_tract_count=2,
    )
    unserved = tract_need_score(
        population_need_index=0.4,
        jobs_reachable_share=None,
        stops_in_tract_count=0,
        routes_serving_tract_count=0,
    )
    assert unserved > served


def test_need_unserved_forces_max_access_deficit() -> None:
    """A single remaining route/stop keeps the tract 'served' (binary)."""
    one_route = tract_need_score(
        population_need_index=0.4,
        jobs_reachable_share=None,
        stops_in_tract_count=0,
        routes_serving_tract_count=1,
    )
    zero_service = tract_need_score(
        population_need_index=0.4,
        jobs_reachable_share=None,
        stops_in_tract_count=0,
        routes_serving_tract_count=0,
    )
    assert zero_service > one_route


def test_need_defaults_to_25_when_all_inputs_missing() -> None:
    assert tract_need_score() == DEFAULT_NEED_SCORE
    assert tract_need_score(
        population_need_index=0.0, jobs_reachable_share=1.0
    ) == DEFAULT_NEED_SCORE


def test_normalize_tract_profile_need_never_null() -> None:
    assert normalize_tract_profile({"geoid": "20091000100"})["need_score"] == (
        DEFAULT_NEED_SCORE
    )


def test_county_need_is_population_weighted_rollup() -> None:
    tracts = [
        normalize_tract_profile(
            {"geoid": "20091000100", "population": 900, "population_need_index": 0.8}
        ),
        normalize_tract_profile(
            {
                "geoid": "20091000200",
                "population": 100,
                "population_need_index": 0.0,
                "jobs_reachable_share": 1.0,
            }
        ),
    ]
    assert tracts[0]["need_score"] == pytest.approx(56.0)
    assert tracts[1]["need_score"] == pytest.approx(DEFAULT_NEED_SCORE)
    county = rollup_county(tracts)
    assert county["need_score"] == pytest.approx(52.9)


def test_state_need_floors_at_default_when_no_population() -> None:
    state = rollup_state([normalize_tract_profile({"geoid": "20091000100"})])
    assert state["need_score"] == DEFAULT_NEED_SCORE
