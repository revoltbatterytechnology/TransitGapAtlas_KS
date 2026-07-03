from __future__ import annotations

from app.services.frequency_metrics import tract_frequency_score


def test_no_stops_is_null() -> None:
    assert tract_frequency_score(departure_count=0, avg_headway_min=12.0) is None


def test_sparse_service_scores_ten() -> None:
    assert tract_frequency_score(departure_count=1, avg_headway_min=None) == 10.0
    assert tract_frequency_score(departure_count=2, avg_headway_min=200.0) == 10.0


def test_regular_service_uses_headway_score() -> None:
    assert tract_frequency_score(departure_count=8, avg_headway_min=10.0) == 100.0
    assert tract_frequency_score(departure_count=8, avg_headway_min=120.0) == 0.0
    assert tract_frequency_score(departure_count=8, avg_headway_min=15.0) == 85.0


def test_regular_service_missing_headway_is_null() -> None:
    assert tract_frequency_score(departure_count=8, avg_headway_min=None) is None
