from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from app.schemas.analyses import ScoreSet
from app.schemas.gap_scope import GapGeoScope
from app.services.insight_geo_scope import (
    resolve_scoped_insights,
    resolve_scoped_scores,
)
from app.services.insights import _attach_county_performance
from app.services.kpi_engine import compute_county_kpi_rollups


class _FakeResult:
    def __init__(self, rows: list):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return self._rows

    def first(self):
        return self._rows[0] if self._rows else None

    def scalar_one_or_none(self):
        return self._rows[0] if self._rows else None


class _RaisingDB:
    def execute(self, *args, **kwargs):  # noqa: ANN002, ANN003
        raise AssertionError("resolve_scoped_scores must not hit the DB here")


class _RollupDB:
    def __init__(self, conn_rows: list[dict], acc_rows: list[dict]):
        self.conn_rows = conn_rows
        self.acc_rows = acc_rows

    def execute(self, sql, params=None):  # noqa: ANN001
        s = str(sql)
        if "kpi_tract_connectivity" in s:
            return _FakeResult(self.conn_rows)
        if "accessibility_findings" in s:
            return _FakeResult(self.acc_rows)
        return _FakeResult([])


def _score_set() -> ScoreSet:
    return ScoreSet(
        frequency_score=80.0,
        routing_source="r5",
        details={"frequency": {"raw_frequency_score": 80.0}},
    )


def test_county_rollup_aggregates_per_county() -> None:
    census_rows = [
        {"geoid": "20091000100", "population": 100, "composite_need_score": 0.6, "lon": -95, "lat": 39},
        {"geoid": "20091000200", "population": 100, "composite_need_score": 0.8, "lon": -95, "lat": 39},
        {"geoid": "20055000100", "population": 50, "composite_need_score": 0.4, "lon": -95, "lat": 39},
    ]
    conn_rows = [
        {"geoid": "20091000100", "connectivity_score": 40.0},
        {"geoid": "20091000200", "connectivity_score": 60.0},
        {"geoid": "20055000100", "connectivity_score": 20.0},
    ]
    acc_rows = [
        {"geoid": "20091000100", "county_fips": "20091", "connectivity_score": 30.0,
         "jobs_reachable_share": 0.5, "transit_travel_time_min": 20.0,
         "walking_travel_time_min": 25.0, "median_travel_time_min": 22.0, "population": 100},
        {"geoid": "20091000200", "county_fips": "20091", "connectivity_score": 50.0,
         "jobs_reachable_share": 0.7, "transit_travel_time_min": 0.0,
         "walking_travel_time_min": 40.0, "median_travel_time_min": 35.0, "population": 100},
        {"geoid": "20055000100", "county_fips": "20055", "connectivity_score": 10.0,
         "jobs_reachable_share": 0.3, "transit_travel_time_min": 5.0,
         "walking_travel_time_min": 10.0, "median_travel_time_min": 8.0, "population": 50},
    ]

    db = _RollupDB(conn_rows, acc_rows)
    rollups = compute_county_kpi_rollups(
        db,
        insight_run_id=uuid.uuid4(),
        census_rows=census_rows,
        score_set=_score_set(),
        budget_minutes=30,
        acc_id=uuid.uuid4(),
    )

    assert set(rollups) == {"20091", "20055"}
    a = rollups["20091"]
    assert a["connectivity_score"] == pytest.approx(50.0)
    assert a["need_score"] == pytest.approx(61.0)
    assert a["accessibility_score"] == pytest.approx(40.0)
    assert a["transit_travel_time_score"] == pytest.approx(50.0)
    assert a["walking_travel_time_score"] == pytest.approx(50.0)
    assert a["jobs_access_share"] == pytest.approx(0.6)
    assert a["frequency_score"] == pytest.approx(60.0)
    assert a["equity_score"] == pytest.approx(71.4)

    b = rollups["20055"]
    assert b["connectivity_score"] == pytest.approx(20.0)
    assert b["transit_travel_time_score"] == pytest.approx(100.0)
    assert b["frequency_score"] == pytest.approx(80.0 * (0.5 + 0.5 * 0.20))


def test_county_rollup_treats_null_accessibility_as_zero() -> None:
    census_rows = [
        {"geoid": "20091000100", "population": 100, "composite_need_score": 0.6, "lon": -95, "lat": 39},
        {"geoid": "20091000200", "population": 100, "composite_need_score": 0.8, "lon": -95, "lat": 39},
        {"geoid": "20091000300", "population": 1000, "composite_need_score": 0.5, "lon": -95, "lat": 39},
    ]
    conn_rows = [
        {"geoid": "20091000100", "connectivity_score": 40.0},
        {"geoid": "20091000200", "connectivity_score": 60.0},
        {"geoid": "20091000300", "connectivity_score": 20.0},
    ]
    acc_rows = [
        {"geoid": "20091000100", "county_fips": "20091", "connectivity_score": 30.0,
         "jobs_reachable_share": 0.5, "transit_travel_time_min": 20.0,
         "walking_travel_time_min": 25.0, "median_travel_time_min": 22.0, "population": 100},
        {"geoid": "20091000200", "county_fips": "20091", "connectivity_score": 50.0,
         "jobs_reachable_share": 0.7, "transit_travel_time_min": 0.0,
         "walking_travel_time_min": 40.0, "median_travel_time_min": 35.0, "population": 100},
        {"geoid": "20091000300", "county_fips": "20091", "connectivity_score": None,
         "jobs_reachable_share": 0.2, "transit_travel_time_min": 10.0,
         "walking_travel_time_min": 15.0, "median_travel_time_min": 12.0, "population": 1000},
    ]

    db = _RollupDB(conn_rows, acc_rows)
    rollups = compute_county_kpi_rollups(
        db,
        insight_run_id=uuid.uuid4(),
        census_rows=census_rows,
        score_set=_score_set(),
        budget_minutes=30,
        acc_id=uuid.uuid4(),
    )

    assert rollups["20091"]["accessibility_score"] == pytest.approx(8000 / 1200)


def test_state_accessibility_treats_null_as_zero() -> None:
    from app.services.kpi_engine import _accessibility_from_r5

    class _AccDB:
        def execute(self, sql, params=None):  # noqa: ANN001
            return _FakeResult([
                {"connectivity_score": 40.0, "population": 100},
                {"connectivity_score": None, "population": 1000},
                {"connectivity_score": 60.0, "population": 100},
            ])

    score, details = _accessibility_from_r5(_AccDB(), acc_id=uuid.uuid4())
    assert score == pytest.approx(10000 / 1200)
    assert details["n_tracts"] == 3


def test_state_accessibility_includes_zero_connectivity() -> None:
    from app.services.kpi_engine import _accessibility_from_r5

    class _AccDB:
        def execute(self, sql, params=None):  # noqa: ANN001
            return _FakeResult([
                {"connectivity_score": 40.0, "population": 100},
                {"connectivity_score": 0.0, "population": 1000},
                {"connectivity_score": 60.0, "population": 100},
            ])

    score, details = _accessibility_from_r5(_AccDB(), acc_id=uuid.uuid4())
    assert score == pytest.approx(10000 / 1200)
    assert details["n_tracts"] == 3


def test_state_frequency_excludes_null_and_zero() -> None:
    """State/county frequency_score uses only tracts with score > 0."""
    tracts = [
        (40.0, 100),
        (0.0, 1000),
        (10.0, 100),
        (None, 50),
    ]
    eligible = [
        (score, pop)
        for score, pop in tracts
        if score is not None and score > 0 and pop > 0
    ]
    assert eligible == [(40.0, 100), (10.0, 100)]
    weighted = sum(s * p for s, p in eligible) / sum(p for _, p in eligible)
    assert weighted == pytest.approx(25.0)


def test_state_transit_connectivity_treats_null_as_zero() -> None:
    """State/county transit_connectivity_score includes all tracts; null counts as 0."""
    tracts = [
        (40.0, 100),
        (0.0, 1000),
        (60.0, 100),
        (None, 50),
    ]
    weighted = sum((score or 0.0) * pop for score, pop in tracts if pop > 0) / sum(
        pop for _, pop in tracts if pop > 0
    )
    assert weighted == pytest.approx(40.0 / 1250 * 100 + 0 + 60.0 / 1250 * 100)
    assert weighted == pytest.approx(8.0)


def test_county_rollup_without_accessibility_keeps_connectivity() -> None:
    census_rows = [
        {"geoid": "20091000100", "population": 100, "composite_need_score": 0.6, "lon": -95, "lat": 39},
    ]
    conn_rows = [{"geoid": "20091000100", "connectivity_score": 44.0}]
    db = _RollupDB(conn_rows, [])
    rollups = compute_county_kpi_rollups(
        db,
        insight_run_id=uuid.uuid4(),
        census_rows=census_rows,
        score_set=_score_set(),
        budget_minutes=30,
        acc_id=None,
    )
    c = rollups["20091"]
    assert c["connectivity_score"] == pytest.approx(44.0)
    assert c["accessibility_score"] is None
    assert c["transit_travel_time_score"] is None


def _run(snapshot: dict) -> SimpleNamespace:
    return SimpleNamespace(id=uuid.uuid4(), input_snapshot=snapshot)


def test_inactive_scope_returns_statewide_without_db() -> None:
    snapshot = {"scores": {"connectivity_score": 12.0, "need_score": 50.0}}
    out = resolve_scoped_scores(_RaisingDB(), _run(snapshot), GapGeoScope())
    assert out["is_scoped"] is False
    assert out["scope_level"] == "state"
    assert out["scores"]["connectivity_score"] == 12.0
    assert out["county_fips"] is None


def test_county_scope_uses_snapshot_rollup_no_recompute() -> None:
    snapshot = {
        "scores": {"connectivity_score": 12.0, "need_score": 50.0, "equity_score": 99.0},
        "scores_by_county": {
            "20091": {"connectivity_score": 42.1, "need_score": 67.3},
        },
        "config": {"reachability_minutes": 30},
    }
    out = resolve_scoped_scores(_RaisingDB(), _run(snapshot), GapGeoScope(county_fips="20091"))
    assert out["is_scoped"] is True
    assert out["scope_level"] == "county"
    assert out["county_fips"] == "20091"
    assert out["scores"]["connectivity_score"] == 42.1
    assert out["scores"]["need_score"] == 67.3
    assert out["scores"]["equity_score"] == 99.0
    # scoped_dims reports only the dimensions the rollup actually overrode, so
    # the UI can badge equity_score (left at its statewide value) as a fallback.
    assert set(out["scoped_dims"]) == {"connectivity_score", "need_score"}
    assert "equity_score" not in out["scoped_dims"]


class _TractDB:
    def execute(self, sql, params=None):  # noqa: ANN001
        s = str(sql)
        if "tract_metrics" in s:
            return _FakeResult([
                {"coverage_500m_pct": 0.5, "routes_serving_tract_count": 4,
                 "population_need_index": 0.62},
            ])
        if "accessibility_findings" in s:
            return _FakeResult([
                {"connectivity_score": 55.0, "transit_travel_time_min": 10.0,
                 "walking_travel_time_min": 40.0, "jobs_reachable_share": 0.5},
            ])
        return _FakeResult([])


def test_tract_scope_joins_connectivity_and_accessibility() -> None:
    snapshot = {
        "scores": {
            "connectivity_score": 12.0,
            "accessibility_score": 5.0,
            "details": {"accessibility_kpi": {"accessibility_run_id": str(uuid.uuid4())}},
        },
        "config": {"reachability_minutes": 30},
    }
    out = resolve_scoped_scores(_TractDB(), _run(snapshot), GapGeoScope(tract_geoid="20091000100"))
    assert out["scope_level"] == "tract"
    assert out["scores"]["connectivity_score"] == pytest.approx(50.0)
    assert out["scores"]["accessibility_score"] == pytest.approx(55.0)
    assert out["scores"]["transit_travel_time_score"] == pytest.approx(100.0)
    assert out["scores"]["walking_travel_time_score"] == pytest.approx(0.0)
    assert out["scores"]["need_score"] == pytest.approx(58.4)
    scoped_dims = set(out["scoped_dims"])
    assert {
        "connectivity_score",
        "accessibility_score",
        "transit_travel_time_score",
        "walking_travel_time_score",
        "travel_time_score",
        "need_score",
    } <= scoped_dims
    assert "equity_score" not in scoped_dims
    assert "frequency_score" not in scoped_dims


def test_tract_scope_keeps_statewide_equity_without_county_proxy() -> None:
    snapshot = {
        "scores": {
            "connectivity_score": 12.0,
            "equity_score": 77.0,
            "details": {"accessibility_kpi": {"accessibility_run_id": str(uuid.uuid4())}},
        },
        "scores_by_county": {
            "20091": {"equity_score": 42.0},
        },
        "config": {"reachability_minutes": 30},
    }
    out = resolve_scoped_scores(_TractDB(), _run(snapshot), GapGeoScope(tract_geoid="20091000100"))
    assert out["scope_level"] == "tract"
    assert out["scores"]["equity_score"] == pytest.approx(77.0)
    assert "equity_score" not in out["scoped_dims"]

    def execute(self, sql, params=None):  # noqa: ANN001
        s = str(sql)
        if "kpi_tract_connectivity" in s:
            return _FakeResult([48.0])
        if "tract_metrics" in s:
            return _FakeResult([])
        if "accessibility_findings" in s:
            return _FakeResult([
                {"wt_conn": 33.0, "wt_jobs_share": 0.55, "n": 4, "transit_meeting": 2, "transit_n": 4,
                 "walk_meeting": 3, "walk_n": 4},
            ])
        return _FakeResult([])


def test_county_scope_falls_back_to_readonly_aggregation() -> None:
    snapshot = {
        "scores": {
            "connectivity_score": 12.0,
            "need_score": 50.0,
            "details": {"accessibility_kpi": {"accessibility_run_id": str(uuid.uuid4())}},
        },
        "config": {"reachability_minutes": 30},
    }
    out = resolve_scoped_scores(
        _ReadonlyCountyDB(), _run(snapshot), GapGeoScope(county_fips="20091")
    )
    assert out["scope_level"] == "county"
    assert out["scores"]["connectivity_score"] == pytest.approx(48.0)
    assert out["scores"]["accessibility_score"] == pytest.approx(33.0)
    assert out["scores"]["transit_travel_time_score"] == pytest.approx(50.0)
    assert out["scores"]["walking_travel_time_score"] == pytest.approx(75.0)
    assert out["scores"]["need_score"] == pytest.approx(13.5)
    assert "need_score" in out["scoped_dims"]


def test_resolve_scoped_insights_filters_by_county() -> None:
    from sqlalchemy import select

    from app.db import models

    stmt = select(models.Insight)
    scoped = resolve_scoped_insights(stmt, GapGeoScope(county_fips="20091"))
    compiled = str(scoped.compile(compile_kwargs={"literal_binds": True}))
    assert "20091" in compiled
    assert "county_fips" in compiled
    assert "member_fips" in compiled


def test_resolve_scoped_insights_county_only() -> None:
    from sqlalchemy import select

    from app.db import models

    stmt = select(models.Insight)
    scoped = resolve_scoped_insights(stmt, GapGeoScope(county_fips="20091"))
    compiled = str(scoped.compile(compile_kwargs={"literal_binds": True}))
    assert "20091" in compiled
    assert "county_fips" in compiled
    assert "member_fips" in compiled
    assert "executive_summary" not in compiled
    assert "kpi_baseline" not in compiled


def test_resolve_scoped_insights_inactive_is_noop() -> None:
    from sqlalchemy import select

    from app.db import models

    stmt = select(models.Insight)
    assert resolve_scoped_insights(stmt, GapGeoScope()) is stmt


def test_attach_county_performance_merges_score() -> None:
    scores_by_county = {
        "20091": {
            "connectivity_score": 50.0,
            "need_score": 70.0,
            "equity_score": 80.0,
            "frequency_score": 60.0,
            "accessibility_score": 40.0,
            "jobs_access_share": 0.6,
        }
    }
    corridor_snapshot = {"planning": {"by_county": [{"county_fips": "20091", "score": 65.0}]}}
    counties = [SimpleNamespace(county_fips="20091", average_gap_score=0.4)]

    _attach_county_performance(
        scores_by_county,
        corridor_snapshot=corridor_snapshot,
        counties=counties,
        routing_source="r5",
    )
    merged = scores_by_county["20091"]
    assert merged["performance_score"] is not None
    assert "performance_components" in merged
    assert merged["performance_components"]["connectivity"] == pytest.approx(50.0)
