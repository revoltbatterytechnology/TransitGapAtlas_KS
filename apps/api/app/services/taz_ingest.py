"""Ingest Traffic Analysis Zone polygons from public ArcGIS REST services.

TAZ is a **visualization overlay**: tract-based KPIs remain canonical. This
loader simply pulls the boundary geometry into ``taz_geographies`` so the
map can render it alongside tract gap polygons.

Data sources
------------
* **Census TIGERweb** (default) — national 2010 TAZ layer with a ``STATE`` FIPS
  field; used for all states including Kansas.
* ESRI ArcGIS Online item ``4d58c4a8b4bb482f88f7de2efb1aba14`` is tried as a
  fallback but covers Utah only (no ``STATE`` / ``STATEFP`` fields).
* A user can also pass a layer URL directly via the ``service_url`` parameter.

Idempotency
-----------
Upsert by ``(state_fips, taz_id, vintage, source)``; existing rows update
geometry + metadata. The TAZ layer is never canonical, so partial loads are
acceptable.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any, Iterable

import httpx
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.db import SessionLocal, models

logger = logging.getLogger(__name__)


ARCGIS_TAZ_ITEM_ID = "4d58c4a8b4bb482f88f7de2efb1aba14"
ARCGIS_ITEM_DATA_URL = (
    "https://www.arcgis.com/sharing/rest/content/items/{item_id}?f=json"
)

# Census TIGERweb — national TAZ coverage (2010 vintage), filter by STATE FIPS.
CENSUS_TAZ_LAYER_URL = (
    "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/tigerWMS_Census2010/MapServer/4/query"
)

# Heuristic field name candidates for TAZ id and name across published layers.
TAZ_ID_FIELDS = ("GEOID", "TAZCE", "TAZ_ID", "TAZID", "TAZ", "OBJECTID")
TAZ_NAME_FIELDS = ("NAME", "NAMELSAD", "BASENAME", "TAZ_NAME", "LABEL")
# STATE is used by Census TIGERweb; STATEFP/STATE_FIPS appear on other layers.
TAZ_STATE_WHERE = (
    ("STATE", "STATE='{state_fips}'"),
    ("STATEFP", "STATEFP='{state_fips}'"),
    ("STATE_FIPS", "STATE_FIPS='{state_fips}'"),
)


@dataclass
class TazIngestStats:
    state_fips: str
    vintage: int
    source: str
    fetched: int = 0
    inserted: int = 0
    updated: int = 0
    skipped: int = 0
    dry_run: bool = False


def _resolve_service_url(client: httpx.Client, item_id: str) -> str | None:
    """Resolve an ArcGIS Online item id to its public FeatureServer URL."""
    try:
        resp = client.get(ARCGIS_ITEM_DATA_URL.format(item_id=item_id), timeout=30)
        resp.raise_for_status()
        meta = resp.json()
    except Exception as exc:  # noqa: BLE001 - best effort discovery
        logger.warning("ArcGIS item lookup failed: %s", exc)
        return None
    url = meta.get("url")
    if not url:
        return None
    if url.endswith("/FeatureServer") or url.endswith("/MapServer"):
        return f"{url}/0/query"
    return url.rstrip("/") + "/query"


def _query_features(
    client: httpx.Client,
    service_url: str,
    state_fips: str,
    *,
    page_size: int = 500,
) -> Iterable[dict[str, Any]]:
    """Page through ArcGIS REST features for one state, trying common WHERE clauses."""
    state_fips = state_fips.strip().zfill(2)
    for _field, where_template in TAZ_STATE_WHERE:
        where = where_template.format(state_fips=state_fips)
        offset = 0
        params = {
            "where": where,
            "outFields": "*",
            "outSR": "4326",
            "f": "geojson",
            "resultOffset": offset,
            "resultRecordCount": page_size,
        }
        try:
            resp = client.get(service_url, params=params, timeout=120)
            resp.raise_for_status()
            payload = resp.json()
        except Exception as exc:  # noqa: BLE001 - try the next WHERE form
            logger.debug("TAZ query where=%s failed: %s", where, exc)
            continue
        if payload.get("error"):
            logger.debug("TAZ query where=%s error: %s", where, payload.get("error"))
            continue
        features = payload.get("features") or []
        if not features:
            continue
        yield from features
        while len(features) == page_size:
            offset += page_size
            params["resultOffset"] = offset
            resp = client.get(service_url, params=params, timeout=120)
            resp.raise_for_status()
            payload = resp.json()
            features = payload.get("features") or []
            if not features:
                break
            yield from features
        return


def _candidate_service_urls(
    client: httpx.Client,
    *,
    service_url: str | None,
    arcgis_item_id: str,
) -> list[tuple[str, str]]:
    """Return ordered (source_label, query_url) pairs to try for a state ingest."""
    urls: list[tuple[str, str]] = []
    if service_url:
        urls.append(("custom", service_url.rstrip("/")))
        if not service_url.rstrip("/").endswith("/query"):
            urls[-1] = (urls[-1][0], urls[-1][1] + "/query")
    urls.append(("census", CENSUS_TAZ_LAYER_URL))
    resolved = _resolve_service_url(client, arcgis_item_id)
    if resolved:
        urls.append(("arcgis", resolved))
    return urls


def _pick_field(props: dict[str, Any], candidates: tuple[str, ...]) -> str | None:
    for key in candidates:
        if key in props and props[key] not in (None, "", "null"):
            return str(props[key])
    return None


def _upsert_taz(
    db: Session,
    *,
    taz_id: str,
    state_fips: str,
    name: str | None,
    vintage: int,
    source: str,
    geom_geojson: dict[str, Any],
    metadata_json: dict[str, Any],
) -> str:
    """Returns 'inserted' | 'updated'."""
    existing = db.execute(
        select(models.TazGeography.id).where(
            models.TazGeography.state_fips == state_fips,
            models.TazGeography.taz_id == taz_id,
            models.TazGeography.vintage == vintage,
            models.TazGeography.source == source,
        )
    ).scalar_one_or_none()

    gj = json.dumps(geom_geojson)
    meta_json = json.dumps(metadata_json)
    if existing is not None:
        db.execute(
            text(
                """
                UPDATE taz_geographies
                   SET name = :name,
                       geom = ST_Multi(ST_GeomFromGeoJSON(:gj))::geometry(MultiPolygon, 4326),
                       metadata_json = CAST(:meta AS jsonb)
                 WHERE id = :id
                """
            ),
            {"name": name, "gj": gj, "meta": meta_json, "id": existing},
        )
        return "updated"

    db.execute(
        text(
            """
            INSERT INTO taz_geographies (
                id, taz_id, state_fips, name, vintage, source, geom, metadata_json
            ) VALUES (
                :id, :taz_id, :state_fips, :name, :vintage, :source,
                ST_Multi(ST_GeomFromGeoJSON(:gj))::geometry(MultiPolygon, 4326),
                CAST(:meta AS jsonb)
            )
            """
        ),
        {
            "id": uuid.uuid4(),
            "taz_id": taz_id,
            "state_fips": state_fips,
            "name": name,
            "vintage": vintage,
            "source": source,
            "gj": gj,
            "meta": meta_json,
        },
    )
    return "inserted"


def ingest_taz(
    *,
    state_fips: str,
    vintage: int = 2020,
    source: str = "census",
    service_url: str | None = None,
    arcgis_item_id: str = ARCGIS_TAZ_ITEM_ID,
    overwrite: bool = True,
    dry_run: bool = False,
    limit: int | None = None,
) -> TazIngestStats:
    state_fips = state_fips.strip().zfill(2)
    stats = TazIngestStats(state_fips=state_fips, vintage=vintage, source=source, dry_run=dry_run)

    with httpx.Client(follow_redirects=True) as client:
        candidates = _candidate_service_urls(
            client,
            service_url=service_url,
            arcgis_item_id=arcgis_item_id,
        )
        if not candidates:
            raise RuntimeError(
                "could not resolve a TAZ FeatureServer URL; pass service_url explicitly"
            )

        active_url: str | None = None
        for label, url in candidates:
            probe = list(_query_features(client, url, state_fips, page_size=1))
            if probe:
                active_url = url
                stats.source = label
                logger.info(
                    "TAZ ingest using source=%s url=%s state_fips=%s",
                    label,
                    url,
                    state_fips,
                )
                break
            logger.info(
                "TAZ ingest source=%s returned 0 features for state_fips=%s",
                label,
                state_fips,
            )

        if active_url is None:
            logger.warning(
                "TAZ ingest found no features for state_fips=%s across %d sources",
                state_fips,
                len(candidates),
            )
            return stats

        if dry_run:
            for _ in _query_features(client, active_url, state_fips):
                stats.fetched += 1
                if limit and stats.fetched >= limit:
                    break
            return stats

        session = SessionLocal()
        try:
            for feature in _query_features(client, active_url, state_fips):
                props = feature.get("properties") or {}
                taz_id = _pick_field(props, TAZ_ID_FIELDS)
                if not taz_id:
                    continue
                stats.fetched += 1
                if not overwrite:
                    existing = session.execute(
                        select(models.TazGeography.id).where(
                            models.TazGeography.state_fips == state_fips,
                            models.TazGeography.taz_id == taz_id,
                            models.TazGeography.vintage == vintage,
                            models.TazGeography.source == source,
                        )
                    ).scalar_one_or_none()
                    if existing is not None:
                        stats.skipped += 1
                        continue
                outcome = _upsert_taz(
                    session,
                    taz_id=taz_id,
                    state_fips=state_fips,
                    name=_pick_field(props, TAZ_NAME_FIELDS),
                    vintage=vintage,
                    source=source,
                    geom_geojson=feature.get("geometry") or {},
                    metadata_json=props,
                )
                if outcome == "inserted":
                    stats.inserted += 1
                else:
                    stats.updated += 1
                if stats.fetched % 200 == 0:
                    session.commit()
                if limit and stats.fetched >= limit:
                    break
            session.commit()
        finally:
            session.close()
    return stats
