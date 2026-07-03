from __future__ import annotations

from app.services.county_equity import equity_disparity


def test_equal_access_is_fully_equitable() -> None:
    rows = [
        (80.0, 50.0, 100.0),
        (70.0, 50.0, 100.0),
        (30.0, 50.0, 100.0),
        (20.0, 50.0, 100.0),
    ]
    score, details = equity_disparity(rows)
    assert score == 100.0
    assert details["high_need_access"] == 50.0
    assert details["low_need_access"] == 50.0


def test_disparity_lowers_score() -> None:
    rows = [
        (80.0, 20.0, 100.0),
        (70.0, 20.0, 100.0),
        (30.0, 80.0, 100.0),
        (20.0, 80.0, 100.0),
    ]
    score, _ = equity_disparity(rows)
    assert score == round(100.0 * (1.0 - 60.0 / 80.0), 1)


def test_population_weighting() -> None:
    rows = [
        (90.0, 10.0, 900.0),
        (80.0, 90.0, 100.0),
        (20.0, 50.0, 500.0),
        (10.0, 50.0, 500.0),
    ]
    score, details = equity_disparity(rows)
    assert details["high_need_access"] == 18.0
    assert details["low_need_access"] == 50.0
    assert score == round(100.0 * (1.0 - 32.0 / 50.0), 1)


def test_single_tract_county_is_fully_equitable() -> None:
    score, details = equity_disparity([(50.0, 0.0, 100.0)])
    assert score == 100.0
    assert details["reason"] == "single tract; no within-county disparity"


def test_single_tract_no_gtfs_divides_equity_by_five() -> None:
    score, details = equity_disparity([(50.0, 0.0, 100.0)], has_gtfs=False)
    assert score == 20.0
    assert details["has_gtfs"] is False


def test_insufficient_tracts_is_null() -> None:
    score, details = equity_disparity([])
    assert score is None
    assert details["reason"] == "insufficient tracts"


def test_zero_access_uses_floor_denominator() -> None:
    rows = [
        (80.0, 0.0, 100.0),
        (70.0, 0.0, 100.0),
        (30.0, 0.0, 100.0),
        (20.0, 0.0, 100.0),
    ]
    score, _ = equity_disparity(rows)
    assert score == 100.0


def test_no_gtfs_divides_equity_by_five() -> None:
    rows = [
        (80.0, 50.0, 100.0),
        (70.0, 50.0, 100.0),
        (30.0, 50.0, 100.0),
        (20.0, 50.0, 100.0),
    ]
    full, _ = equity_disparity(rows, has_gtfs=True)
    discounted, details = equity_disparity(rows, has_gtfs=False)
    assert full == 100.0
    assert discounted == round(full / 5.0, 1)
    assert details["has_gtfs"] is False
    assert "/ 5 (no GTFS)" in details["formula"]


def test_null_access_treated_as_zero_in_equity() -> None:
    with_access = [
        (80.0, 50.0, 100.0),
        (70.0, 50.0, 100.0),
        (30.0, 50.0, 100.0),
        (20.0, 50.0, 100.0),
    ]
    with_null_as_zero = [
        (80.0, 50.0, 100.0),
        (70.0, 50.0, 100.0),
        (30.0, 0.0, 100.0),
        (20.0, 0.0, 100.0),
    ]
    full, _ = equity_disparity(with_access)
    lowered, details = equity_disparity(with_null_as_zero)
    assert full == 100.0
    assert lowered is not None
    assert lowered < full
    assert details["low_need_access"] == 0.0


def test_aggregate_equity_scores_population_weighted() -> None:
    from app.services.county_equity import aggregate_equity_scores

    assert aggregate_equity_scores([(20.0, 100.0), (40.0, 300.0)]) == 35.0


def test_tract_final_equity_no_gtfs_uses_discounted_state() -> None:
    from app.services.county_equity import tract_final_equity
    from app.services.insight_geo_scope import _no_transit_equity_divisor

    geoid = "20135000100"
    divisor = _no_transit_equity_divisor(geoid)
    equity = tract_final_equity(
        geoid=geoid,
        has_gtfs=False,
        county_equity=90.0,
        county_has_gtfs=True,
        state_equity=50.0,
    )
    assert equity == round(50.0 / divisor, 1)
