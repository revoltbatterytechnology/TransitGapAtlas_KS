"""Tests for composite need score helper."""

from app.services.ai_insight_gen import _county_body
from app.services.county_scores import CountyRollup
from app.services.need_score import composite_need


def test_composite_need_both_present() -> None:
    assert composite_need(0.4, 0.6) == 0.5


def test_composite_need_acs_only() -> None:
    assert composite_need(0.25, None) == 0.25


def test_composite_need_health_only() -> None:
    assert composite_need(None, 0.3) == 0.3


def test_county_body_includes_health_and_jobs() -> None:
    county = CountyRollup(
        state_fips="20",
        county_fips="20091",
        county_name="Johnson County",
        population=100_000,
        median_household_income=75_000,
        pct_age_65_plus=0.12,
        pct_below_poverty=0.08,
        pct_population_with_disability=0.11,
        pct_veteran=0.07,
        average_mobility_need=0.2,
        average_health_burden=0.35,
        average_composite_need=0.27,
        underserved_share=0.0,
        gap_count=12,
        population_uncovered=5000,
        average_gap_score=0.55,
        average_jobs_reachable_share=0.42,
        jobs_reachable_total=1200,
        population_weighted_connectivity=61.0,
        jobs_density_per_capita=1.2,
        accessibility_run_id="00000000-0000-0000-0000-000000000001",
    )
    body = _county_body(county)
    assert "CDC PLACES" in body
    assert "LEHD" in body or "jobs reachable" in body.lower()
    assert "Johnson County" not in body  # body uses population line not name
    assert "5,000" in body
