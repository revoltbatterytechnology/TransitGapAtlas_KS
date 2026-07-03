"""Tests for metric validation helpers."""

from app.services.metric_validation import (
    MAX_PLAUSIBLE_TRAVEL_MINUTES,
    validate_insight_scores,
)


def test_validate_insight_scores_flags_excessive_travel_median() -> None:
    report = validate_insight_scores(
        scores={
            "equity_score": 50.0,
            "frequency_score": 80.0,
            "travel_time_score": 2.0,
            "need_score": 15.0,
            "details": {
                "travel_time": {"median_minutes": 1392.0},
            },
        }
    )
    assert report["ok"] is False
    assert any(i["code"] == "travel_time_median_excessive" for i in report["issues"])


def test_validate_insight_scores_accepts_plausible_scores() -> None:
    report = validate_insight_scores(
        scores={
            "equity_score": 72.0,
            "frequency_score": 68.0,
            "travel_time_score": 55.0,
            "need_score": 18.0,
            "details": {
                "travel_time": {"median_minutes": 45.0},
            },
        },
        county_rollups=[
            {"underserved_share": 0.12},
            {"underserved_share": 0.18},
        ],
    )
    assert report["ok"] is True
    assert report["issues"] == []


def test_max_plausible_travel_constant() -> None:
    assert MAX_PLAUSIBLE_TRAVEL_MINUTES == 300.0
