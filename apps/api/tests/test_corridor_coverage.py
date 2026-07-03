"""Tests for the corridor-coverage snapshot serialization (no DB required).

Focuses on the county-local in-corridor / unreachable counts surfaced for the
UI — e.g. a county whose corridor contains 3 fire stations, none reachable,
must report ``in_corridor_count=3`` and ``unreachable_count=3`` rather than 0.
"""

from app.services.corridor_coverage import (
    CorridorCoverageResult,
    CorridorMeta,
    CountyCoverage,
    result_to_snapshot,
)


def _result_with_unreachable_fire_stations() -> CorridorCoverageResult:
    in_corridor_unreachable = [
        {
            "id": str(i),
            "type": "fire_station",
            "name": f"Station {i}",
            "lat": 39.0 + i * 0.01,
            "lon": -95.0,
        }
        for i in range(3)
    ]
    out_of_corridor_unreachable = [
        {
            "id": "99",
            "type": "hospital",
            "name": "Rural hospital",
            "lat": 38.5,
            "lon": -96.0,
        }
    ]
    county_unreachable = in_corridor_unreachable + out_of_corridor_unreachable
    county = CountyCoverage(
        county_fips="20135",
        raw_score=0.0,
        score=0.0,
        reachable_count=0,
        total_count=0,
        reachable_share=None,
        by_category={},
        reachable_destinations=[],
        unreachable_destinations=[],
        critical_reachable_count=0,
        critical_total_count=3,
        critical_scope_total_count=4,
        critical_score=0.0,
        critical_by_type={"fire_station": 0},
        critical_reachable=[],
        critical_unreachable=county_unreachable,
        critical_unreachable_in_corridor=in_corridor_unreachable,
    )
    return CorridorCoverageResult(
        state_fips="20",
        corridor=CorridorMeta(
            buffer_m=1600.0,
            corridor_area_km2=10.0,
            destinations_in_corridor=0,
            critical_in_corridor=3,
        ),
        planning_score=None,
        planning_reachable_count=0,
        planning_total_count=0,
        planning_reachable_share=None,
        planning_by_category={},
        planning_reachable=[],
        planning_unreachable=[],
        critical_score=0.0,
        critical_reachable_count=0,
        critical_total_count=3,
        critical_scope_total_count=4,
        critical_by_type={"fire_station": 0},
        critical_reachable=[],
        critical_unreachable=county_unreachable,
        critical_unreachable_in_corridor=in_corridor_unreachable,
        by_county=[county],
    )


def test_snapshot_exposes_in_corridor_and_unreachable_counts() -> None:
    snap = result_to_snapshot(_result_with_unreachable_fire_stations())

    crit = snap["critical_infrastructure"]
    assert crit["in_corridor_count"] == 3
    assert crit["scope_total_count"] == 4
    assert crit["total_count"] == 4
    assert crit["unreachable_count"] == 4
    assert crit["unreachable_in_corridor_count"] == 3
    assert crit["reachable_count"] == 0
    assert len(crit["unreachable"]) == 4
    assert len(crit["unreachable_in_corridor"]) == 3

    county = crit["by_county"][0]
    assert county["county_fips"] == "20135"
    assert county["total_count"] == 4
    assert county["scope_total_count"] == 4
    assert county["in_corridor_count"] == 3
    assert county["unreachable_count"] == 4
    assert county["unreachable_in_corridor_count"] == 3
    assert county["reachable_count"] == 0
    assert len(county["unreachable"]) == 4
    assert len(county["unreachable_in_corridor"]) == 3


def test_snapshot_planning_counts_complement_reachable() -> None:
    snap = result_to_snapshot(_result_with_unreachable_fire_stations())
    planning = snap["planning"]
    assert planning["in_corridor_count"] == planning["total_count"]
    assert planning["unreachable_count"] == max(
        planning["total_count"] - planning["reachable_count"], 0
    )
