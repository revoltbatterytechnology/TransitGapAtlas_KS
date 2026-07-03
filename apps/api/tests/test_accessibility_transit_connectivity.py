from __future__ import annotations

from types import SimpleNamespace

from app.services.accessibility_engine import (
    _DestinationRow,
    _OriginRow,
    _enrich_no_transit_service,
    _enrich_transit_connectivity_score,
)


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return self._rows


class _FakeDb:
    """Returns empty GTFS rows so ``_enrich_no_transit_service`` falls back to the
    POI heuristic (no authoritative tract_metrics in this unit test)."""

    def execute(self, *_args, **_kwargs):
        return _FakeResult([])


def _finding(*, geoid: str, county_fips: str, transit_tt: float = 25.0) -> dict:
    return {
        "geoid": geoid,
        "county_fips": county_fips,
        "transit_travel_time_min": transit_tt,
        "poi_reachable_by_category": {
            "hospital": {"reachable": 1, "total": 2, "share": 0.5},
        },
        "metrics": {},
    }


def test_transit_connectivity_score_from_county_poi_reachability() -> None:
    county = "20001"
    origins = [_OriginRow(
        geoid=f"{county}030100",
        geo_type="tract",
        state_fips="20",
        county_fips=county,
        lon=-95.0,
        lat=39.0,
        population=1000,
    )]
    destinations = [
        _DestinationRow(
            point_id="poi:1",
            lon=-95.1,
            lat=39.1,
            kind="poi",
            category="hospital",
            geoid=f"{county}030100",
        ),
        _DestinationRow(
            point_id="poi:2",
            lon=-95.2,
            lat=39.2,
            kind="poi",
            category="hospital",
            geoid=f"{county}030200",
        ),
        _DestinationRow(
            point_id="poi:3",
            lon=-95.3,
            lat=39.3,
            kind="poi",
            category="hospital",
            geoid="20002010100",
        ),
    ]
    matrix_rows = [
        SimpleNamespace(from_id=origins[0].geoid, to_id="poi:1", travel_time_min=45.0),
        SimpleNamespace(from_id=origins[0].geoid, to_id="poi:2", travel_time_min=55.0),
        SimpleNamespace(from_id=origins[0].geoid, to_id="poi:3", travel_time_min=30.0),
        SimpleNamespace(from_id=origins[0].geoid, to_id="poi:2", travel_time_min=75.0),
    ]
    findings = [_finding(geoid=origins[0].geoid, county_fips=county)]

    _enrich_transit_connectivity_score(
        findings=findings,
        destinations=destinations,
        matrix_rows=matrix_rows,
    )

    assert findings[0]["transit_connectivity_score"] == 100.0
    assert findings[0]["metrics"]["transit_connectivity_poi_total_county"] == 2
    assert findings[0]["metrics"]["transit_connectivity_poi_reachable_60min"] == 2


def test_transit_connectivity_forced_zero_when_no_transit() -> None:
    findings = [_finding(geoid="20001030100", county_fips="20001", transit_tt=0.0)]
    destinations = [
        _DestinationRow(
            point_id="poi:1",
            lon=-95.1,
            lat=39.1,
            kind="poi",
            category="hospital",
            geoid="20001030100",
        ),
    ]
    matrix_rows = [
        SimpleNamespace(from_id="20001030100", to_id="poi:1", travel_time_min=20.0),
    ]

    _enrich_no_transit_service(_FakeDb(), findings=findings, state_fips="20")
    _enrich_transit_connectivity_score(
        findings=findings,
        destinations=destinations,
        matrix_rows=matrix_rows,
    )

    assert findings[0]["transit_connectivity_score"] == 0.0
    assert findings[0]["metrics"]["transit_connectivity_poi_reachable_60min"] == 1
