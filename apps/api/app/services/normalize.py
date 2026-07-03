"""Stage 2 — deterministic normalization into a single canonical JSON schema (no AI)."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from geoalchemy2.shape import to_shape
from shapely.geometry import LineString, MultiLineString, Point, Polygon, box, mapping
from shapely.geometry import shape as shp_shape
from shapely.ops import linemerge
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import models
from app.services.ingest_source_audit import DEFAULT_ARCGIS_LAYERS
from app.services.pipeline_detail_log import maybe_append_detail
from app.services.pipeline_log import write_pipeline_log

SCHEMA_VERSION = "canonical.v1"

KANSAS_WGS84_BOUNDS = (-102.05, 36.99, -94.59, 40.0)


def _service_bbox(feed_import: models.FeedImport | None) -> Polygon:
    if feed_import and feed_import.bbox is not None:
        g = to_shape(feed_import.bbox)
        if g.geom_type == "Polygon":
            return g
        return g.convex_hull
    return box(*KANSAS_WGS84_BOUNDS)


def _envelope_from_poly(poly: Polygon) -> dict[str, Any]:
    minx, miny, maxx, maxy = poly.bounds
    return {
        "xmin": minx,
        "ymin": miny,
        "xmax": maxx,
        "ymax": maxy,
        "spatialReference": {"wkid": 4326},
    }


def _canonical_record(
    *,
    canonical_id: str,
    feature_class: str,
    source_system: str,
    source_ids: dict[str, str],
    name: str | None,
    geometry: dict[str, Any] | None,
    attributes: dict[str, Any],
) -> dict[str, Any]:
    return {
        "canonical_id": canonical_id,
        "schema_version": SCHEMA_VERSION,
        "feature_class": feature_class,
        "source_system": source_system,
        "source_ids": source_ids,
        "name": name,
        "wgs84_geometry": geometry,
        "attributes": attributes,
    }


def _iter_arcgis_geojson(
    client: httpx.Client,
    layer_url: str,
    *,
    where: str | None,
    envelope: dict[str, Any] | None,
    limit: int,
    trace: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Paged ArcGIS query as GeoJSON features. Optionally fills ``trace`` with timing and sample URL."""
    query_url = layer_url.rstrip("/") + "/query"
    out: list[dict[str, Any]] = []
    offset = 0
    page = min(200, limit)
    t0 = time.perf_counter()
    first_request_url: str | None = None
    pages = 0
    while len(out) < limit:
        params: dict[str, str] = {
            "f": "geojson",
            "where": where or "1=1",
            "outSR": "4326",
            "outFields": "*",
            "returnGeometry": "true",
            "resultRecordCount": str(min(page, limit - len(out))),
            "resultOffset": str(offset),
        }
        if envelope:
            params["geometry"] = json.dumps(envelope)
            params["geometryType"] = "esriGeometryEnvelope"
            params["spatialRel"] = "esriSpatialRelIntersects"
            params["inSR"] = "4326"
        resp = client.get(query_url, params=params, timeout=120)
        resp.raise_for_status()
        if first_request_url is None:
            first_request_url = str(resp.url)
        pages += 1
        data = resp.json()
        feats = data.get("features", [])
        if not feats:
            break
        out.extend(feats)
        if len(feats) < int(params["resultRecordCount"]):
            break
        offset += len(feats)
    clipped = out[:limit]
    elapsed_ms = (time.perf_counter() - t0) * 1000
    if trace is not None:
        trace.clear()
        trace.update(
            {
                "layer_url": layer_url,
                "where": where or "1=1",
                "limit_requested": limit,
                "feature_count_returned": len(clipped),
                "http_roundtrips": pages,
                "duration_ms": round(elapsed_ms, 2),
                "first_request_url": first_request_url,
                "first_feature": clipped[0] if clipped else None,
            }
        )
    return clipped


def _linestring_from_geojson(geom: dict[str, Any]) -> LineString | None:
    g = shp_shape(geom)
    if isinstance(g, LineString):
        return g
    if isinstance(g, MultiLineString):
        merged = linemerge(g)
        if isinstance(merged, LineString):
            return merged
        if hasattr(merged, "geoms"):
            for gg in merged.geoms:  # type: ignore[union-attr]
                if isinstance(gg, LineString):
                    return gg
    return None


@dataclass
class NormalizedBundle:
    gtfs_routes: list[dict[str, Any]] = field(default_factory=list)
    gtfs_stops: list[dict[str, Any]] = field(default_factory=list)
    external_routes: list[dict[str, Any]] = field(default_factory=list)
    pois: list[dict[str, Any]] = field(default_factory=list)
    census_areas: list[dict[str, Any]] = field(default_factory=list)


def run_normalize(
    db: Session,
    *,
    feed_import: models.FeedImport,
    agency_feed: models.Feed,
    settings: Settings,
    data_dir: Path,
) -> NormalizedBundle:
    import_id = feed_import.id
    write_pipeline_log(data_dir, import_id, stage=2, step="start", message="Stage2 normalization begin")
    svc_poly = _service_bbox(feed_import)
    env = _envelope_from_poly(svc_poly)
    bundle = NormalizedBundle()
    feed_id = agency_feed.id
    imp_id = feed_import.id

    # --- GTFS routes (+ shape geometry when available)
    write_pipeline_log(data_dir, import_id, stage=2, step="gtfs_routes", message="extract GTFS routes+shapes")
    rows = db.execute(
        text(
            """
            SELECT DISTINCT ON (r.route_id)
                r.pk AS route_pk,
                r.route_id,
                r.short_name,
                r.long_name,
                r.route_type,
                ST_AsGeoJSON(s.geom)::json AS shape_json
            FROM routes r
            LEFT JOIN trips t
              ON t.feed_id = r.feed_id
             AND t.feed_import_id = r.feed_import_id
             AND t.route_id = r.route_id
            LEFT JOIN shapes s
              ON s.feed_id = t.feed_id
             AND s.feed_import_id = t.feed_import_id
             AND s.shape_id = t.shape_id
             AND s.geom IS NOT NULL
            WHERE r.feed_id = :fid AND r.feed_import_id = :iid
            ORDER BY r.route_id, s.shape_id NULLS LAST
            """
        ),
        {"fid": feed_id, "iid": imp_id},
    ).mappings()

    for row in rows:
        geom = row.get("shape_json")
        gdict = geom if isinstance(geom, dict) and geom.get("type") == "LineString" else None
        bundle.gtfs_routes.append(
            _canonical_record(
                canonical_id=str(uuid.uuid4()),
                feature_class="route",
                source_system="gtfs",
                source_ids={
                    "feed_id": str(feed_id),
                    "route_id": row["route_id"],
                    "route_pk": str(row["route_pk"]),
                },
                name=row.get("long_name") or row.get("short_name"),
                geometry=gdict,
                attributes={
                    "route_type": row.get("route_type"),
                },
            )
        )

    write_pipeline_log(
        data_dir,
        import_id,
        stage=2,
        step="gtfs_routes_done",
        message="GTFS routes normalized",
        count=len(bundle.gtfs_routes),
    )
    maybe_append_detail(
        settings,
        data_dir,
        import_id,
        phase="pipeline",
        stage=2,
        step="gtfs_routes_extract",
        input_data={"sql": "SELECT DISTINCT ON (r.route_id) ... routes+shapes"},
        output_data={
            "canonical_route_count": len(bundle.gtfs_routes),
            "first_canonical": bundle.gtfs_routes[0] if bundle.gtfs_routes else None,
        },
    )

    # --- GTFS stops
    write_pipeline_log(data_dir, import_id, stage=2, step="gtfs_stops", message="extract GTFS stops")
    for srow in db.execute(
        text(
            """
            SELECT pk AS stop_pk, stop_id, name, ST_AsGeoJSON(geom)::json AS g
            FROM stops
            WHERE feed_id = :fid AND feed_import_id = :iid AND geom IS NOT NULL
            """
        ),
        {"fid": feed_id, "iid": imp_id},
    ).mappings():
        gj = srow.get("g")
        bundle.gtfs_stops.append(
            _canonical_record(
                canonical_id=str(uuid.uuid4()),
                feature_class="stop",
                source_system="gtfs",
                source_ids={
                    "feed_id": str(feed_id),
                    "stop_id": srow["stop_id"],
                    "stop_pk": str(srow["stop_pk"]),
                },
                name=srow.get("name"),
                geometry=gj if isinstance(gj, dict) else None,
                attributes={"kind_hint": "transit_stop"},
            )
        )

    write_pipeline_log(
        data_dir,
        import_id,
        stage=2,
        step="gtfs_stops_done",
        message="GTFS stops normalized",
        count=len(bundle.gtfs_stops),
    )
    maybe_append_detail(
        settings,
        data_dir,
        import_id,
        phase="pipeline",
        stage=2,
        step="gtfs_stops_extract",
        input_data={"sql": "SELECT pk AS stop_pk ... FROM stops WHERE geom IS NOT NULL"},
        output_data={
            "canonical_stop_count": len(bundle.gtfs_stops),
            "first_canonical": bundle.gtfs_stops[0] if bundle.gtfs_stops else None,
        },
    )

    if not settings.pipeline_fetch_external:
        write_pipeline_log(
            data_dir,
            import_id,
            stage=2,
            step="skip_external",
            message="PIPELINE_FETCH_EXTERNAL=false",
        )
        write_pipeline_log(
            data_dir,
            import_id,
            stage=2,
            step="complete",
            message="Stage2 complete (no external fetch)",
        )
        maybe_append_detail(
            settings,
            data_dir,
            import_id,
            phase="pipeline",
            stage=2,
            step="stage2_skipped_external",
            output_data={
                "reason": "PIPELINE_FETCH_EXTERNAL=false",
                "bundle_routes": len(bundle.gtfs_routes),
                "bundle_stops": len(bundle.gtfs_stops),
            },
        )
        return bundle

    layers = DEFAULT_ARCGIS_LAYERS
    icba_routes_url = layers[0]["url"]
    icba_stops_url = layers[1]["url"]
    hospital_url = layers[2]["url"]
    school_url = layers[3]["url"]
    ks_hosp = layers[2].get("kansas_attribute_filter")
    ks_school = layers[3].get("kansas_attribute_filter")
    ks_stops = layers[1].get("kansas_attribute_filter")

    with httpx.Client(timeout=120, follow_redirects=True) as client:
        write_pipeline_log(data_dir, import_id, stage=2, step="arcgis_icba_routes", message="fetch ICBA routes")
        tr_routes: dict[str, Any] = {}
        try:
            feats = _iter_arcgis_geojson(
                client,
                icba_routes_url,
                where=None,
                envelope=env,
                limit=400,
                trace=tr_routes,
            )
        except Exception as exc:  # noqa: BLE001
            write_pipeline_log(
                data_dir,
                import_id,
                stage=2,
                step="arcgis_icba_routes_error",
                message=str(exc),
            )
            feats = []
        maybe_append_detail(
            settings,
            data_dir,
            import_id,
            phase="pipeline",
            stage=2,
            step="arcgis_icba_routes_fetch",
            input_data={"service_bbox_envelope_4326": env},
            output_data=tr_routes,
        )

        for feat in feats:
            attr = feat.get("properties") or {}
            gid = str(attr.get("OBJECTID") or attr.get("route_id") or uuid.uuid4())
            geom = feat.get("geometry")
            if not geom:
                continue
            ln = _linestring_from_geojson(geom)
            if ln is None:
                continue
            gj = mapping(ln)
            bundle.external_routes.append(
                _canonical_record(
                    canonical_id=str(uuid.uuid4()),
                    feature_class="route",
                    source_system="arcgis_icba_routes",
                    source_ids={"object_or_route": gid},
                    name=attr.get("route_long_name") or attr.get("route_short_name"),
                    geometry=gj,
                    attributes={k: attr.get(k) for k in ("agency_name", "route_id", "route_type") if attr.get(k)},
                )
            )

        write_pipeline_log(
            data_dir,
            import_id,
            stage=2,
            step="arcgis_icba_routes_done",
            message="ICBA routes normalized",
            count=len(bundle.external_routes),
        )

        write_pipeline_log(data_dir, import_id, stage=2, step="arcgis_pois", message="fetch POI layers")
        # ICBA stops as POI
        tr_stops: dict[str, Any] = {}
        try:
            stop_feats = _iter_arcgis_geojson(
                client,
                icba_stops_url,
                where=ks_stops,
                envelope=env,
                limit=1500,
                trace=tr_stops,
            )
        except Exception as exc:  # noqa: BLE001
            write_pipeline_log(
                data_dir,
                import_id,
                stage=2,
                step="arcgis_stops_error",
                message=str(exc),
            )
            stop_feats = []
        maybe_append_detail(
            settings,
            data_dir,
            import_id,
            phase="pipeline",
            stage=2,
            step="arcgis_icba_stops_fetch",
            input_data={"where": ks_stops, "envelope": env},
            output_data=tr_stops,
        )

        for feat in stop_feats:
            geom = feat.get("geometry")
            if not geom or geom.get("type") != "Point":
                continue
            attr = feat.get("properties") or {}
            bundle.pois.append(
                _canonical_record(
                    canonical_id=str(uuid.uuid4()),
                    feature_class="poi",
                    source_system="arcgis_icba_stops",
                    source_ids={"stop_id": str(attr.get("stop_id", "")), "objectid": str(attr.get("OBJECTID", ""))},
                    name=attr.get("stop_name"),
                    geometry=geom,
                    attributes={"state_usps": attr.get("state_usps"), "agency_name": attr.get("agency_name")},
                )
            )

        for label, url, where in (
            ("hospital_proximity", hospital_url, ks_hosp),
            ("school_emh", school_url, ks_school),
        ):
            tr_poly: dict[str, Any] = {}
            try:
                poly_feats = _iter_arcgis_geojson(
                    client, url, where=where, envelope=env, limit=150, trace=tr_poly
                )
            except Exception as exc:  # noqa: BLE001
                write_pipeline_log(
                    data_dir,
                    import_id,
                    stage=2,
                    step=f"arcgis_{label}_error",
                    message=str(exc),
                )
                continue
            maybe_append_detail(
                settings,
                data_dir,
                import_id,
                phase="pipeline",
                stage=2,
                step=f"arcgis_{label}_fetch",
                input_data={"label": label, "where": where},
                output_data=tr_poly,
            )
            for feat in poly_feats:
                geom = feat.get("geometry")
                if not geom:
                    continue
                poly = shp_shape(geom)
                if poly.geom_type == "MultiPolygon":
                    poly = max(poly.geoms, key=lambda p: p.area)
                if poly.geom_type != "Polygon":
                    continue
                c = poly.centroid
                attr = feat.get("properties") or {}
                bundle.pois.append(
                    _canonical_record(
                        canonical_id=str(uuid.uuid4()),
                        feature_class="poi",
                        source_system=f"arcgis_{label}",
                        source_ids={"objectid": str(attr.get("OBJECTID", ""))},
                        name=label,
                        geometry=mapping(Point(c.x, c.y)),
                        attributes={
                            "source_layer": label,
                            **{k: attr.get(k) for k in ("STATEFP20", "Rural_Score") if attr.get(k) is not None},
                        },
                    )
                )

        write_pipeline_log(
            data_dir,
            import_id,
            stage=2,
            step="arcgis_pois_done",
            message="POI points normalized",
            count=len(bundle.pois),
        )

    # --- Census tracts (from loaded census_geographies + indicators)
    write_pipeline_log(data_dir, import_id, stage=2, step="census_tracts", message="query census_areas sources")
    vintage = settings.census_acs_vintage
    wkt = svc_poly.wkt
    t0_census = time.perf_counter()
    try:
        crow_list = list(
            db.execute(
                text(
                    """
                SELECT DISTINCT ON (cg.geoid)
                       cg.geoid, cg.name, cg.vintage,
                       ST_AsGeoJSON(cg.geom)::json AS gj,
                       ci.source_payload AS indicator_raw
                FROM census_geographies cg
                LEFT JOIN census_indicators ci
                  ON ci.census_geography_id = cg.id AND ci.vintage = cg.vintage
                WHERE cg.geo_type = 'tract' AND cg.state_fips = '20' AND cg.vintage = :vintage
                  AND cg.geom IS NOT NULL
                  AND ST_Intersects(cg.geom, ST_SetSRID(ST_GeomFromText(:wkt), 4326))
                ORDER BY cg.geoid, ci.source NULLS LAST
                LIMIT 800
                """
                ),
                {"vintage": vintage, "wkt": wkt},
            ).mappings()
        )
    except Exception as exc:  # noqa: BLE001
        write_pipeline_log(
            data_dir,
            import_id,
            stage=2,
            step="census_tracts_error",
            message=str(exc),
        )
        crow_list = []
    census_ms = (time.perf_counter() - t0_census) * 1000
    maybe_append_detail(
        settings,
        data_dir,
        import_id,
        phase="pipeline",
        stage=2,
        step="census_tracts_sql",
        input_data={
            "vintage": vintage,
            "state_fips": "20",
            "feed_bbox_wkt_prefix": wkt[:300],
        },
        output_data={
            "row_count": len(crow_list),
            "first_row_keys": list(crow_list[0].keys()) if crow_list else None,
            "first_row_sample": dict(crow_list[0]) if crow_list else None,
        },
        duration_ms=census_ms,
    )

    for crow in crow_list:
        gj = crow.get("gj")
        raw = crow.get("indicator_raw")
        raw_d: dict[str, Any] = raw if isinstance(raw, dict) else {}
        bundle.census_areas.append(
            _canonical_record(
                canonical_id=str(uuid.uuid4()),
                feature_class="census_tract",
                source_system="census_acs",
                source_ids={"geoid": crow["geoid"], "vintage": str(crow["vintage"])},
                name=crow.get("name"),
                geometry=gj if isinstance(gj, dict) else None,
                attributes={
                    "demographics_snapshot": raw_d,
                },
            )
        )

    write_pipeline_log(
        data_dir,
        import_id,
        stage=2,
        step="census_tracts_done",
        message="Census tract polygons normalized",
        count=len(bundle.census_areas),
    )

    write_pipeline_log(
        data_dir,
        import_id,
        stage=2,
        step="complete",
        message="Stage2 complete",
        gtfs_routes=len(bundle.gtfs_routes),
        gtfs_stops=len(bundle.gtfs_stops),
        external_routes=len(bundle.external_routes),
        pois=len(bundle.pois),
        census_areas=len(bundle.census_areas),
    )
    maybe_append_detail(
        settings,
        data_dir,
        import_id,
        phase="pipeline",
        stage=2,
        step="stage2_complete_summary",
        output_data={
            "gtfs_routes": len(bundle.gtfs_routes),
            "gtfs_stops": len(bundle.gtfs_stops),
            "external_routes": len(bundle.external_routes),
            "pois": len(bundle.pois),
            "census_areas": len(bundle.census_areas),
        },
    )
    return bundle
