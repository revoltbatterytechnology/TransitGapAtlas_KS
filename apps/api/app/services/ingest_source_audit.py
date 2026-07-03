"""Log structured snapshots of external and GTFS data during feed import.

Writes newline-delimited JSON to ``{DATA_DIR}/logs/ingest_sources.ndjson`` so
operators can inspect what was received from each source (columns, counts,
sample rows, API envelopes) without spelunking application logs.
"""

from __future__ import annotations

import contextlib
import json
import os
import uuid
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from shapely.geometry.base import BaseGeometry

from app.config import Settings

GTFS_TEXT_FILES = (
    "agency.txt",
    "feed_info.txt",
    "routes.txt",
    "stops.txt",
    "trips.txt",
    "stop_times.txt",
    "shapes.txt",
    "calendar.txt",
    "calendar_dates.txt",
    "fare_attributes.txt",
    "frequencies.txt",
)

REFERENCE_CATALOG = {
    "source": "reference_catalog",
    "note": "Curated links for GTFS discovery and context (not fetched automatically).",
    "links": {
        "detours_fta_gtfs_directory": "https://detours.co/gtfs",
        "intercity_bus_gtfs_paper": "https://findingspress.org/article/159284-a-gtfs-based-dataset-for-the-us-intercity-bus-network",
        "intercity_bus_gtfs_github": "https://github.com/UTEL-UIUC/intercity-bus-gtfs",
        "census_developers": "https://www.census.gov/data/developers/about.html",
        "natlab_fastsim_repo": "https://github.com/NatLabRockies/fastsim",
    },
}

DEFAULT_ARCGIS_LAYERS: list[dict[str, str]] = [
    {
        "key": "bts_ntad_icba_routes",
        "description": "BTS Intercity Bus Atlas routes (GTFS-derived alignments).",
        "url": (
            "https://services.arcgis.com/xOi1kZaI0eWDREZv/arcgis/rest/services/"
            "NTAD_Intercity_Bus_Atlas_Routes/FeatureServer/0"
        ),
        "kansas_attribute_filter": None,
    },
    {
        "key": "bts_ntad_icba_stops",
        "description": "BTS Intercity Bus Atlas stops (critical intercity stop inventory).",
        "url": (
            "https://services.arcgis.com/xOi1kZaI0eWDREZv/arcgis/rest/services/"
            "NTAD_Intercity_Bus_Atlas_Stops/FeatureServer/0"
        ),
        "kansas_attribute_filter": "state_usps = 'KS'",
    },
    {
        "key": "proximity_hospital_national",
        "description": "USDOT hospital proximity block groups (polygon).",
        "url": (
            "https://services.arcgis.com/xOi1kZaI0eWDREZv/arcgis/rest/services/"
            "Proximity_Hospital_National/FeatureServer/0"
        ),
        "kansas_attribute_filter": "STATEFP20 = '20'",
    },
    {
        "key": "school_emh_blocks",
        "description": "USDOT elementary/middle/high school block aggregates.",
        "url": (
            "https://services.arcgis.com/xOi1kZaI0eWDREZv/arcgis/rest/services/"
            "School_EMH_Blocks/FeatureServer/0"
        ),
        "kansas_attribute_filter": "STATEFP20 = '20'",
    },
]

# ACS 5-year: journey to work / means of transportation (tract, Kansas).
# B08301_010E is a parent roll-up; we request tract-level bus / walked / WFH.
ACS_TRANSIT_VARIABLES: dict[str, str] = {
    "NAME": "tract_name",
    "B08301_001E": "workers_total",
    "B08301_011E": "commute_bus",
    "B08301_019E": "walked",
    "B08301_021E": "worked_from_home",
}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def append_ingest_log(log_path: Path, record: dict[str, Any]) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"received_at": _now_iso(), **record}
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, default=str) + "\n")


def describe_gtfs_zip(zf: zipfile.ZipFile) -> dict[str, Any]:
    names = sorted(zf.namelist())
    tables: dict[str, Any] = {}
    for fname in names:
        fname_lower = fname.lower()
        if not fname_lower.endswith(".txt"):
            continue
        try:
            raw = zf.read(fname).decode("utf-8-sig", errors="replace")
        except KeyError:
            continue
        lines = raw.splitlines()
        if not lines:
            tables[fname] = {"columns": [], "row_count": 0, "sample_row": None}
            continue
        header = lines[0].split(",")
        row_count = max(len(lines) - 1, 0)
        sample = None
        if len(lines) > 1:
            sample = lines[1][:500]
        tables[fname] = {
            "columns": header,
            "row_count": row_count,
            "sample_row_truncated": sample,
        }
    return {
        "source": "gtfs_zip",
        "structure": {
            "archive_files": names,
            "parsed_tables": tables,
            "expected_core_files": [f for f in GTFS_TEXT_FILES if f in names or f.lower() in (n.lower() for n in names)],
        },
    }


def _envelope_from_geom(bbox_geom: BaseGeometry | None) -> dict[str, Any] | None:
    if bbox_geom is None:
        return None
    minx, miny, maxx, maxy = bbox_geom.bounds
    return {
        "xmin": minx,
        "ymin": miny,
        "xmax": maxx,
        "ymax": maxy,
        "spatialReference": {"wkid": 4326},
    }


def audit_arcgis_layer(
    client: httpx.Client,
    *,
    layer_key: str,
    layer_url: str,
    description: str,
    bbox_geom: BaseGeometry | None,
    kansas_sql: str | None,
) -> dict[str, Any]:
    """Return metadata + counts + trimmed sample features."""
    meta_resp = client.get(layer_url, params={"f": "json"}, timeout=120)
    meta_resp.raise_for_status()
    layer_meta = meta_resp.json()
    if "error" in layer_meta:
        return {
            "source": "arcgis_feature_layer",
            "layer_key": layer_key,
            "description": description,
            "layer_url": layer_url,
            "error": layer_meta["error"],
        }

    fields_summary = [
        {"name": f.get("name"), "type": f.get("type"), "alias": f.get("alias")}
        for f in layer_meta.get("fields", [])
        if isinstance(f, dict)
    ]
    geometry_type = layer_meta.get("geometryType")

    query_url = layer_url.rstrip("/") + "/query"
    base_params: dict[str, Any] = {
        "f": "json",
        "outFields": "*",
        "returnGeometry": "false",
        "outSR": "4326",
    }

    envelope = _envelope_from_geom(bbox_geom)
    spatial_params: dict[str, Any] = {}
    if envelope is not None:
        spatial_params = {
            "geometry": json.dumps(envelope),
            "geometryType": "esriGeometryEnvelope",
            "spatialRel": "esriSpatialRelIntersects",
            "inSR": "4326",
        }

    where = "1=1"
    if kansas_sql:
        where = f"({kansas_sql})"

    # Count — prefer spatial filter when we have a feed bbox; otherwise attribute-only.
    count_params = {**base_params, **spatial_params, "where": where, "returnCountOnly": "true"}
    count_resp = client.get(query_url, params=count_params, timeout=120)
    count_resp.raise_for_status()
    count_json = count_resp.json()
    count = count_json.get("count")
    if count is None and "error" in count_json:
        # Retry without spatial filter but keep Kansas WHERE if provided.
        count_params = {**base_params, "where": where, "returnCountOnly": "true"}
        count_resp = client.get(query_url, params=count_params, timeout=120)
        count_resp.raise_for_status()
        count_json = count_resp.json()
        count = count_json.get("count")
        spatial_params = {}

    sample_params = {
        **base_params,
        **spatial_params,
        "where": where,
        "resultRecordCount": 3,
        "resultOffset": 0,
    }
    sample_resp = client.get(query_url, params=sample_params, timeout=120)
    sample_resp.raise_for_status()
    sample_json = sample_resp.json()
    features = sample_json.get("features", [])

    return {
        "source": "arcgis_feature_layer",
        "layer_key": layer_key,
        "description": description,
        "layer_url": layer_url,
        "structure": {
            "service_layer_name": layer_meta.get("name"),
            "geometry_type": geometry_type,
            "field_count": len(fields_summary),
            "fields": fields_summary,
            "query_where_used": where,
            "spatial_filter_envelope_4326": envelope,
        },
        "query_stats": {"matched_features_approx": count},
        "sample_feature_attributes": [
            feat.get("attributes", {}) for feat in features if isinstance(feat, dict)
        ],
    }


def audit_census_acs_kansas_commute(
    client: httpx.Client, *, vintage: int, api_key: str | None
) -> dict[str, Any]:
    variables = ",".join(ACS_TRANSIT_VARIABLES.keys())
    base = f"https://api.census.gov/data/{vintage}/acs/acs5"
    params: dict[str, str] = {
        "get": variables,
        "for": "tract:*",
        "in": "state:20",
    }
    if api_key:
        params["key"] = api_key
    resp = client.get(base, params=params, timeout=120)
    resp.raise_for_status()
    safe_params = {k: ("***REDACTED***" if k == "key" else v) for k, v in params.items()}
    body = resp.json()
    if not isinstance(body, list) or len(body) < 2:
        return {
            "source": "census_acs5",
            "vintage": vintage,
            "error": "unexpected_response_shape",
            "raw_type": type(body).__name__,
        }
    header, *rows = body
    sample = []
    for row in rows[:3]:
        sample.append(dict(zip(header, row, strict=True)))
    sums = {code: 0 for code in ACS_TRANSIT_VARIABLES if code != "NAME"}
    for row in rows:
        rowd = dict(zip(header, row, strict=True))
        for code in sums:
            raw = rowd.get(code)
            if raw in (None, "", "-", "null"):
                continue
            with contextlib.suppress(TypeError, ValueError):
                sums[code] += int(float(raw))
    return {
        "source": "census_acs5",
        "dataset": "acs/acs5",
        "vintage": vintage,
        "geography": "census tract",
        "state_fips": "20",
        "variables_requested": list(ACS_TRANSIT_VARIABLES.keys()),
        "variable_labels": ACS_TRANSIT_VARIABLES,
        "request": {"url": base, "params": safe_params},
        "response_structure": {
            "format": "json_array_of_arrays",
            "header": header,
            "data_row_count": len(rows),
            "column_count": len(header),
        },
        "kansas_statewide_aggregates_truncated": {
            ACS_TRANSIT_VARIABLES[code]: val for code, val in sums.items()
        },
        "sample_rows_trimmed": sample,
    }


def resolve_arcgis_layers(settings: Settings) -> list[dict[str, str]]:
    raw = os.environ.get("INGEST_ARCGIS_LAYERS_JSON", "").strip()
    if raw:
        parsed = json.loads(raw)
        if not isinstance(parsed, list):
            raise ValueError("INGEST_ARCGIS_LAYERS_JSON must be a JSON array")
        return parsed
    return DEFAULT_ARCGIS_LAYERS


def _as_import_uuid(feed_import_id: Any) -> uuid.UUID:
    if isinstance(feed_import_id, uuid.UUID):
        return feed_import_id
    return uuid.UUID(str(feed_import_id))


def _detail_ingest_arcgis(
    settings: Settings,
    feed_import_id: Any,
    *,
    layer_key: str,
    layer_url: str,
    ks_filter: str | None,
    payload: dict[str, Any],
) -> None:
    if not getattr(settings, "pipeline_detail_log", True):
        return
    from app.services.pipeline_detail_log import append_pipeline_detail

    samples = payload.get("sample_feature_attributes") or []
    append_pipeline_detail(
        Path(settings.data_dir),
        _as_import_uuid(feed_import_id),
        phase="ingest_audit",
        stage=None,
        step=f"arcgis_audit_{layer_key}",
        input_data={"layer_url": layer_url, "kansas_attribute_filter": ks_filter},
        output_data={
            "matched_features_approx": (payload.get("query_stats") or {}).get(
                "matched_features_approx"
            ),
            "geometry_type": (payload.get("structure") or {}).get("geometry_type"),
            "first_sample_attributes": samples[0] if samples else None,
        },
    )


def _detail_ingest_census(settings: Settings, feed_import_id: Any, payload: dict[str, Any]) -> None:
    if not getattr(settings, "pipeline_detail_log", True):
        return
    from app.services.pipeline_detail_log import append_pipeline_detail

    structure = payload.get("response_structure") or {}
    samples = payload.get("sample_rows_trimmed") or []
    append_pipeline_detail(
        Path(settings.data_dir),
        _as_import_uuid(feed_import_id),
        phase="ingest_audit",
        stage=None,
        step="census_acs5_audit",
        input_data=payload.get("request") or {},
        output_data={
            "data_row_count": structure.get("data_row_count"),
            "column_count": structure.get("column_count"),
            "first_data_row": samples[0] if samples else None,
        },
    )


def run_ingest_and_source_audits(
    settings: Settings,
    *,
    feed_import_id: Any,
    feed_id: Any,
    zf: zipfile.ZipFile,
    bbox_geom: BaseGeometry | None,
) -> Path:
    log_path = Path(settings.data_dir) / "logs" / "ingest_sources.ndjson"
    base_context = {
        "phase": "gtfs_import",
        "feed_import_id": str(feed_import_id),
        "feed_id": str(feed_id),
    }
    append_ingest_log(log_path, {**base_context, **REFERENCE_CATALOG})
    append_ingest_log(log_path, {**base_context, **describe_gtfs_zip(zf)})

    if not settings.ingest_audit_external:
        append_ingest_log(
            log_path,
            {
                **base_context,
                "source": "external_fetch",
                "skipped": True,
                "reason": "INGEST_AUDIT_EXTERNAL is false",
            },
        )
        return log_path

    layers = resolve_arcgis_layers(settings)
    with httpx.Client(timeout=120, follow_redirects=True) as client:
        for layer in layers:
            key = layer.get("key") or urlsplit(layer["url"]).path
            url = layer["url"]
            desc = layer.get("description", "")
            ks_filter = layer.get("kansas_attribute_filter")
            try:
                payload = audit_arcgis_layer(
                    client,
                    layer_key=key,
                    layer_url=url,
                    description=desc,
                    bbox_geom=bbox_geom,
                    kansas_sql=ks_filter,
                )
                append_ingest_log(log_path, {**base_context, **payload})
                if getattr(settings, "pipeline_detail_log", True):
                    _detail_ingest_arcgis(
                        settings,
                        feed_import_id,
                        layer_key=key,
                        layer_url=url,
                        ks_filter=ks_filter,
                        payload=payload,
                    )
            except Exception as exc:  # noqa: BLE001
                append_ingest_log(
                    log_path,
                    {
                        **base_context,
                        "source": "arcgis_feature_layer",
                        "layer_key": key,
                        "layer_url": url,
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                )

        try:
            census_payload = audit_census_acs_kansas_commute(
                client, vintage=settings.census_acs_vintage, api_key=settings.census_api_key
            )
            append_ingest_log(log_path, {**base_context, **census_payload})
            if getattr(settings, "pipeline_detail_log", True):
                _detail_ingest_census(settings, feed_import_id, census_payload)
        except Exception as exc:  # noqa: BLE001
            append_ingest_log(
                log_path,
                {
                    **base_context,
                    "source": "census_acs5",
                    "error": f"{type(exc).__name__}: {exc}",
                    "vintage": settings.census_acs_vintage,
                },
            )

    return log_path
