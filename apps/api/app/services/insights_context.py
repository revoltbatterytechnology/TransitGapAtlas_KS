"""Insights pipeline orchestrator.

Resolves scope → ingested destinations → Census → returns a context bundle the
KPI engine can reuse without re-fetching anything. The orchestrator is the one
place that writes the per-run NDJSON log entries describing destination + Census
data, so operators see exactly what each insight run looked at.
"""

from __future__ import annotations

import logging
import math
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from app.config import get_settings
from app.schemas.analyses import InsightConfig, InsightScope, StudyAreaScope
from app.services.analysis_log import RunLogger
from app.services.census_context import (
    compact_probe_summary,
    load_census_rows,
    probe_census_api,
    summarize_census_rows,
)
from app.services.kpi_destinations import resolve_kpi_destinations
from app.services.kpi_engine import HUB_DEFINITION_LABEL, KANSAS_BBOX
from app.services.osm_destinations import CATEGORIES, DestinationFetchResult, sample_destinations
from app.services.state_scope import default_state_fips

logger = logging.getLogger(__name__)

DEG_TO_KM_LAT = 111.0


@dataclass
class InsightsContext:
    bbox: tuple[float, float, float, float]
    osm_result: DestinationFetchResult
    census_rows: list[dict[str, Any]]
    census_summary: dict[str, Any]
    census_probe: dict[str, Any] | None = None
    census_vintage: int = 2022
    notes: dict[str, Any] = field(default_factory=dict)


def _bbox_from_scope(study: StudyAreaScope | None) -> tuple[float, float, float, float]:
    if study is None or not study.is_set():
        return KANSAS_BBOX
    assert study.center_lon is not None
    assert study.center_lat is not None
    assert study.radius_m is not None
    deg_lat = (study.radius_m / 1000.0) / DEG_TO_KM_LAT
    deg_lon = deg_lat / max(math.cos(math.radians(study.center_lat)), 0.01)
    minx = max(KANSAS_BBOX[0] - 2.0, study.center_lon - deg_lon)
    maxx = min(KANSAS_BBOX[2] + 2.0, study.center_lon + deg_lon)
    miny = max(KANSAS_BBOX[1] - 2.0, study.center_lat - deg_lat)
    maxy = min(KANSAS_BBOX[3] + 2.0, study.center_lat + deg_lat)
    return (minx, miny, maxx, maxy)


def build_insights_context(
    db: Session,
    *,
    run_id: uuid.UUID,
    scope: InsightScope,
    config: InsightConfig,
) -> InsightsContext:
    """Resolve bbox, fetch OSM + Census, log each step, return a context bundle."""

    settings = get_settings()
    run_log = RunLogger("insights", run_id, logger)

    bbox = _bbox_from_scope(scope.study_area)
    run_log.info(
        "scope",
        "resolved analysis bbox",
        {
            "bbox": list(bbox),
            "study_area": (
                scope.study_area.model_dump(mode="json")
                if scope.study_area
                else None
            ),
            "feed_ids": (
                [str(f) for f in scope.feed_ids]
                if scope.feed_ids
                else None
            ),
            "feed_import_id": (
                str(scope.feed_import_id) if scope.feed_import_id else None
            ),
            "hub_definition": HUB_DEFINITION_LABEL,
            "reachability_minutes": config.reachability_minutes,
        },
    )

    state_fips = (scope.state_fips or default_state_fips(db)).strip().zfill(2)
    run_log.info(
        "destinations_start",
        "loading KPI destinations from ingested tables (Overpass fallback)",
        {
            "bbox": list(bbox),
            "state_fips": state_fips,
            "population_min": config.regional_city_population_min,
        },
    )
    osm_result = resolve_kpi_destinations(
        db,
        state_fips=state_fips,
        bbox=bbox,
        population_min=config.regional_city_population_min,
    )
    osm_samples = sample_destinations(osm_result, per_category=3)
    run_log.info(
        "destinations",
        f"loaded {sum(osm_result.counts.values())} KPI destinations",
        {
            "bbox": list(bbox),
            "state_fips": state_fips,
            "from_cache": osm_result.from_cache,
            "endpoint": osm_result.endpoint,
            "error": osm_result.error,
            "population_min": osm_result.population_min,
            "counts": {c: osm_result.counts.get(c, 0) for c in CATEGORIES},
            "samples": osm_samples,
        },
    )

    vintage = settings.census_acs_vintage
    run_log.info(
        "census_postgis_start",
        "loading census tracts from PostGIS",
        {"bbox": list(bbox), "vintage": vintage},
    )
    census_rows = load_census_rows(db, bbox=bbox, vintage=vintage)
    census_summary = summarize_census_rows(census_rows)
    run_log.info(
        "census_postgis",
        f"loaded {census_summary['tract_count']} census tracts from PostGIS",
        {
            "vintage": vintage,
            **census_summary,
        },
    )

    probe_summary: dict[str, Any] | None = None
    if config.fetch_census_api_probe:
        run_log.info(
            "census_api_start",
            "running ACS5 diagnostic probe",
            {"vintage": vintage},
        )
        probe_payload = probe_census_api(vintage=vintage)
        probe_summary = compact_probe_summary(probe_payload)
        if probe_summary.get("error"):
            run_log.warn(
                "census_api",
                "ACS5 diagnostic probe failed",
                probe_summary,
            )
        else:
            run_log.info(
                "census_api",
                f"ACS5 diagnostic probe returned {probe_summary.get('data_row_count')} rows",
                probe_summary,
            )

    return InsightsContext(
        bbox=bbox,
        osm_result=osm_result,
        census_rows=census_rows,
        census_summary=census_summary,
        census_probe=probe_summary,
        census_vintage=vintage,
    )
