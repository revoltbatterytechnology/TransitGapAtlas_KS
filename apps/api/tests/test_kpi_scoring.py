"""Tests for relative KPI scoring helpers."""

import math

import pytest

from app.services.kpi_engine import (
    _need_score,
    _travel_time_score,
    _weighted_gap_equity,
    accessibility_score_from_mean_km,
    percentile_rank,
)


def test_percentile_rank_median_of_uniform() -> None:
    samples = [1.0, 2.0, 3.0, 4.0, 5.0]
    assert percentile_rank(3.0, samples) == 0.5


def test_percentile_rank_below_all() -> None:
    assert percentile_rank(0.0, [1.0, 2.0, 3.0]) == 0.0


def test_percentile_rank_empty() -> None:
    assert percentile_rank(1.0, []) is None


def test_accessibility_log_decay_at_zero() -> None:
    assert accessibility_score_from_mean_km(0.0) == 100.0


def test_accessibility_log_decay_decreases_with_distance() -> None:
    s0 = accessibility_score_from_mean_km(0.0)
    s10 = accessibility_score_from_mean_km(10.0)
    s50 = accessibility_score_from_mean_km(50.0)
    assert s0 > s10 > s50
    assert abs(s10 - 100.0 / (1.0 + math.log(11.0))) < 1e-9


# ---------------------------------------------------------------------------
# _weighted_gap_equity
# ---------------------------------------------------------------------------


def test_equity_gap_no_disparity() -> None:
    pairs = [(0.1, 0.5, 100), (0.4, 0.5, 200), (0.7, 0.5, 150), (0.9, 0.5, 120)]
    score, details = _weighted_gap_equity(pairs)
    assert score == pytest.approx(100.0, abs=0.1)
    assert details["gap"] == pytest.approx(0.0, abs=0.01)


def test_equity_gap_severe_disparity() -> None:
    pairs = [(0.1, 0.9, 100), (0.4, 0.7, 100), (0.6, 0.3, 100), (0.9, 0.1, 100)]
    score, details = _weighted_gap_equity(pairs)
    assert score == pytest.approx(100.0 * (1.0 - details["gap"]), abs=0.01)
    assert details["low_need_access"] > details["high_need_access"]
    assert score < 50.0


def test_equity_gap_perfect_disparity() -> None:
    pairs = [(0.1, 1.0, 100), (0.2, 1.0, 100), (0.8, 0.0, 100), (0.9, 0.0, 100)]
    score, details = _weighted_gap_equity(pairs)
    assert score == pytest.approx(0.0, abs=0.01)
    assert details["gap"] == pytest.approx(1.0, abs=0.01)


def test_equity_gap_too_few_samples() -> None:
    score, details = _weighted_gap_equity([(0.1, 0.5, 100), (0.9, 0.3, 100)])
    assert score is None
    assert "reason" in details


def test_equity_gap_details_keys() -> None:
    pairs = [(0.1, 0.8, 200), (0.3, 0.6, 300), (0.7, 0.4, 200), (0.9, 0.2, 100)]
    _, details = _weighted_gap_equity(pairs)
    for key in ("n_tracts", "n_low_tracts", "n_high_tracts", "low_need_access", "high_need_access", "gap", "median_need_threshold"):
        assert key in details


def test_equity_gap_population_weighting() -> None:
    pairs = [
        (0.1, 0.9, 1000),
        (0.2, 0.1, 1),
        (0.8, 0.9, 1),
        (0.9, 0.1, 1000),
    ]
    score, details = _weighted_gap_equity(pairs)
    assert details["low_need_access"] == pytest.approx(0.9, abs=0.05)
    assert details["high_need_access"] == pytest.approx(0.1, abs=0.05)


# ---------------------------------------------------------------------------
# _travel_time_score (new % of tracts meeting budget formula)
# ---------------------------------------------------------------------------


def test_travel_time_all_meet_budget() -> None:
    times = [10.0, 20.0, 30.0, 40.0]
    score, details = _travel_time_score(times, budget_minutes=90)
    assert score == pytest.approx(100.0)
    assert details["tracts_meeting_budget"] == 4
    assert details["meets_budget"] is True


def test_travel_time_none_meet_budget() -> None:
    times = [100.0, 110.0, 120.0, 130.0]
    score, details = _travel_time_score(times, budget_minutes=90)
    assert score == pytest.approx(0.0)
    assert details["tracts_meeting_budget"] == 0
    assert details["meets_budget"] is False


def test_travel_time_partial_meet_budget() -> None:
    times = [40.0, 60.0, 95.0, 120.0]
    score, details = _travel_time_score(times, budget_minutes=90)
    assert score == pytest.approx(50.0)
    assert details["tracts_meeting_budget"] == 2


def test_travel_time_median_reported() -> None:
    times = [30.0, 50.0, 70.0, 90.0]
    _, details = _travel_time_score(times, budget_minutes=80)
    assert details["actual_median_minutes"] == pytest.approx(60.0, abs=0.01)


def test_travel_time_empty() -> None:
    score, details = _travel_time_score([], budget_minutes=90)
    assert score is None
    assert details["samples"] == 0


# ---------------------------------------------------------------------------
# _need_score with access_deficit
# ---------------------------------------------------------------------------


def _make_census_rows(need_scores: list[float], populations: list[int]) -> list[dict]:
    return [
        {"composite_need_score": n, "population": p}
        for n, p in zip(need_scores, populations)
    ]


def test_need_score_no_deficit() -> None:
    rows = _make_census_rows([0.5, 0.5], [100, 100])
    score, details = _need_score(rows)
    assert score == pytest.approx(50.0, abs=0.1)
    assert "access_deficit" not in details


def test_need_score_with_deficit_high_access() -> None:
    rows = _make_census_rows([0.5, 0.5], [100, 100])
    score_no_deficit, _ = _need_score(rows)
    score_with_low_deficit, details = _need_score(rows, access_deficit=0.0)
    assert details["access_deficit"] == pytest.approx(0.0)
    assert score_with_low_deficit == pytest.approx(0.7 * 0.5 * 100.0, abs=0.1)


def test_need_score_with_deficit_poor_access() -> None:
    rows = _make_census_rows([0.4, 0.4], [100, 100])
    score, details = _need_score(rows, access_deficit=1.0)
    assert score == pytest.approx((0.7 * 0.4 + 0.3 * 1.0) * 100.0, abs=0.1)
    assert details["formula"] == "0.7*socioeconomic_need+0.3*access_deficit"


def test_need_score_deficit_raises_score() -> None:
    rows = _make_census_rows([0.5, 0.5], [100, 100])
    score_baseline, _ = _need_score(rows)
    score_high_deficit, _ = _need_score(rows, access_deficit=0.9)
    assert score_high_deficit > score_baseline


def test_need_score_empty() -> None:
    from app.services.geo_kpi_profile import DEFAULT_NEED_SCORE

    score, details = _need_score([])
    assert score == DEFAULT_NEED_SCORE
    assert details["samples"] == 0
    assert details["defaulted"] is True


def test_need_score_deficit_only() -> None:
    score, details = _need_score([], access_deficit=0.5)
    assert score == pytest.approx(15.0)
    assert details["samples"] == 0
    assert details["access_deficit"] == pytest.approx(0.5)
