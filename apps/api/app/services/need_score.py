"""Composite need score from ACS mobility need + CDC PLACES health burden."""

from __future__ import annotations

DEFAULT_HEALTH_PRIORITY_THRESHOLD = 0.35


def composite_need(
    acs_mobility: float | None,
    health_burden: float | None,
) -> float | None:
    """Average ACS mobility need and PLACES health burden when both exist."""
    if acs_mobility is not None and health_burden is not None:
        return (float(acs_mobility) + float(health_burden)) / 2.0
    if acs_mobility is not None:
        return float(acs_mobility)
    if health_burden is not None:
        return float(health_burden)
    return None


def composite_need_sql(alias_mobility: str, alias_health: str) -> str:
    """SQL expression for composite need from mobility + health column aliases."""
    return f"""CASE
      WHEN {alias_mobility} IS NOT NULL AND {alias_health} IS NOT NULL
        THEN ({alias_mobility} + {alias_health}) / 2.0
      WHEN {alias_mobility} IS NOT NULL THEN {alias_mobility}
      WHEN {alias_health} IS NOT NULL THEN {alias_health}
      ELSE NULL
    END"""
