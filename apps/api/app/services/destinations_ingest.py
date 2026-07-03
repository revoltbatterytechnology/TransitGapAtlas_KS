"""Destination + critical infrastructure ingestion for the planning KPI.

Runs three parallel fetches and routes results to two separate spatial layers:

* CMS hospital provider directory -> ``critical_infrastructure``
* OSM universities (campuses + buildings) -> ``destinations``
* OSM Overpass (government + city)  -> ``destinations``
* OSM Overpass (emergency services) -> ``critical_infrastructure``

The KPI engine reads these tables via :mod:`kpi_destinations` (with Overpass
as a fallback when ingest has not been run yet).
"""

from __future__ import annotations

import json
import logging
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any, Iterable

import httpx
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.constants.us_states import find_state_by_fips
from app.db import SessionLocal
from app.services.address_geocode import geocode_us_address

logger = logging.getLogger(__name__)


PLANNING_WEIGHTS = {
    "university": 3,
    "university_building": 3,
    "government": 2,
    "city": 2,
    "grocery": 1,
    "health_social": 2,
}

CRITICAL_PRIORITIES = {
    "hospital": 4,
    "police": 3,
    "fire_station": 3,
    "ambulance_station": 3,
}

OSM_EMERGENCY_TYPES = ("police", "fire_station", "ambulance_station")

CMS_HOSPITAL_DATASET = "https://data.cms.gov/provider-data/api/1/datastore/query/xubh-q36u/0"
OVERPASS_ENDPOINTS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)
OVERPASS_HEADERS = {"User-Agent": "kansis-poc/1.0 (transit-planning)"}
OVERPASS_TIMEOUT_S = 65


@dataclass
class SourceResult:
    label: str
    target: str  # "destinations" | "critical_infrastructure"
    fetched: int = 0
    inserted: int = 0
    updated: int = 0
    skipped: int = 0
    by_type: dict[str, int] = field(default_factory=dict)
    error: str | None = None


@dataclass
class IngestStats:
    state_fips: str
    sources: list[SourceResult] = field(default_factory=list)

    def add(self, result: SourceResult) -> None:
        self.sources.append(result)


@dataclass
class _CandidateRow:
    target: str
    type: str
    name: str | None
    lat: float
    lon: float
    weight_or_priority: int
    source: str
    external_id: str
    metadata: dict[str, Any]


def _state_bbox(state_fips: str) -> tuple[float, float, float, float] | None:
    ref = find_state_by_fips(state_fips)
    return ref.bbox if ref else None


def _overpass_query(bbox: tuple[float, float, float, float], population_min: int) -> str:
    minx, miny, maxx, maxy = bbox
    bb = f"{miny},{minx},{maxy},{maxx}"
    return f"""
[out:json][timeout:60];
(
  node["amenity"="townhall"]({bb});
  way["amenity"="townhall"]({bb});
  node["office"="government"]({bb});
  way["office"="government"]({bb});
  node["amenity"="courthouse"]({bb});
  way["amenity"="courthouse"]({bb});
  node["place"~"^(city|town)$"]["population"]({bb});
);
out center tags;
""".strip()


def _classify_osm_university(
    tags: dict[str, str], population_min: int
) -> tuple[str, str, int] | None:
    """University source: campuses (amenity) and individual buildings."""
    amenity = tags.get("amenity")
    building = tags.get("building")
    if amenity == "university":
        return ("destinations", "university", PLANNING_WEIGHTS["university"])
    if building == "university":
        return (
            "destinations",
            "university_building",
            PLANNING_WEIGHTS["university_building"],
        )
    return None


def _classify_osm_planning(
    tags: dict[str, str], population_min: int
) -> tuple[str, str, int] | None:
    """Planning source: government offices and cities — no universities."""
    place = tags.get("place")
    amenity = tags.get("amenity")
    office = tags.get("office")

    if amenity in ("townhall", "courthouse") or office == "government":
        return ("destinations", "government", PLANNING_WEIGHTS["government"])
    if place in ("city", "town"):
        pop_raw = tags.get("population")
        try:
            pop = int(str(pop_raw).split(".")[0].replace(",", "").strip()) if pop_raw else 0
        except ValueError:
            pop = 0
        if pop >= population_min:
            return ("destinations", "city", PLANNING_WEIGHTS["city"])
    return None


def _classify_osm(tags: dict[str, str], population_min: int) -> tuple[str, str, int] | None:
    """Legacy alias — planning classifier only."""
    return _classify_osm_planning(tags, population_min)


def _classify_osm_emergency(
    tags: dict[str, str], population_min: int
) -> tuple[str, str, int] | None:
    """Emergency services source: fire / police / ambulance stations."""
    amenity = tags.get("amenity")
    emergency = tags.get("emergency")
    if amenity == "fire_station":
        return (
            "critical_infrastructure",
            "fire_station",
            CRITICAL_PRIORITIES["fire_station"],
        )
    if amenity == "police":
        return ("critical_infrastructure", "police", CRITICAL_PRIORITIES["police"])
    if emergency == "ambulance_station" or amenity == "ambulance_station":
        return (
            "critical_infrastructure",
            "ambulance_station",
            CRITICAL_PRIORITIES["ambulance_station"],
        )
    return None


def _classify_osm_health_social(
    tags: dict[str, str], population_min: int
) -> tuple[str, str, int] | None:
    """Health & social source: clinics, doctors, ambulance & social facilities."""
    amenity = tags.get("amenity")
    if amenity in ("clinic", "doctors", "social_facility"):
        return ("destinations", "health_social", PLANNING_WEIGHTS["health_social"])
    return None


def _parse_osm_elements(
    payload: dict[str, Any],
    *,
    population_min: int,
    classify: Any = _classify_osm,
) -> list[_CandidateRow]:
    candidates: list[_CandidateRow] = []
    for el in payload.get("elements", []):
        tags = el.get("tags") or {}
        if not tags:
            continue
        classified = classify(tags, population_min)
        if classified is None:
            continue
        target, type_, weight = classified
        if "lon" in el and "lat" in el:
            lon, lat = el["lon"], el["lat"]
        else:
            center = el.get("center") or {}
            lon, lat = center.get("lon"), center.get("lat")
        if lon is None or lat is None:
            continue
        external_id = f"{el.get('type', 'n')}/{el.get('id')}"
        candidates.append(
            _CandidateRow(
                target=target,
                type=type_,
                name=tags.get("name"),
                lat=float(lat),
                lon=float(lon),
                weight_or_priority=weight,
                source="osm",
                external_id=external_id,
                metadata={
                    k: v
                    for k, v in tags.items()
                    if k
                    in {
                        "name",
                        "place",
                        "amenity",
                        "office",
                        "building",
                        "population",
                        "emergency",
                        "healthcare",
                        "social_facility",
                    }
                },
            )
        )
    return candidates


def _overpass_fetch(
    query: str,
) -> tuple[dict[str, Any] | None, str | None]:
    last_error: str | None = None
    for url in OVERPASS_ENDPOINTS:
        try:
            with httpx.Client(timeout=OVERPASS_TIMEOUT_S, headers=OVERPASS_HEADERS) as client:
                resp = client.post(url, data={"data": query})
            if resp.status_code != 200:
                last_error = f"HTTP {resp.status_code} from {url}"
                continue
            return resp.json(), None
        except Exception as exc:  # noqa: BLE001
            last_error = f"{type(exc).__name__}: {exc}"
            continue
    return None, last_error or "overpass unreachable"


def _fetch_osm(state_fips: str, population_min: int) -> tuple[list[_CandidateRow], str | None]:
    bbox = _state_bbox(state_fips)
    if bbox is None:
        return [], f"unknown state_fips {state_fips!r}"
    payload, error = _overpass_fetch(_overpass_query(bbox, population_min))
    if payload is None:
        return [], error
    return _parse_osm_elements(
        payload, population_min=population_min, classify=_classify_osm_planning
    ), None


def _overpass_query_emergency(bbox: tuple[float, float, float, float]) -> str:
    minx, miny, maxx, maxy = bbox
    bb = f"{miny},{minx},{maxy},{maxx}"
    return f"""
[out:json][timeout:45];
(
  node["amenity"="fire_station"]({bb});
  way["amenity"="fire_station"]({bb});
  node["amenity"="police"]({bb});
  way["amenity"="police"]({bb});
  node["amenity"="ambulance_station"]({bb});
  way["amenity"="ambulance_station"]({bb});
  node["emergency"="ambulance_station"]({bb});
  way["emergency"="ambulance_station"]({bb});
);
out center tags;
""".strip()


def _fetch_osm_emergency(state_fips: str) -> tuple[list[_CandidateRow], str | None]:
    """Fetch emergency services (fire / police / ambulance) → critical_infrastructure."""
    bbox = _state_bbox(state_fips)
    if bbox is None:
        return [], f"unknown state_fips {state_fips!r}"
    payload, error = _overpass_fetch(_overpass_query_emergency(bbox))
    if payload is None:
        return [], error
    return (
        _parse_osm_elements(
            payload, population_min=0, classify=_classify_osm_emergency
        ),
        None,
    )


def _overpass_query_health_social(bbox: tuple[float, float, float, float]) -> str:
    minx, miny, maxx, maxy = bbox
    bb = f"{miny},{minx},{maxy},{maxx}"
    return f"""
[out:json][timeout:45];
(
  node["amenity"="clinic"]({bb});
  way["amenity"="clinic"]({bb});
  node["amenity"="doctors"]({bb});
  way["amenity"="doctors"]({bb});
  node["amenity"="social_facility"]({bb});
  way["amenity"="social_facility"]({bb});
);
out center tags;
""".strip()


def _fetch_osm_health_social(state_fips: str) -> tuple[list[_CandidateRow], str | None]:
    """Fetch clinics / doctors / social facilities → destinations."""
    bbox = _state_bbox(state_fips)
    if bbox is None:
        return [], f"unknown state_fips {state_fips!r}"
    payload, error = _overpass_fetch(_overpass_query_health_social(bbox))
    if payload is None:
        return [], error
    return (
        _parse_osm_elements(
            payload, population_min=0, classify=_classify_osm_health_social
        ),
        None,
    )


def _fetch_cms_hospitals(state_fips: str) -> tuple[list[_CandidateRow], str | None]:
    ref = find_state_by_fips(state_fips)
    if ref is None:
        return [], f"unknown state_fips {state_fips!r}"
    candidates: list[_CandidateRow] = []
    params = {
        "conditions[0][property]": "state",
        "conditions[0][operator]": "=",
        "conditions[0][value]": ref.code,
        "limit": 500,
        "offset": 0,
    }
    try:
        with httpx.Client(timeout=60) as client:
            while True:
                resp = client.get(CMS_HOSPITAL_DATASET, params=params)
                if resp.status_code != 200:
                    return candidates, f"CMS HTTP {resp.status_code}"
                payload = resp.json()
                rows = payload.get("results") or payload.get("data") or []
                if not rows:
                    break
                for row in rows:
                    lat = row.get("location_address_latitude") or row.get("latitude")
                    lon = row.get("location_address_longitude") or row.get("longitude")
                    geocoded = False
                    if lat is None or lon is None:
                        coords = row.get("location") or {}
                        if isinstance(coords, dict):
                            lat = coords.get("latitude") or lat
                            lon = coords.get("longitude") or lon
                    try:
                        lat_f = float(lat)
                        lon_f = float(lon)
                    except (TypeError, ValueError):
                        geocoded_coords = geocode_us_address(
                            street=row.get("address"),
                            city=row.get("citytown") or row.get("city"),
                            state=ref.code,
                            zip_code=row.get("zip_code") or row.get("zip"),
                            client=client,
                        )
                        if geocoded_coords is None:
                            continue
                        lon_f, lat_f = geocoded_coords
                        geocoded = True
                    facility_id = (
                        row.get("facility_id")
                        or row.get("provider_id")
                        or row.get("ccn")
                        or f"cms-{uuid.uuid4()}"
                    )
                    candidates.append(
                        _CandidateRow(
                            target="critical_infrastructure",
                            type="hospital",
                            name=row.get("facility_name") or row.get("hospital_name"),
                            lat=lat_f,
                            lon=lon_f,
                            weight_or_priority=CRITICAL_PRIORITIES["hospital"],
                            source="cms",
                            external_id=str(facility_id),
                            metadata={
                                "address": row.get("address"),
                                "city": row.get("citytown") or row.get("city"),
                                "zip": row.get("zip_code") or row.get("zip"),
                                "hospital_type": row.get("hospital_type"),
                                "geocoded": geocoded,
                            },
                        )
                    )
                if len(rows) < params["limit"]:
                    break
                params["offset"] += params["limit"]
    except Exception as exc:  # noqa: BLE001
        return candidates, f"{type(exc).__name__}: {exc}"
    return candidates, None


def _university_overpass_query(bbox: tuple[float, float, float, float]) -> str:
    minx, miny, maxx, maxy = bbox
    bb = f"{miny},{minx},{maxy},{maxx}"
    return f"""
[out:json][timeout:45];
(
  node["amenity"="university"]({bb});
  way["amenity"="university"]({bb});
  node["building"="university"]({bb});
  way["building"="university"]({bb});
);
out center tags;
""".strip()


def _fetch_osm_universities(state_fips: str) -> tuple[list[_CandidateRow], str | None]:
    """Fetch universities via OSM; replaces decommissioned HIFLD colleges layer."""
    bbox = _state_bbox(state_fips)
    if bbox is None:
        return [], f"unknown state_fips {state_fips!r}"
    payload, error = _overpass_fetch(_university_overpass_query(bbox))
    if payload is None:
        return [], error
    return _parse_osm_elements(
        payload, population_min=0, classify=_classify_osm_university
    ), None


def _metadata_json(row: _CandidateRow, ingest_job_id: uuid.UUID | None) -> str:
    meta = dict(row.metadata or {})
    if ingest_job_id is not None:
        meta["ingest_job_id"] = str(ingest_job_id)
    return json.dumps(meta)


def _upsert_destination(
    db: Session,
    *,
    row: _CandidateRow,
    state_fips: str,
    ingest_job_id: uuid.UUID | None = None,
) -> str:
    existing = db.execute(
        text(
            """
            SELECT id FROM destinations
             WHERE state_fips = :state_fips
               AND source = :source
               AND external_id = :external_id
            """
        ),
        {
            "state_fips": state_fips,
            "source": row.source,
            "external_id": row.external_id,
        },
    ).scalar_one_or_none()
    meta_json = _metadata_json(row, ingest_job_id)
    if existing is not None:
        db.execute(
            text(
                """
                UPDATE destinations
                   SET type = :type,
                       name = :name,
                       lat = :lat,
                       lon = :lon,
                       weight = :weight,
                       geom = ST_SetSRID(ST_MakePoint(:lon, :lat), 4326),
                       metadata_json = CAST(:meta AS jsonb)
                 WHERE id = :id
                """
            ),
            {
                "type": row.type,
                "name": row.name,
                "lat": row.lat,
                "lon": row.lon,
                "weight": row.weight_or_priority,
                "meta": meta_json,
                "id": existing,
            },
        )
        return "updated"

    db.execute(
        text(
            """
            INSERT INTO destinations (
                id, state_fips, type, name, lat, lon, weight, source, external_id, geom, metadata_json
            ) VALUES (
                :id, :state_fips, :type, :name, :lat, :lon, :weight, :source, :external_id,
                ST_SetSRID(ST_MakePoint(:lon, :lat), 4326),
                CAST(:meta AS jsonb)
            )
            """
        ),
        {
            "id": uuid.uuid4(),
            "state_fips": state_fips,
            "type": row.type,
            "name": row.name,
            "lat": row.lat,
            "lon": row.lon,
            "weight": row.weight_or_priority,
            "source": row.source,
            "external_id": row.external_id,
            "meta": meta_json,
        },
    )
    return "inserted"


def _upsert_critical(
    db: Session,
    *,
    row: _CandidateRow,
    state_fips: str,
    ingest_job_id: uuid.UUID | None = None,
) -> str:
    existing = db.execute(
        text(
            """
            SELECT id FROM critical_infrastructure
             WHERE state_fips = :state_fips
               AND source = :source
               AND external_id = :external_id
            """
        ),
        {
            "state_fips": state_fips,
            "source": row.source,
            "external_id": row.external_id,
        },
    ).scalar_one_or_none()
    meta_json = _metadata_json(row, ingest_job_id)
    if existing is not None:
        db.execute(
            text(
                """
                UPDATE critical_infrastructure
                   SET type = :type,
                       name = :name,
                       lat = :lat,
                       lon = :lon,
                       priority = :priority,
                       geom = ST_SetSRID(ST_MakePoint(:lon, :lat), 4326),
                       metadata_json = CAST(:meta AS jsonb)
                 WHERE id = :id
                """
            ),
            {
                "type": row.type,
                "name": row.name,
                "lat": row.lat,
                "lon": row.lon,
                "priority": row.weight_or_priority,
                "meta": meta_json,
                "id": existing,
            },
        )
        return "updated"

    db.execute(
        text(
            """
            INSERT INTO critical_infrastructure (
                id, state_fips, type, name, lat, lon, priority, source, external_id, geom, metadata_json
            ) VALUES (
                :id, :state_fips, :type, :name, :lat, :lon, :priority, :source, :external_id,
                ST_SetSRID(ST_MakePoint(:lon, :lat), 4326),
                CAST(:meta AS jsonb)
            )
            """
        ),
        {
            "id": uuid.uuid4(),
            "state_fips": state_fips,
            "type": row.type,
            "name": row.name,
            "lat": row.lat,
            "lon": row.lon,
            "priority": row.weight_or_priority,
            "source": row.source,
            "external_id": row.external_id,
            "meta": meta_json,
        },
    )
    return "inserted"


def _persist(
    state_fips: str,
    rows: Iterable[_CandidateRow],
    *,
    label: str,
    ingest_job_id: uuid.UUID | None = None,
) -> SourceResult:
    by_target: dict[str, list[_CandidateRow]] = {"destinations": [], "critical_infrastructure": []}
    for row in rows:
        by_target.setdefault(row.target, []).append(row)

    result_dest = SourceResult(label=label, target="destinations")
    result_crit = SourceResult(label=label, target="critical_infrastructure")

    for row in by_target.get("destinations", []):
        result_dest.by_type[row.type] = result_dest.by_type.get(row.type, 0) + 1
    for row in by_target.get("critical_infrastructure", []):
        result_crit.by_type[row.type] = result_crit.by_type.get(row.type, 0) + 1

    session = SessionLocal()
    try:
        for row in by_target.get("destinations", []):
            result_dest.fetched += 1
            try:
                outcome = _upsert_destination(
                    session,
                    row=row,
                    state_fips=state_fips,
                    ingest_job_id=ingest_job_id,
                )
            except Exception:  # noqa: BLE001
                logger.exception("destination upsert failed for %s", row.external_id)
                session.rollback()
                result_dest.skipped += 1
                continue
            if outcome == "inserted":
                result_dest.inserted += 1
            else:
                result_dest.updated += 1
            if result_dest.fetched % 200 == 0:
                session.commit()
        for row in by_target.get("critical_infrastructure", []):
            result_crit.fetched += 1
            try:
                outcome = _upsert_critical(
                    session,
                    row=row,
                    state_fips=state_fips,
                    ingest_job_id=ingest_job_id,
                )
            except Exception:  # noqa: BLE001
                logger.exception("critical upsert failed for %s", row.external_id)
                session.rollback()
                result_crit.skipped += 1
                continue
            if outcome == "inserted":
                result_crit.inserted += 1
            else:
                result_crit.updated += 1
            if result_crit.fetched % 200 == 0:
                session.commit()
        session.commit()
    finally:
        session.close()

    # Return whichever target this source actually populated; callers attach both.
    if result_dest.fetched and not result_crit.fetched:
        return result_dest
    if result_crit.fetched and not result_dest.fetched:
        return result_crit
    result_dest.fetched += result_crit.fetched
    result_dest.inserted += result_crit.inserted
    result_dest.updated += result_crit.updated
    result_dest.skipped += result_crit.skipped
    for type_key, count in result_crit.by_type.items():
        result_dest.by_type[type_key] = result_dest.by_type.get(type_key, 0) + count
    return result_dest


def ingest_destinations(
    state_fips: str,
    *,
    population_min: int = 5_000,
    enable_cms: bool = True,
    enable_hifld: bool = True,
    enable_osm: bool = True,
    enable_emergency: bool = True,
    enable_health_social: bool = True,
    ingest_job_id: uuid.UUID | None = None,
) -> IngestStats:
    """Run parallel fetches and persist into the two destination tables.

    ``population_min`` lowers the OSM city threshold relative to the official
    KPI's 25k default so smaller Kansas regional cities still surface as
    planning destinations.
    """
    state_fips = state_fips.strip().zfill(2)
    stats = IngestStats(state_fips=state_fips)

    jobs: list[tuple[str, Any]] = []
    if enable_cms:
        jobs.append(("cms_hospitals", lambda: _fetch_cms_hospitals(state_fips)))
    if enable_hifld:
        jobs.append(("osm_universities", lambda: _fetch_osm_universities(state_fips)))
    if enable_osm:
        jobs.append(("osm_planning", lambda: _fetch_osm(state_fips, population_min)))
    if enable_emergency:
        jobs.append(("osm_emergency", lambda: _fetch_osm_emergency(state_fips)))
    if enable_health_social:
        jobs.append(("osm_health_social", lambda: _fetch_osm_health_social(state_fips)))

    fetched: dict[str, tuple[list[_CandidateRow], str | None]] = {}
    with ThreadPoolExecutor(max_workers=len(jobs) or 1) as pool:
        futures = {pool.submit(fn): label for label, fn in jobs}
        for fut in as_completed(futures):
            label = futures[fut]
            try:
                fetched[label] = fut.result()
            except Exception as exc:  # noqa: BLE001
                fetched[label] = ([], f"{type(exc).__name__}: {exc}")

    for label, (rows, error) in fetched.items():
        if error:
            logger.warning("destination source %s failed: %s", label, error)
        if not rows:
            stats.add(SourceResult(label=label, target="-", fetched=0, error=error))
            continue
        result = _persist(state_fips, rows, label=label, ingest_job_id=ingest_job_id)
        result.label = label
        result.error = error
        stats.add(result)

    return stats


def _resolve_ingest_source(params: dict[str, Any]) -> str:
    source = params.get("source")
    if isinstance(source, str) and source:
        return source
    enable_cms = bool(params.get("enable_cms", True))
    enable_hifld = bool(params.get("enable_hifld", True))
    enable_osm = bool(params.get("enable_osm", True))
    enable_emergency = bool(params.get("enable_emergency", False))
    enable_health_social = bool(params.get("enable_health_social", False))
    if enable_cms and not enable_hifld and not enable_osm and not enable_emergency and not enable_health_social:
        return "cms_hospitals"
    if not enable_cms and enable_hifld and not enable_osm and not enable_emergency and not enable_health_social:
        return "osm_universities"
    if not enable_cms and not enable_hifld and enable_osm and not enable_emergency and not enable_health_social:
        return "osm_planning"
    if not enable_cms and not enable_hifld and not enable_osm and enable_emergency and not enable_health_social:
        return "osm_emergency"
    if not enable_cms and not enable_hifld and not enable_osm and not enable_emergency and enable_health_social:
        return "osm_health_social"
    return "all"


def _delete_destinations(
    db: Session,
    *,
    state_fips: str,
    source: str | None = None,
    types: list[str] | None = None,
) -> int:
    clauses = ["state_fips = :state_fips"]
    params: dict[str, Any] = {"state_fips": state_fips}
    if source:
        clauses.append("source = :source")
        params["source"] = source
    if types:
        clauses.append("type = ANY(:types)")
        params["types"] = types
    sql = f"DELETE FROM destinations WHERE {' AND '.join(clauses)} RETURNING id"
    rows = db.execute(text(sql), params).all()
    return len(rows)


def _delete_critical(
    db: Session,
    *,
    state_fips: str,
    source: str | None = None,
    types: list[str] | None = None,
) -> int:
    clauses = ["state_fips = :state_fips"]
    params: dict[str, Any] = {"state_fips": state_fips}
    if source:
        clauses.append("source = :source")
        params["source"] = source
    if types:
        clauses.append("type = ANY(:types)")
        params["types"] = types
    sql = f"DELETE FROM critical_infrastructure WHERE {' AND '.join(clauses)} RETURNING id"
    rows = db.execute(text(sql), params).all()
    return len(rows)


def _delete_by_source_label(db: Session, *, state_fips: str, label: str) -> tuple[int, int]:
    if label == "cms_hospitals":
        return 0, _delete_critical(db, state_fips=state_fips, source="cms")
    if label == "osm_universities":
        return (
            _delete_destinations(
                db,
                state_fips=state_fips,
                source="osm",
                types=["university", "university_building"],
            ),
            0,
        )
    if label == "osm_planning":
        dest = _delete_destinations(
            db,
            state_fips=state_fips,
            source="osm",
            types=["government", "city", "grocery"],
        )
        return dest, 0
    if label == "osm_emergency":
        return 0, _delete_critical(
            db,
            state_fips=state_fips,
            source="osm",
            types=list(OSM_EMERGENCY_TYPES),
        )
    if label == "osm_health_social":
        return (
            _delete_destinations(
                db,
                state_fips=state_fips,
                source="osm",
                types=["health_social"],
            ),
            0,
        )
    return 0, 0


def _delete_by_source_key(db: Session, *, state_fips: str, source_key: str) -> tuple[int, int]:
    if source_key == "cms_hospitals":
        return 0, _delete_critical(db, state_fips=state_fips, source="cms")
    if source_key == "osm_universities":
        return (
            _delete_destinations(
                db,
                state_fips=state_fips,
                source="osm",
                types=["university", "university_building"],
            ),
            0,
        )
    if source_key in ("osm_planning", "osm_emergency", "osm_health_social"):
        return _delete_by_source_label(db, state_fips=state_fips, label=source_key)
    if source_key == "all":
        dest = _delete_destinations(db, state_fips=state_fips)
        crit = _delete_critical(db, state_fips=state_fips)
        return dest, crit
    return 0, 0


def _delete_by_job_metadata(db: Session, *, job_id: uuid.UUID) -> tuple[int, int]:
    job_id_str = str(job_id)
    dest = len(
        db.execute(
            text(
                """
                DELETE FROM destinations
                 WHERE metadata_json->>'ingest_job_id' = :job_id
                RETURNING id
                """
            ),
            {"job_id": job_id_str},
        ).all()
    )
    crit = len(
        db.execute(
            text(
                """
                DELETE FROM critical_infrastructure
                 WHERE metadata_json->>'ingest_job_id' = :job_id
                RETURNING id
                """
            ),
            {"job_id": job_id_str},
        ).all()
    )
    return dest, crit


def _delete_by_job_result(
    db: Session,
    *,
    state_fips: str,
    result: dict[str, Any] | None,
    params: dict[str, Any],
) -> tuple[int, int]:
    sources = (result or {}).get("sources") or []
    if not sources:
        return _delete_by_source_key(
            db,
            state_fips=state_fips,
            source_key=_resolve_ingest_source(params),
        )

    dest_total = 0
    crit_total = 0
    for src in sources:
        if not isinstance(src, dict):
            continue
        label = str(src.get("label") or "")
        inserted = int(src.get("inserted") or 0)
        updated = int(src.get("updated") or 0)
        if inserted + updated == 0:
            continue
        dest_n, crit_n = _delete_by_source_label(db, state_fips=state_fips, label=label)
        dest_total += dest_n
        crit_total += crit_n
    return dest_total, crit_total


def delete_pois_by_type(
    db: Session,
    *,
    state_fips: str,
    poi_type: str,
    layer: str | None = None,
    source: str | None = None,
) -> dict[str, Any]:
    """Delete loaded POI rows for a state, scoped by type (and optional source)."""
    state_fips = state_fips.strip().zfill(2)
    poi_type = poi_type.strip()
    if not poi_type:
        raise ValueError("type is required")

    critical_types = {"hospital", *OSM_EMERGENCY_TYPES}
    planning_types = {
        "university",
        "university_building",
        "government",
        "city",
        "grocery",
        "health_social",
    }
    known_types = critical_types | planning_types

    resolved_layer = layer
    if resolved_layer is None:
        if poi_type in critical_types:
            resolved_layer = "critical_infrastructure"
        elif poi_type in planning_types:
            resolved_layer = "destinations"
        else:
            raise ValueError(
                f"unknown type {poi_type!r}; pass layer=destinations or "
                "layer=critical_infrastructure"
            )
    elif resolved_layer not in ("destinations", "critical_infrastructure"):
        raise ValueError("layer must be destinations or critical_infrastructure")

    if poi_type not in known_types:
        raise ValueError(f"unsupported type {poi_type!r}")

    expected_types = (
        critical_types if resolved_layer == "critical_infrastructure" else planning_types
    )
    if poi_type not in expected_types:
        raise ValueError(
            f"type {poi_type!r} does not belong to layer {resolved_layer!r}"
        )

    if resolved_layer == "critical_infrastructure":
        deleted = _delete_critical(
            db,
            state_fips=state_fips,
            source=source,
            types=[poi_type],
        )
    else:
        deleted = _delete_destinations(
            db,
            state_fips=state_fips,
            source=source,
            types=[poi_type],
        )

    return {
        "state_fips": state_fips,
        "layer": resolved_layer,
        "type": poi_type,
        "source": source,
        "deleted": deleted,
    }


def delete_ingest_job_data(
    db: Session,
    *,
    job_id: uuid.UUID,
    kind: str,
    status: str,
    params: dict[str, Any],
    result: dict[str, Any] | None,
    scope: dict[str, Any],
    purge_data: bool = False,
) -> dict[str, int | bool]:
    """Optionally remove POIs tied to an ingest job; caller deletes the job row."""
    if kind != "destinations_ingest":
        raise ValueError("not a destinations ingest job")
    if status in ("running", "queued"):
        raise ValueError("job is still active")

    dest_deleted = 0
    crit_deleted = 0
    if purge_data:
        state_fips = str(
            params.get("state_fips") or scope.get("state_fips") or ""
        ).strip().zfill(2)
        if not state_fips:
            raise ValueError("job has no state_fips")

        dest_deleted, crit_deleted = _delete_by_job_metadata(db, job_id=job_id)
        if dest_deleted + crit_deleted == 0:
            dest_fb, crit_fb = _delete_by_job_result(
                db,
                state_fips=state_fips,
                result=result,
                params=params,
            )
            dest_deleted += dest_fb
            crit_deleted += crit_fb

    return {
        "data_purged": purge_data,
        "destinations_deleted": dest_deleted,
        "critical_deleted": crit_deleted,
    }
