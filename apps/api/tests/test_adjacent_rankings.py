"""Tests for the adjacent-county ranking filter in the insights router.

Given a selected county and its neighbours, the endpoint returns only that set,
re-ranked within the set (best composite first, rank 1 = best), with no LLM
summary field.
"""

from types import SimpleNamespace

from app.routers import insights as insights_router
from app.services import insights_data_prep


def _rec(fips, composite, **kw):
    base = dict(
        fips=fips,
        county_name=f"County {fips}",
        composite_score=composite,
        connectivity_score=50.0,
        need_score=40.0,
        accessibility_score=45.0,
        gap_count=1,
        population_at_risk=100,
        summary="should be dropped in adjacent mode",
    )
    base.update(kw)
    return base


def test_adjacent_rankings_filters_and_reranks(monkeypatch) -> None:
    all_records = [
        _rec("20091", 30.0),
        _rec("20045", 10.0),
        _rec("20103", 80.0),
        _rec("20209", 55.0),
    ]
    rankings = {"all_records": all_records}

    monkeypatch.setattr(
        insights_data_prep,
        "_county_adjacency",
        lambda db, *, state_fips: {"20091": {"20045", "20103"}},
    )

    run = SimpleNamespace(id="run-1", status="succeeded")
    out = insights_router._adjacent_county_rankings(
        db=None, run=run, rankings=rankings, county_fips="20091"
    )

    assert out["mode"] == "adjacent"
    assert out["selected_county_fips"] == "20091"
    fips = [i["fips"] for i in out["items"]]
    assert "20209" not in fips
    assert set(fips) == {"20091", "20045", "20103"}
    assert fips[0] == "20103"
    assert fips[-1] == "20045"
    assert out["items"][0]["rank"] == 1
    best = next(i for i in out["items"] if i["fips"] == "20103")
    assert best["rank"] == 1
    assert "summary" not in out["metrics_columns"]
    assert out["county_count"] == 3


def test_adjacent_rankings_no_neighbors(monkeypatch) -> None:
    rankings = {"all_records": [_rec("20091", 30.0)]}
    monkeypatch.setattr(
        insights_data_prep, "_county_adjacency", lambda db, *, state_fips: {}
    )
    run = SimpleNamespace(id="run-1", status="succeeded")
    out = insights_router._adjacent_county_rankings(
        db=None, run=run, rankings=rankings, county_fips="20091"
    )
    assert [i["fips"] for i in out["items"]] == ["20091"]
    assert out["items"][0]["rank"] == 1
