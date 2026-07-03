"""Global key/value application settings stored in the DB.

Persists user-tunable settings that must outlive a single browser session and
be readable server-side. Currently backs the gap-analysis filters so that the
post-import auto-analysis chain reuses the same weights/buffers the user picked
in the UI (previously these lived only in ``localStorage``).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.db import models

GAP_CONFIG_KEY = "gap_analysis_config"
GAP_SCOPE_KEY = "gap_analysis_scope"

DEFAULT_GAP_CONFIG: dict[str, Any] = {
    "city_label": None,
    "center_lon": None,
    "center_lat": None,
    "radius_m": None,
    "walk_threshold_m": 800,
    "route_corridor_width_m": 600,
    "buffer_meters": 400,
    "demographics_vintage": 2022,
    "weight_population": 0.55,
    "weight_mobility_need": 0.35,
    "weight_distance": None,
}


def get_setting(db: Session, key: str, default: Any | None = None) -> Any | None:
    row = db.get(models.AppSetting, key)
    return row.value if row is not None else default


def set_setting(db: Session, key: str, value: Any) -> Any:
    row = db.get(models.AppSetting, key)
    if row is None:
        db.add(models.AppSetting(key=key, value=value))
    else:
        row.value = value
    db.commit()
    return value


def get_gap_config(db: Session) -> dict[str, Any]:
    """Stored gap-analysis filters merged over defaults (always complete)."""
    stored = get_setting(db, GAP_CONFIG_KEY) or {}
    return {**DEFAULT_GAP_CONFIG, **stored}


def get_gap_scope(db: Session) -> dict[str, Any] | None:
    """Last-saved feed scope for gap runs, or ``None`` for statewide."""
    return get_setting(db, GAP_SCOPE_KEY)
