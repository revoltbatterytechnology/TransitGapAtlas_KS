"""Unit tests for ACS parsing and source count mapping."""

from app.services.census_ingest import (
    _acs_request_params,
    build_source_from_acs_raw,
    parse_acs_value,
)


def test_parse_acs_value_rejects_sentinels() -> None:
    assert parse_acs_value(None) is None
    assert parse_acs_value("") is None
    assert parse_acs_value("-") is None
    assert parse_acs_value(-666666666) is None
    assert parse_acs_value(70781) == 70781


def test_build_source_scrubs_negative_income() -> None:
    payload = build_source_from_acs_raw(
        {
            "population": 100,
            "median_household_income": -666666666,
            "poverty_universe": None,
            "below_poverty": None,
        }
    )
    assert payload["median_household_income_usd"] is None


def test_acs_request_params_block_group_includes_hierarchy() -> None:
    params = _acs_request_params("20", "block group", "NAME,B01003_001E")
    assert params[:3] == [
        ("get", "NAME,B01003_001E"),
        ("for", "block group:*"),
        ("in", "state:20"),
    ]
    assert ("in", "county:*") in params
    assert ("in", "tract:*") in params


def test_acs_request_params_tract_uses_state_only() -> None:
    params = _acs_request_params("20", "tract", "NAME")
    assert params == [("get", "NAME"), ("for", "tract:*"), ("in", "state:20")]
