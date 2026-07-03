"""Tests for the deterministic insight data-prep helpers (no DB required)."""

from app.services import ai_connectivity_recommend
from app.services.corridor_coverage import CorridorCoverageResult, CorridorMeta, CountyCoverage
from app.services.county_scores import CountyRollup
from app.services.insights_data_prep import (
    TOP_N_DEFAULT,
    _composite_score,
    _county_record,
    _equity_score,
    _median,
    _percentile,
    assign_county_performance_ranks,
    build_county_rankings,
    build_destination_failures,
    build_risk_clusters,
    cap_with_aggregate,
)


def _county(**kw) -> CountyRollup:
    base = dict(
        state_fips="20",
        county_fips="20001",
        county_name="Test County",
        population=10_000,
        median_household_income=50_000,
        pct_age_65_plus=0.15,
        pct_below_poverty=0.2,
        pct_population_with_disability=0.12,
        pct_veteran=0.08,
        average_mobility_need=0.4,
        average_health_burden=0.3,
        average_composite_need=0.5,
        underserved_share=0.6,
        gap_count=3,
        population_uncovered=2_000,
        average_gap_score=0.5,
        population_weighted_connectivity=40.0,
    )
    base.update(kw)
    return CountyRollup(**base)


def test_percentile_and_median() -> None:
    assert _percentile([1, 2, 3, 4, 5], 0.75) == 4.0
    assert _percentile([], 0.5) is None
    assert _median([1, 2, 3, 4]) == 2.5
    assert _median([5]) == 5.0


def test_assign_county_performance_ranks_best_is_one() -> None:
    records = [{"fips": "a"}, {"fips": "b"}, {"fips": "c"}]
    assign_county_performance_ranks(records)
    assert records[0]["rank"] == 3
    assert records[1]["rank"] == 2
    assert records[-1]["rank"] == 1


def test_cap_with_aggregate_caps_and_ranks() -> None:
    records = [
        {"population_at_risk": n, "severity_rank": 1} for n in range(TOP_N_DEFAULT + 5)
    ]
    out = cap_with_aggregate(records)
    assert len(out["items"]) == TOP_N_DEFAULT
    assert out["items"][0]["rank"] == 1
    assert out["aggregate"]["tail_count"] == 5
    # tail population summed from the 5 dropped records
    assert out["aggregate"]["tail_population_at_risk"] == sum(range(15, 20))


def test_cap_with_aggregate_tail_extra() -> None:
    records = [{"population_at_risk": 1, "severity_rank": 1, "count": n} for n in range(20)]
    out = cap_with_aggregate(
        records, pop_field="count", tail_extra=lambda tail: {"tail_sum": sum(r["count"] for r in tail)}
    )
    assert out["aggregate"]["tail_sum"] == sum(range(15, 20))


def test_population_weighted_accessibility_equity_equal_tracts() -> None:
    from app.services.kpi_engine import population_weighted_accessibility_equity

    score, details = population_weighted_accessibility_equity(
        [(0.5, 1000), (0.5, 2000), (0.5, 500)]
    )
    assert score == 100.0
    assert details["coefficient_of_variation"] == 0.0


def test_population_weighted_accessibility_equity_high_spread() -> None:
    from app.services.kpi_engine import population_weighted_accessibility_equity

    score, _ = population_weighted_accessibility_equity(
        [(0.1, 1000), (0.9, 1000)]
    )
    assert score is not None
    assert score < 50.0


def test_equity_score_proxy_from_county_rollup() -> None:
    assert _equity_score(_county(underserved_share=0.0, pct_below_poverty=0.0, average_composite_need=0.0)) == 100.0
    assert _equity_score(_county(underserved_share=1.0)) == 50.0


def test_county_record_uses_county_equity_proxy() -> None:
    rec = _county_record(
        _county(underserved_share=0.0, pct_below_poverty=0.0, average_composite_need=0.0),
        {},
        county_equity={"equity_score": 82.5},
    )
    assert rec["equity_score"] == 82.5

    rec_none = _county_record(
        _county(underserved_share=0.0, pct_below_poverty=0.0, average_composite_need=0.0),
        {},
    )
    assert rec_none["equity_score"] is None


def _ranking_record(fips, *, connectivity, need, pop=10_000, at_risk=0, gap=0):
    return {
        "fips": fips,
        "county_name": fips,
        "population": pop,
        "composite_score": 30.0,
        "connectivity_score": connectivity,
        "accessibility_score": 40.0,
        "need_score": need,
        "gap_count": gap,
        "population_at_risk": at_risk,
        "severity_rank": 2,
    }


def test_zero_connectivity_enters_no_transit_cluster_not_normal() -> None:
    records = [
        _ranking_record("20135", connectivity=0.0, need=76.0, at_risk=500),
        _ranking_record("20001", connectivity=55.0, need=30.0),
        _ranking_record("20003", connectivity=60.0, need=25.0),
        _ranking_record("20005", connectivity=48.0, need=40.0),
    ]
    out = build_risk_clusters(
        ranking_records=records, destination_failures={"items": []}
    )
    cluster_ids = {c["cluster_id"] for c in out["items"]}
    assert "no_transit_service" in cluster_ids
    no_transit = next(c for c in out["items"] if c["cluster_id"] == "no_transit_service")
    assert "20135" in no_transit["member_fips"]
    # The zero-connectivity, high-need county is also flagged by the absolute
    # zero_connectivity_high_need cluster.
    assert "zero_connectivity_high_need" in cluster_ids


def test_county_record_uses_accessibility_run_rollup() -> None:
    rec = _county_record(
        _county(population_weighted_connectivity=55.5),
        {"coverage_score": 99.0},
    )
    assert rec["accessibility_score"] == 55.5


def test_county_record_no_gtfs_zeros_frequency_and_accessibility() -> None:
    rec = _county_record(
        _county(population_weighted_connectivity=40.0),
        {},
        operational={"connectivity_score": 0.0, "need_score": 76.0},
        county_equity={"equity_score": 19.2, "has_gtfs": False},
        statewide_frequency_score=25.5,
    )
    assert rec["frequency_score"] == 0.0
    assert rec["accessibility_score"] == 0.0
    assert rec["need_score"] == 76.0
    assert rec["has_gtfs_service"] is False


def test_county_record_prefers_operational_connectivity() -> None:
    rec = _county_record(
        _county(population_weighted_connectivity=40.0),
        {},
        operational={"connectivity_score": 0.0},
    )
    # Operational GTFS connectivity (0) wins over the r5 value (40) as primary.
    assert rec["connectivity_score"] == 0.0
    assert rec["r5_connectivity_score"] == 40.0


def test_build_county_rankings_worst_items_ascending_rank() -> None:
    records = [{"fips": f"20{i:03d}", "composite_score": float(i), "gap_count": 0} for i in range(10)]
    assign_county_performance_ranks(records)
    rankings = build_county_rankings(records)
    worst_ranks = [r["rank"] for r in rankings["worst_items"]]
    assert worst_ranks == sorted(worst_ranks)
    assert rankings["best_items"][0]["rank"] == 1


def test_composite_score_weighted_mean_of_available() -> None:
    # Only connectivity present -> composite equals it.
    assert _composite_score(
        {"connectivity_score": 50.0, "frequency_score": None, "accessibility_score": None,
         "equity_score": None, "need_inverse_score": None}
    ) == 50.0
    assert _composite_score({k: None for k in
        ("connectivity_score", "frequency_score", "accessibility_score", "equity_score", "need_inverse_score")
    }) is None


def test_county_record_shape_and_severity() -> None:
    rec = _county_record(_county(population_uncovered=60_000), {})
    assert rec["fips"] == "20001"
    assert rec["population_at_risk"] == 60_000
    # >=50k population at risk forces at least elevated
    assert rec["severity"] in ("elevated", "critical")
    assert rec["severity_rank"] >= 2
    assert "operational_kpi" not in rec
    assert "tract_rankings" not in rec


def _corridor_with_unreachable(n: int) -> CorridorCoverageResult:
    destinations = [
        {"id": i, "name": f"Dest {i}", "type": "hospital", "lat": 39.0 + i * 0.01, "lon": -95.0}
        for i in range(n)
    ]
    county = CountyCoverage(
        county_fips="20001",
        raw_score=10.0,
        score=10.0,
        reachable_count=0,
        total_count=n,
        reachable_share=0.0,
        by_category={},
        reachable_destinations=[],
        unreachable_destinations=destinations,
        critical_reachable_count=0,
        critical_total_count=0,
        critical_scope_total_count=0,
        critical_score=None,
        critical_by_type={},
        critical_reachable=[],
        critical_unreachable=[],
        critical_unreachable_in_corridor=[],
    )
    return CorridorCoverageResult(
        state_fips="20",
        corridor=CorridorMeta(
            buffer_m=800.0,
            corridor_area_km2=None,
            destinations_in_corridor=0,
            critical_in_corridor=0,
        ),
        planning_score=10.0,
        planning_reachable_count=0,
        planning_total_count=n,
        planning_reachable_share=0.0,
        planning_by_category={},
        planning_reachable=[],
        planning_unreachable=destinations,
        critical_score=None,
        critical_reachable_count=0,
        critical_total_count=0,
        critical_scope_total_count=0,
        critical_by_type={},
        critical_reachable=[],
        critical_unreachable=[],
        critical_unreachable_in_corridor=[],
        by_county=[county],
    )


def test_destination_failures_knn_runs_only_on_capped_items(monkeypatch) -> None:
    seen_point_counts: list[int] = []

    def fake_nearest(db, *, points, feed_import_id):  # noqa: ANN001
        seen_point_counts.append(len(points))
        return {p[0]: (None, None) for p in points}

    monkeypatch.setattr(
        ai_connectivity_recommend, "_nearest_routes_for_points", fake_nearest
    )

    corridor = _corridor_with_unreachable(TOP_N_DEFAULT + 25)
    ranking_records = [
        {"fips": "20001", "county_name": "Test County", "population_at_risk": 5_000}
    ]

    out = build_destination_failures(
        db=None,
        corridor_result=corridor,
        ranking_records=ranking_records,
        feed_import_id=None,
    )

    assert len(out["items"]) == TOP_N_DEFAULT
    assert seen_point_counts == [TOP_N_DEFAULT]


def test_county_record_attaches_operational_and_tract_context() -> None:
    operational = {
        "population": 10_000,
        "jobs_reachable": 1_000,
        "jobs_reachable_share": 0.1,
        "connectivity_score": 44.5,
        "county_stop_coverage": 0.3,
        "county_route_availability": 60.0,
        "median_travel_time_min": 22.0,
        "transit_travel_time_min": 18.0,
        "walking_travel_time_min": 30.0,
    }
    tract_summary = {
        "tract_count": 12,
        "top_tracts": [{"geoid": "20001000100", "connectivity_score": 80.0}],
        "bottom_tracts": [{"geoid": "20001000900", "connectivity_score": 5.0}],
        "median_connectivity": 40.0,
        "min_connectivity": 5.0,
        "max_connectivity": 80.0,
    }
    rec = _county_record(_county(), {}, operational, tract_summary)
    assert rec["operational_kpi"]["jobs_reachable_share"] == 0.1
    assert rec["operational_kpi"]["county_stop_coverage"] == 0.3
    assert rec["tract_rankings"]["top_tracts"][0]["geoid"] == "20001000100"
    assert rec["tract_rankings"]["bottom_tracts"][0]["geoid"] == "20001000900"
    assert rec["tract_summary_stats"]["tract_count"] == 12
