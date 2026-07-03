"""Regression checks for route distance SQL (no duplicated shape length SUM)."""

from __future__ import annotations

import re

from app.services.route_distances import (
    ROUTE_DISTANCE_CTE,
    ROUTE_SHAPE_LENGTHS_CTE,
)


def _normalise(sql: str) -> str:
    return re.sub(r"\s+", " ", sql).strip().lower()


def test_route_shape_lengths_cte_groups_by_shape_id() -> None:
    cte = _normalise(ROUTE_SHAPE_LENGTHS_CTE)
    assert "group by r.feed_id, r.feed_import_id, r.route_id, s.shape_id, s.geom" in cte
    assert "st_length(s.geom::geography) / 1000.0" in cte
    assert "sum(st_length" not in cte


def test_route_distance_cte_uses_max_not_sum() -> None:
    cte = _normalise(ROUTE_DISTANCE_CTE)
    assert "max(shape_length_km)" in cte
    assert "sum(shape_length_km)" not in cte


def test_energy_module_uses_shared_cte() -> None:
    import inspect

    from app.services import energy

    source = inspect.getsource(energy)
    assert "ROUTE_SHAPE_LENGTHS_CTE" in source
    assert "ROUTE_DISTANCE_CTE" in source
    assert "SUM(ST_Length(s.geom::geography))" not in source
