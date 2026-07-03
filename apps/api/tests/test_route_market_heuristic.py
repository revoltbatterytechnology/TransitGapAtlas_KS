"""Tests for route market heuristic rules (feed-agnostic)."""

from __future__ import annotations

from app.services.route_market_heuristic import heuristic_route_market_segment


def test_heuristic_long_corridor_intercity():
    h = heuristic_route_market_segment(
        distance_km=150.0,
        stop_count=40,
        trip_count=10,
    )
    assert h["segment"] == "intercity"


def test_heuristic_dense_local_intracity():
    h = heuristic_route_market_segment(
        distance_km=10.0,
        stop_count=50,
        trip_count=12,
    )
    assert h["segment"] == "intracity"


def test_heuristic_default_weak_intracity():
    h = heuristic_route_market_segment(
        distance_km=50.0,
        stop_count=30,
        trip_count=5,
    )
    assert h["segment"] == "intracity"
    assert h["confidence"] == 0.35
