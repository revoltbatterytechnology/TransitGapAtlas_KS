"""Small geometry helpers shared across services."""

from __future__ import annotations

import json
from typing import Any

from shapely.geometry import MultiPoint, Polygon


def shape_bbox_polygon(points) -> Polygon | None:
    if not points:
        return None
    multi = MultiPoint(points)
    minx, miny, maxx, maxy = multi.bounds
    if minx == maxx or miny == maxy:
        eps = 1e-6
        return Polygon(
            [
                (minx - eps, miny - eps),
                (maxx + eps, miny - eps),
                (maxx + eps, maxy + eps),
                (minx - eps, maxy + eps),
                (minx - eps, miny - eps),
            ]
        )
    return Polygon([(minx, miny), (maxx, miny), (maxx, maxy), (minx, maxy), (minx, miny)])


def feature_from_geojson(geojson_str: str | None, properties: dict[str, Any]) -> dict[str, Any]:
    if not geojson_str:
        return {"type": "Feature", "geometry": None, "properties": properties}
    return {
        "type": "Feature",
        "geometry": json.loads(geojson_str),
        "properties": properties,
    }


def parse_bbox_param(value: str | None) -> tuple[float, float, float, float] | None:
    if not value:
        return None
    parts = [float(p) for p in value.split(",")]
    if len(parts) != 4:
        raise ValueError("bbox must be minLon,minLat,maxLon,maxLat")
    return parts[0], parts[1], parts[2], parts[3]
