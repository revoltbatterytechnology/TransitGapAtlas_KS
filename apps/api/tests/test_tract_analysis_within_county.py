"""Tests for the within-county tract analysis helpers (no DB required).

Percentiles must be computed over each county's own tracts only, members are
tract GEOIDs, and destination failures flag no-transit / unreachable-hospital
tracts.
"""

from app.services.insights_data_prep import (
    build_tract_destination_failures_for_county,
    build_tract_equity_quintiles_for_county,
    build_tract_risk_clusters_for_county,
)


def _tract(geoid, **kw):
    base = dict(
        geoid=geoid,
        county_fips=geoid[:5],
        population=1_000,
        composite_score=50.0,
        connectivity_score=50.0,
        accessibility_score=50.0,
        frequency_score=50.0,
        need_score=50.0,
        gap_score=0.5,
        gap_count=0,
        population_at_risk=0,
        nearest_stop_distance_m=500.0,
        has_transit_service=True,
        hospital_reachable=True,
        severity="normal",
        severity_rank=1,
    )
    base.update(kw)
    return base


def test_risk_clusters_percentiles_within_county() -> None:
    needs = [10.0, 20.0, 30.0, 40.0, 90.0]
    conns = [90.0, 80.0, 70.0, 60.0, 10.0]
    records = [
        _tract(f"2009100{i}00", need_score=n, connectivity_score=c, population_at_risk=100 * i)
        for i, (n, c) in enumerate(zip(needs, conns), start=1)
    ]
    out = build_tract_risk_clusters_for_county(records)
    clusters = {c["cluster_id"]: c for c in out["items"]}
    assert "high_need_poor_service" in clusters
    members = set(clusters["high_need_poor_service"]["member_geoids"])
    assert members == {"2009100400", "2009100500"}
    assert all(len(g) == 10 or len(g) == 11 for g in members)


def test_risk_clusters_empty_input() -> None:
    out = build_tract_risk_clusters_for_county([])
    assert out["items"] == []


def test_equity_quintiles_split_within_county() -> None:
    records = [
        _tract(f"200910{i:03d}00", need_score=float(i), connectivity_score=float(100 - i))
        for i in range(1, 11)
    ]
    out = build_tract_equity_quintiles_for_county(records)
    quintiles = out["quintiles"]
    assert len(quintiles) == 5
    assert [q["quintile"] for q in quintiles] == [1, 2, 3, 4, 5]
    assert quintiles[0]["median_need"] < quintiles[-1]["median_need"]
    assert "connectivity_q1_minus_q5" in out["disparities"]


def test_equity_quintiles_too_few_tracts() -> None:
    records = [_tract("2009100100"), _tract("2009100200")]
    out = build_tract_equity_quintiles_for_county(records)
    assert out["quintiles"] == []


def test_destination_failures_flags_reasons_and_totals() -> None:
    records = [
        _tract("2009100100", hospital_reachable=False, population_at_risk=300),
        _tract("2009100200", has_transit_service=False, population_at_risk=200),
        _tract("2009100300"),
        _tract(
            "2009100400",
            hospital_reachable=False,
            has_transit_service=False,
            population_at_risk=500,
        ),
    ]
    out = build_tract_destination_failures_for_county(records)
    geoids = [item["geoid"] for item in out["items"]]
    assert "2009100300" not in geoids
    assert geoids[0] == "2009100400"
    assert set(out["items"][0]["reasons"]) == {"hospital_unreachable", "no_transit_service"}
    assert out["totals_by_type"]["hospital_unreachable"] == 2
    assert out["totals_by_type"]["no_transit_service"] == 2
