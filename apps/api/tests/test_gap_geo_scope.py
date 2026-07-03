from __future__ import annotations

import pytest
from fastapi import HTTPException

from app.schemas.gap_scope import GapGeoScope, gap_geo_scope_dep


def test_empty_scope_is_inactive() -> None:
    scope = gap_geo_scope_dep()
    assert not scope.is_active()
    assert scope.effective_county_fips is None
    assert scope.effective_tract_geoid is None


def test_blank_strings_treated_as_unset() -> None:
    scope = gap_geo_scope_dep(county_fips="  ", tract_geoid="", geoid=None)
    assert not scope.is_active()


def test_county_only_scope() -> None:
    scope = gap_geo_scope_dep(county_fips="20091")
    assert scope.is_active()
    assert scope.effective_county_fips == "20091"
    assert scope.effective_tract_geoid is None


def test_tract_derives_county() -> None:
    scope = gap_geo_scope_dep(tract_geoid="20091030100")
    assert scope.effective_county_fips == "20091"
    assert scope.effective_tract_geoid == "20091030100"


def test_block_group_derives_tract_and_county() -> None:
    scope = gap_geo_scope_dep(geoid="200910301001")
    assert scope.effective_county_fips == "20091"
    assert scope.effective_tract_geoid == "20091030100"


def test_consistent_hierarchy_accepted() -> None:
    scope = gap_geo_scope_dep(
        county_fips="20091", tract_geoid="20091030100", geoid="200910301001"
    )
    assert scope.effective_county_fips == "20091"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"county_fips": "2009"},
        {"county_fips": "2009X"},
        {"tract_geoid": "200910301"},
        {"geoid": "20091030100"},
    ],
)
def test_bad_lengths_rejected(kwargs: dict[str, str]) -> None:
    with pytest.raises(HTTPException) as exc:
        gap_geo_scope_dep(**kwargs)
    assert exc.value.status_code == 400


@pytest.mark.parametrize(
    "kwargs",
    [
        {"county_fips": "20091", "tract_geoid": "29095030100"},
        {"county_fips": "20091", "geoid": "290950301001"},
        {"tract_geoid": "20091030100", "geoid": "200910302001"},
    ],
)
def test_mismatched_hierarchy_rejected(kwargs: dict[str, str]) -> None:
    with pytest.raises(HTTPException) as exc:
        gap_geo_scope_dep(**kwargs)
    assert exc.value.status_code == 400


def test_tract_clauses_prefer_tract_over_county() -> None:
    scope = GapGeoScope(county_fips="20091", tract_geoid="20091030100")
    clauses, params = scope.tract_sql_clauses()
    assert clauses == ["metrics->>'geoid' = :scope_tract"]
    assert params == {"scope_tract": "20091030100"}


def test_tract_clauses_block_group_uses_parent_tract() -> None:
    scope = GapGeoScope(geoid="200910301001")
    clauses, params = scope.tract_sql_clauses()
    assert params == {"scope_tract": "20091030100"}


def test_tract_clauses_county_only() -> None:
    scope = GapGeoScope(county_fips="20091")
    clauses, params = scope.tract_sql_clauses()
    assert clauses == ["metrics->>'county_fips' = :scope_county"]
    assert params == {"scope_county": "20091"}


def test_block_group_clauses_exact_geoid() -> None:
    scope = GapGeoScope(geoid="200910301001")
    clauses, params = scope.block_group_sql_clauses()
    assert clauses == ["geoid = :scope_bg"]
    assert params == {"scope_bg": "200910301001"}


def test_block_group_clauses_tract_prefix() -> None:
    scope = GapGeoScope(tract_geoid="20091030100")
    clauses, params = scope.block_group_sql_clauses()
    assert clauses == ["LEFT(geoid, 11) = :scope_tract"]
    assert params == {"scope_tract": "20091030100"}


def test_block_group_clauses_county_prefix() -> None:
    scope = GapGeoScope(county_fips="20091")
    clauses, params = scope.block_group_sql_clauses()
    assert clauses == ["LEFT(geoid, 5) = :scope_county"]
    assert params == {"scope_county": "20091"}


def test_inactive_scope_emits_no_clauses() -> None:
    scope = GapGeoScope()
    assert scope.tract_sql_clauses() == ([], {})
    assert scope.block_group_sql_clauses() == ([], {})
