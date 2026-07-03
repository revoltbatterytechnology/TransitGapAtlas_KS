"""Accessibility findings helpers — NaN-safe JSON for PostgreSQL."""

from __future__ import annotations

import math
from types import SimpleNamespace

from app.services.accessibility_engine import (
    _OriginRow,
    _build_findings,
    _finite_or_none,
    _sanitize_for_json,
)


def test_finite_or_none_rejects_nan() -> None:
    assert _finite_or_none(float("nan")) is None
    assert _finite_or_none(float("inf")) is None
    assert _finite_or_none(12.5) == 12.5


def test_build_findings_ignores_nan_travel_times() -> None:
    origins = [
        _OriginRow(
            geoid="20001030100",
            geo_type="tract",
            state_fips="20",
            county_fips="20001",
            lon=-95.0,
            lat=39.0,
            population=1000,
        )
    ]
    destinations = [
        SimpleNamespace(
            point_id="job:200010301001",
            lon=-95.1,
            lat=39.1,
            kind="job",
            category="jobs",
            geoid="200010301001",
            jobs_total=100,
            name=None,
        )
    ]
    matrix_rows = [
        SimpleNamespace(from_id="20001030100", to_id="job:200010301001", travel_time_min=float("nan")),
        SimpleNamespace(from_id="20001030100", to_id="job:200010301001", travel_time_min=20.0),
    ]

    findings, summary = _build_findings(
        origins=origins,
        destinations=destinations,
        matrix_rows=matrix_rows,
        cutoff_min=30,
    )

    assert findings[0]["median_travel_time_min"] == 20.0
    assert summary["median_travel_time_min"] == 20.0
    assert not any(
        isinstance(v, float) and not math.isfinite(v)
        for v in _flatten_floats(summary)
    )


def _flatten_floats(value: object) -> list[float]:
    if isinstance(value, float):
        return [value]
    if isinstance(value, dict):
        out: list[float] = []
        for item in value.values():
            out.extend(_flatten_floats(item))
        return out
    if isinstance(value, list):
        out: list[float] = []
        for item in value:
            out.extend(_flatten_floats(item))
        return out
    return []


def test_sanitize_for_json_replaces_nan() -> None:
    payload = {"median_travel_time_min": float("nan"), "nested": [{"x": float("inf")}]}
    cleaned = _sanitize_for_json(payload)
    assert cleaned == {"median_travel_time_min": None, "nested": [{"x": None}]}
