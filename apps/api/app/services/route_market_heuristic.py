"""Deterministic intracity/intercity hints for GTFS routes (no DB / HTTP deps)."""

from __future__ import annotations

from typing import Any


def heuristic_route_market_segment(
    *,
    distance_km: float,
    stop_count: int,
    trip_count: int,
) -> dict[str, Any]:
    """Rule-based fallback when OpenAI is unavailable or fails (feed-agnostic; route geometry only)."""
    src = "heuristic"
    dist = float(distance_km or 0.0)
    stops = int(stop_count or 0)
    trips = int(trip_count or 0)

    if dist >= 120 and stops <= 80:
        return {
            "segment": "intercity",
            "confidence": 0.42,
            "source": src,
            "rationale": "long corridor distance with relatively few distinct stops",
        }
    if dist <= 35 and stops >= 40 and trips >= 5:
        return {
            "segment": "intracity",
            "confidence": 0.44,
            "source": src,
            "rationale": "short mileage with dense stop pattern typical of local fixed routes",
        }
    return {
        "segment": "intracity",
        "confidence": 0.35,
        "source": src,
        "rationale": "weak default — classify per route via AI or richer signals when available",
    }
