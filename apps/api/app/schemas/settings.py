"""Schemas for user-tunable app settings (gap-analysis filters)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class GapAnalysisConfig(BaseModel):
    """Saved gap-analysis filters. Mirrors the web client GapAnalysisConfig."""

    city_label: str | None = None
    center_lon: float | None = None
    center_lat: float | None = None
    radius_m: float | None = None
    walk_threshold_m: float = 800
    route_corridor_width_m: float = 600
    buffer_meters: float = 400
    demographics_vintage: int = 2022
    weight_population: float = 0.55
    weight_mobility_need: float = 0.35
    weight_distance: float | None = None


class GapAnalysisScope(BaseModel):
    kind: Literal["feed_id", "feed_import_id"]
    value: str


class GapAnalysisScopeUpdate(BaseModel):
    scope: GapAnalysisScope | None = None
