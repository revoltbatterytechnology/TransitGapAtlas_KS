"""Stage 4 — load canonical + enriched data into PostGIS (no AI)."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from geoalchemy2.elements import WKTElement
from shapely.geometry import MultiPolygon, Polygon
from shapely.geometry import shape as shp_shape
from sqlalchemy import delete, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import models
from app.services.pipeline_detail_log import maybe_append_detail
from app.services.pipeline_log import write_pipeline_log
from app.services.normalize import NormalizedBundle


def _strip_for_json(rec: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in rec.items() if k != "semantic"}


def _wkt_point(geom: dict[str, Any] | None) -> str | None:
    if not geom:
        return None
    g = shp_shape(geom)
    if g.geom_type != "Point":
        return None
    return g.wkt


def _wkt_line(geom: dict[str, Any] | None) -> str | None:
    if not geom:
        return None
    g = shp_shape(geom)
    if g.geom_type != "LineString":
        return None
    return g.wkt


def _wkt_multipolygon(geom: dict[str, Any] | None) -> str | None:
    if not geom:
        return None
    g = shp_shape(geom)
    if isinstance(g, Polygon):
        g = MultiPolygon([g])
    if g.geom_type != "MultiPolygon":
        return None
    return g.wkt


def _external_id_from_rec(rec: dict[str, Any]) -> str | None:
    ids = rec.get("source_ids") or {}
    for v in ids.values():
        if v:
            s = str(v)[:240]
            return s
    return None


def run_postgis(
    db: Session,
    *,
    feed_import: models.FeedImport,
    bundle: NormalizedBundle,
    data_dir: Path,
) -> None:
    imp_id = feed_import.id
    settings = get_settings()
    maybe_append_detail(
        settings,
        data_dir,
        imp_id,
        phase="pipeline",
        stage=4,
        step="stage4_begin",
        input_data={
            "bundle_gtfs_routes": len(bundle.gtfs_routes),
            "bundle_gtfs_stops": len(bundle.gtfs_stops),
            "bundle_external_routes": len(bundle.external_routes),
            "bundle_pois": len(bundle.pois),
            "bundle_census_areas": len(bundle.census_areas),
        },
    )
    write_pipeline_log(data_dir, imp_id, stage=4, step="start", message="Stage4 PostGIS load begin")

    write_pipeline_log(data_dir, imp_id, stage=4, step="cleanup", message="delete prior pipeline rows for import")
    db.execute(delete(models.Poi).where(models.Poi.feed_import_id == imp_id))
    db.execute(delete(models.CensusArea).where(models.CensusArea.feed_import_id == imp_id))
    db.execute(delete(models.CanonicalRoute).where(models.CanonicalRoute.feed_import_id == imp_id))
    db.flush()

    write_pipeline_log(data_dir, imp_id, stage=4, step="insert_canonical_routes", message="insert canonical_routes")
    cr_rows = []
    for rec in bundle.external_routes:
        wkt = _wkt_line(rec.get("wgs84_geometry"))
        if not wkt:
            continue
        cr_rows.append(
            {
                "id": uuid.uuid4(),
                "feed_import_id": imp_id,
                "source_system": rec["source_system"],
                "external_id": _external_id_from_rec(rec),
                "geom": WKTElement(wkt, srid=4326),
                "normalized": _strip_for_json(rec),
                "semantic": rec.get("semantic") or {},
            }
        )
    if cr_rows:
        db.bulk_insert_mappings(models.CanonicalRoute, cr_rows)
    write_pipeline_log(
        data_dir,
        imp_id,
        stage=4,
        step="insert_canonical_routes_done",
        message="canonical_routes bulk inserted",
        count=len(cr_rows),
    )

    write_pipeline_log(data_dir, imp_id, stage=4, step="insert_pois", message="insert pois")
    poi_rows = []
    for rec in bundle.pois:
        wkt = _wkt_point(rec.get("wgs84_geometry"))
        if not wkt:
            continue
        poi_rows.append(
            {
                "id": uuid.uuid4(),
                "feed_import_id": imp_id,
                "source_layer": rec["source_system"][:120],
                "external_id": _external_id_from_rec(rec),
                "name": (rec.get("name") or "")[:500] or None,
                "geom": WKTElement(wkt, srid=4326),
                "normalized": _strip_for_json(rec),
                "semantic": rec.get("semantic") or {},
            }
        )
    if poi_rows:
        db.bulk_insert_mappings(models.Poi, poi_rows)
    write_pipeline_log(
        data_dir,
        imp_id,
        stage=4,
        step="insert_pois_done",
        message="pois bulk inserted",
        count=len(poi_rows),
    )

    write_pipeline_log(data_dir, imp_id, stage=4, step="insert_census_areas", message="insert census_areas")
    ca_by_key: dict[tuple[str, int], dict[str, Any]] = {}
    for rec in bundle.census_areas:
        src = rec.get("source_ids") or {}
        try:
            vintage = int(src.get("vintage") or 2022)
        except (TypeError, ValueError):
            vintage = 2022
        geoid = str(src.get("geoid") or "").strip()
        wkt = _wkt_multipolygon(rec.get("wgs84_geometry"))
        if not geoid or not wkt:
            continue
        key = (geoid[:40], vintage)
        ca_by_key[key] = {
            "id": uuid.uuid4(),
            "feed_import_id": imp_id,
            "geoid": key[0],
            "vintage": vintage,
            "name": (rec.get("name") or "")[:400] or None,
            "geom": WKTElement(wkt, srid=4326),
            "normalized": _strip_for_json(rec),
            "semantic": rec.get("semantic") or {},
        }
    ca_rows = list(ca_by_key.values())
    if ca_rows:
        db.bulk_insert_mappings(models.CensusArea, ca_rows)
    write_pipeline_log(
        data_dir,
        imp_id,
        stage=4,
        step="insert_census_areas_done",
        message="census_areas bulk inserted",
        count=len(ca_rows),
    )

    write_pipeline_log(data_dir, imp_id, stage=4, step="update_routes_stops", message="update routes.stops JSONB")
    route_updates = 0
    for rec in bundle.gtfs_routes:
        pk_s = rec.get("source_ids", {}).get("route_pk")
        if not pk_s:
            continue
        try:
            rid = uuid.UUID(str(pk_s))
        except ValueError:
            continue
        db.execute(
            update(models.Route)
            .where(models.Route.pk == rid)
            .values(normalized=_strip_for_json(rec), semantic=rec.get("semantic") or {})
        )
        route_updates += 1

    stop_updates = 0
    for rec in bundle.gtfs_stops:
        pk_s = rec.get("source_ids", {}).get("stop_pk")
        if not pk_s:
            continue
        try:
            sid = uuid.UUID(str(pk_s))
        except ValueError:
            continue
        db.execute(
            update(models.Stop)
            .where(models.Stop.pk == sid)
            .values(normalized=_strip_for_json(rec), semantic=rec.get("semantic") or {})
        )
        stop_updates += 1

    write_pipeline_log(
        data_dir,
        imp_id,
        stage=4,
        step="update_routes_stops_done",
        message="routes and stops JSONB updated",
        routes=route_updates,
        stops=stop_updates,
    )

    write_pipeline_log(
        data_dir,
        imp_id,
        stage=4,
        step="spatial_indexes",
        message="using existing GiST indexes on geometry columns",
    )

    write_pipeline_log(
        data_dir,
        imp_id,
        stage=4,
        step="complete",
        message="Stage4 PostGIS load complete",
    )
    maybe_append_detail(
        settings,
        data_dir,
        imp_id,
        phase="pipeline",
        stage=4,
        step="stage4_complete",
        output_data={"message": "Stage4 finished OK"},
    )
