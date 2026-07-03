"""Unit tests for the deterministic core of the frequency pipeline.

The stop->tract->county->state aggregation is SQL-bound and exercised against a
live Postgres in integration runs; these tests pin the headway->score mapping
(:func:`_headway_score`) and the seconds->minutes helper that every level of the
pipeline relies on.
"""

from __future__ import annotations

from app.services.frequency_metrics import _headway_score, _seconds_to_minutes


def test_headway_score_high_frequency_caps_at_100() -> None:
    # <= 10 min headway is best-in-class service.
    assert _headway_score(5.0) == 100.0
    assert _headway_score(10.0) == 100.0


def test_headway_score_low_frequency_floors_at_0() -> None:
    # >= 120 min headway scores zero.
    assert _headway_score(120.0) == 0.0
    assert _headway_score(200.0) == 0.0


def test_headway_score_interpolates_between_breakpoints() -> None:
    # 15 min -> 85, 30 min -> 60; midpoint (22.5) sits halfway between them.
    assert _headway_score(15.0) == 85.0
    assert _headway_score(30.0) == 60.0
    assert _headway_score(22.5) == 72.5


def test_headway_score_monotonic_decreasing() -> None:
    samples = [5, 10, 12, 15, 20, 30, 45, 60, 90, 120]
    scores = [_headway_score(float(h)) for h in samples]
    assert scores == sorted(scores, reverse=True)


def test_headway_score_none_passthrough() -> None:
    assert _headway_score(None) is None


def test_seconds_to_minutes_rounds_and_handles_none() -> None:
    assert _seconds_to_minutes(None) is None
    assert _seconds_to_minutes(600) == 10.0
    assert _seconds_to_minutes(905) == 15.1
