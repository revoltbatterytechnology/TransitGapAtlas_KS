from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RegionPreset:
    slug: str
    label: str
    description: str
    bbox: tuple[float, float, float, float]
    is_default: bool = False
    is_experimental: bool = False


KANSAS_BBOX: tuple[float, float, float, float] = (-102.05, 36.99, -94.59, 40.0)
USA_BBOX: tuple[float, float, float, float] = (-125.0, 24.0, -66.5, 49.5)

KANSAS_REGION = RegionPreset(
    slug="kansas",
    label="Kansas",
    description="Statewide Kansas bounding box.",
    bbox=KANSAS_BBOX,
    is_default=True,
)

USA_REGION = RegionPreset(
    slug="us-conus",
    label="United States (full)",
    description="Continental US bounding box for national-scope map data.",
    bbox=USA_BBOX,
)

REGION_PRESETS: tuple[RegionPreset, ...] = (KANSAS_REGION, USA_REGION)

DEFAULT_REGION = KANSAS_REGION


def find_region(slug: str) -> RegionPreset | None:
    for preset in REGION_PRESETS:
        if preset.slug == slug:
            return preset
    return None
