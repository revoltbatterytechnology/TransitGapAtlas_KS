"""Stage 3 — deterministic semantic enrichment (labels/enums on canonical records)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from app.config import Settings
from app.db import models
from app.services.pipeline_detail_log import maybe_append_detail
from app.services.pipeline_log import write_pipeline_log
from app.services.normalize import NormalizedBundle

DestinationKind = Literal[
    "hospital",
    "university",
    "government_center",
    "regional_city",
    "intercity_stop",
    "school",
    "other",
]
RouteServiceClass = Literal["local", "intercity", "commuter", "unknown"]


def _deterministic_poi(rec: dict[str, Any]) -> dict[str, Any]:
    src = rec.get("source_system", "")
    attrs = rec.get("attributes") or {}
    layer = str(attrs.get("source_layer") or "")
    kind: DestinationKind = "other"
    if "icba_stops" in src or "intercity" in src.lower():
        kind = "intercity_stop"
    elif "hospital" in src or "hospital" in layer:
        kind = "hospital"
    elif "school" in src or "school" in layer:
        kind = "school"
    return {
        "destination_kind": kind,
        "route_service_class": None,
        "harmonized_label": rec.get("name"),
    }


def _deterministic_route(rec: dict[str, Any]) -> dict[str, Any]:
    """GTFS route market class is unknown here — use per-route AI/heuristics on ``Route.semantic``."""
    src = rec.get("source_system", "")
    rclass: RouteServiceClass = "unknown"
    if src == "arcgis_icba_routes":
        rclass = "intercity"
    return {"destination_kind": None, "route_service_class": rclass, "harmonized_label": rec.get("name")}


def _deterministic_census(rec: dict[str, Any]) -> dict[str, Any]:
    return {
        "destination_kind": "other",
        "route_service_class": None,
        "harmonized_label": rec.get("name") or rec.get("source_ids", {}).get("geoid"),
    }


def _apply_enrichment_map(bundle: NormalizedBundle, by_id: dict[str, dict[str, Any]]) -> None:
    for coll in (
        bundle.gtfs_routes,
        bundle.gtfs_stops,
        bundle.external_routes,
        bundle.pois,
        bundle.census_areas,
    ):
        for rec in coll:
            cid = rec["canonical_id"]
            if cid in by_id:
                rec["semantic"] = by_id[cid]


def run_semantic(
    *,
    feed_import: models.FeedImport,
    agency_feed: models.Feed,
    bundle: NormalizedBundle,
    settings: Settings,
    data_dir: Path,
) -> None:
    import_id = feed_import.id
    write_pipeline_log(data_dir, import_id, stage=3, step="start", message="Stage3 semantic begin")

    all_records: list[dict[str, Any]] = []
    all_records.extend(bundle.pois)
    all_records.extend(bundle.census_areas)
    all_records.extend(bundle.gtfs_stops)
    all_records.extend(bundle.gtfs_routes)
    all_records.extend(bundle.external_routes)

    write_pipeline_log(
        data_dir,
        import_id,
        stage=3,
        step="deterministic_semantic",
        message="rule-based enrichment only",
        record_count=len(all_records),
    )

    if all_records:
        maybe_append_detail(
            settings,
            data_dir,
            import_id,
            phase="pipeline",
            stage=3,
            step="semantic_sample",
            output_data={"first_record": all_records[0]},
        )

    by_id: dict[str, dict[str, Any]] = {}
    for rec in all_records:
        cid = rec["canonical_id"]
        fc = rec["feature_class"]
        if fc == "poi":
            by_id[cid] = _deterministic_poi(rec)
        elif fc == "stop":
            by_id[cid] = {
                "destination_kind": "other",
                "route_service_class": None,
                "harmonized_label": rec.get("name"),
            }
        elif fc == "route":
            by_id[cid] = _deterministic_route(rec)
        elif fc == "census_tract":
            by_id[cid] = _deterministic_census(rec)
        else:
            by_id[cid] = {
                "destination_kind": "other",
                "route_service_class": "unknown",
                "harmonized_label": rec.get("name"),
            }

    _apply_enrichment_map(bundle, by_id)

    write_pipeline_log(
        data_dir,
        import_id,
        stage=3,
        step="complete",
        message="Stage3 semantic complete",
        enriched=len(by_id),
    )
