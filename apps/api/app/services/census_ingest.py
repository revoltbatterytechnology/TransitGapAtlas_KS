"""State-parameterized census ingestion (TIGER geometry + ACS 5-year).

Loads county, tract, and block-group geographies with ACS indicators from:
  * CLI (``python -m app.scripts.load_state_demographics``)
  * API (``POST /census/ingest`` background job)

Geometry comes from TIGERweb; demographics from ``api.census.gov/data/{vintage}/acs/acs5``.
County median income and other county stats use ACS county-level estimates directly.
"""

from __future__ import annotations

import json
import logging
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Literal

import httpx
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.db import SessionLocal, models

logger = logging.getLogger(__name__)

GeoLevel = Literal["county", "tract", "block group"]

_REDACT_KEY_RE = re.compile(r"(key=)[^&]+", re.IGNORECASE)

TIGER_TRACTS_URL = (
    "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/Tracts_Blocks/MapServer/0/query"
)
TIGER_BLOCK_GROUPS_URL = (
    "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/Tracts_Blocks/MapServer/1/query"
)
TIGER_COUNTIES_URL = (
    "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/State_County/MapServer/1/query"
)

# Official 2020 Census tallies for Kansas (state FIPS 20).
KANSAS_EXPECTED_COUNTS: dict[GeoLevel, int] = {
    "county": 105,
    "tract": 829,
    "block group": 2461,
}

ACS_VARIABLES: dict[str, str] = {
    "B01003_001E": "population",
    "B19013_001E": "median_household_income",
    "B01001_003E": "male_under_5",
    "B01001_004E": "male_5_9",
    "B01001_005E": "male_10_14",
    "B01001_006E": "male_15_17",
    "B01001_020E": "male_65_66",
    "B01001_021E": "male_67_69",
    "B01001_022E": "male_70_74",
    "B01001_023E": "male_75_79",
    "B01001_024E": "male_80_84",
    "B01001_025E": "male_85_plus",
    "B01001_027E": "female_under_5",
    "B01001_028E": "female_5_9",
    "B01001_029E": "female_10_14",
    "B01001_030E": "female_15_17",
    "B01001_044E": "female_65_66",
    "B01001_045E": "female_67_69",
    "B01001_046E": "female_70_74",
    "B01001_047E": "female_75_79",
    "B01001_048E": "female_80_84",
    "B01001_049E": "female_85_plus",
    "B08201_002E": "households_no_vehicle",
    "B08201_001E": "households_total",
    "B17001_002E": "below_poverty",
    "B17001_001E": "poverty_universe",
    "B21001_001E": "veteran_universe",
    "B21001_002E": "veteran",
    "B18101_001E": "disability_universe",
    "B18101_004E": "disab_male_under_5",
    "B18101_007E": "disab_male_5_17",
    "B18101_010E": "disab_male_18_34",
    "B18101_013E": "disab_male_35_64",
    "B18101_016E": "disab_male_65_74",
    "B18101_019E": "disab_male_75_plus",
    "B18101_023E": "disab_female_under_5",
    "B18101_026E": "disab_female_5_17",
    "B18101_029E": "disab_female_18_34",
    "B18101_032E": "disab_female_35_64",
    "B18101_035E": "disab_female_65_74",
    "B18101_038E": "disab_female_75_plus",
}

_TIGER_CONFIG: dict[GeoLevel, dict[str, Any]] = {
    "county": {
        "url": TIGER_COUNTIES_URL,
        "out_fields": "GEOID,NAME,STATE,COUNTY",
        "page_size": 500,
    },
    "tract": {
        "url": TIGER_TRACTS_URL,
        "out_fields": "GEOID,NAME,STATE,COUNTY,TRACT",
        "page_size": 1000,
    },
    "block group": {
        "url": TIGER_BLOCK_GROUPS_URL,
        "out_fields": "GEOID,NAME,STATE,COUNTY,TRACT,BLKGRP",
        "page_size": 500,
    },
}


def _redact_url_query(url: str) -> str:
    return _REDACT_KEY_RE.sub(r"\1***", url)


def census_ingest_log_path() -> Path:
    from app.config import get_settings

    return Path(get_settings().data_dir) / "logs" / "census_ingest.ndjson"


def _append_census_ingest_log(record: dict[str, Any]) -> None:
    """Append one NDJSON line describing Census/TIGER samples for debugging."""
    log_path = census_ingest_log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"received_at": datetime.now(UTC).isoformat(), **record}
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, default=str) + "\n")
    logger.info(
        "census ingest sample logged geo_type=%s source=%s path=%s",
        record.get("geo_type"),
        record.get("source"),
        log_path,
    )


def _log_acs_first_row(
    *,
    geo_level: GeoLevel,
    state_fips: str,
    vintage: int,
    request_url: str,
    header: list[str],
    records: list[list[Any]],
) -> None:
    if not records:
        _append_census_ingest_log(
            {
                "phase": "census_ingest",
                "source": "census_acs5",
                "geo_type": geo_level,
                "state_fips": state_fips,
                "vintage": vintage,
                "request_url": _redact_url_query(request_url),
                "row_count": 0,
                "first_row_raw": None,
            }
        )
        return

    first_raw = dict(zip(header, records[0], strict=True))
    geoid = _acs_geoid_from_row(first_raw, geo_level)
    parsed: dict[str, int | None] = {
        name: parse_acs_value(first_raw.get(code))
        for code, name in ACS_VARIABLES.items()
    }
    _append_census_ingest_log(
        {
            "phase": "census_ingest",
            "source": "census_acs5",
            "geo_type": geo_level,
            "state_fips": state_fips,
            "vintage": vintage,
            "request_url": _redact_url_query(request_url),
            "row_count": len(records),
            "column_count": len(header),
            "first_row_raw": first_raw,
            "first_row_geoid": geoid,
            "first_row_parsed": parsed,
        }
    )


def _log_tiger_first_feature(
    *,
    geo_level: GeoLevel,
    state_fips: str,
    feature: dict[str, Any],
) -> None:
    props = feature.get("properties") or {}
    geometry = feature.get("geometry") or {}
    _append_census_ingest_log(
        {
            "phase": "census_ingest",
            "source": "tigerweb",
            "geo_type": geo_level,
            "state_fips": state_fips,
            "first_feature_properties": props,
            "geometry_type": geometry.get("type"),
        }
    )


def parse_acs_value(raw: Any) -> int | None:
    """Parse ACS estimate; treat Census negative sentinels as missing."""
    if raw in (None, "", "null", "-"):
        return None
    try:
        val = int(float(raw))
    except (TypeError, ValueError):
        return None
    if val < 0:
        return None
    return val


@dataclass
class GeoIngestStats:
    total: int = 0
    loaded: int = 0
    skipped: int = 0
    indicators_loaded: int = 0


@dataclass
class CensusIngestStats:
    state_fips: str
    vintage: int
    tracts_total: int = 0
    tracts_loaded: int = 0
    tracts_skipped: int = 0
    indicators_loaded: int = 0
    counties: GeoIngestStats = field(default_factory=GeoIngestStats)
    tracts: GeoIngestStats = field(default_factory=GeoIngestStats)
    block_groups: GeoIngestStats = field(default_factory=GeoIngestStats)
    dry_run: bool = False
    completeness_warnings: list[str] = field(default_factory=list)


def tiger_expected_count(
    client: httpx.Client, state_fips: str, geo_level: GeoLevel
) -> int:
    """Return live TIGER feature count for a state + geography level."""
    cfg = _TIGER_CONFIG[geo_level]
    resp = client.get(
        cfg["url"],
        params={
            "where": f"STATE='{state_fips}'",
            "returnCountOnly": "true",
            "f": "json",
        },
        timeout=120,
    )
    resp.raise_for_status()
    return int(resp.json().get("count") or 0)


def _fetch_tiger_features(
    client: httpx.Client,
    state_fips: str,
    geo_level: GeoLevel,
    *,
    verbose: bool = False,
) -> Iterable[dict[str, Any]]:
    cfg = _TIGER_CONFIG[geo_level]
    offset = 0
    page_size = int(cfg["page_size"])
    while True:
        params = {
            "where": f"STATE='{state_fips}'",
            "outFields": cfg["out_fields"],
            "outSR": "4326",
            "f": "geojson",
            "resultOffset": offset,
            "resultRecordCount": page_size,
        }
        resp = client.get(cfg["url"], params=params, timeout=120)
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("error"):
            raise RuntimeError(
                f"TIGERweb query failed for {geo_level}: {payload['error']!s}"
            )
        features = payload.get("features") or []
        if verbose and offset == 0:
            logger.info(
                "TIGER %s state_fips=%s features=%s",
                geo_level,
                state_fips,
                len(features),
            )
        if offset == 0 and features:
            _log_tiger_first_feature(
                geo_level=geo_level,
                state_fips=state_fips,
                feature=features[0],
            )
        if not features:
            return
        yield from features
        if len(features) < page_size:
            return
        offset += page_size


def _acs_geoid_from_row(row: dict[str, Any], geo_level: GeoLevel) -> str:
    if geo_level == "county":
        return row["state"] + row["county"]
    if geo_level == "tract":
        return row["state"] + row["county"] + row["tract"]
    return row["state"] + row["county"] + row["tract"] + row["block group"]


def _acs_request_params(
    state_fips: str,
    geo_level: GeoLevel,
    variables: str,
    *,
    api_key: str = "",
) -> list[tuple[str, str]]:
    """Build Census ACS query params.

    Block groups require the full state→county→tract hierarchy in ``in`` clauses;
    ``in=state:XX`` alone returns HTTP 400 for ``for=block group:*``.
    """
    acs_for = {
        "county": "county:*",
        "tract": "tract:*",
        "block group": "block group:*",
    }[geo_level]
    params: list[tuple[str, str]] = [
        ("get", variables),
        ("for", acs_for),
        ("in", f"state:{state_fips}"),
    ]
    if geo_level == "block group":
        params.extend([("in", "county:*"), ("in", "tract:*")])
    if api_key:
        params.append(("key", api_key))
    return params


def _fetch_acs(
    client: httpx.Client,
    state_fips: str,
    vintage: int,
    geo_level: GeoLevel,
    *,
    verbose: bool = False,
) -> dict[str, dict[str, int | None]]:
    base = f"https://api.census.gov/data/{vintage}/acs/acs5"
    variables = ",".join(["NAME", *ACS_VARIABLES.keys()])
    api_key = (os.environ.get("CENSUS_API_KEY") or "").strip()
    params = _acs_request_params(state_fips, geo_level, variables, api_key=api_key)
    resp = client.get(base, params=params, timeout=180)
    try:
        resp.raise_for_status()
    except httpx.HTTPStatusError as exc:
        detail = (exc.response.text or "").strip()[:500]
        raise RuntimeError(
            f"Census ACS {geo_level} request failed ({exc.response.status_code}): {detail}"
        ) from exc
    ctype = (resp.headers.get("content-type") or "").lower()
    if "json" not in ctype:
        raise RuntimeError(
            "Census ACS returned non-JSON (often missing_key redirect). "
            "Set CENSUS_API_KEY in the process environment."
        )
    rows = resp.json()
    if verbose:
        logger.info(
            "ACS %s state_fips=%s vintage=%s rows=%s",
            geo_level,
            state_fips,
            vintage,
            len(rows),
        )
    header, *records = rows
    _log_acs_first_row(
        geo_level=geo_level,
        state_fips=state_fips,
        vintage=vintage,
        request_url=str(resp.url),
        header=header,
        records=records,
    )
    out: dict[str, dict[str, int | None]] = {}
    for record in records:
        row = dict(zip(header, record, strict=True))
        geoid = _acs_geoid_from_row(row, geo_level)
        indicators: dict[str, int | None] = {}
        for code, name in ACS_VARIABLES.items():
            indicators[name] = parse_acs_value(row.get(code))
        out[geoid] = indicators
    return out


def build_source_from_acs_raw(raw: dict[str, int | None]) -> dict[str, Any]:
    """Map ACS human-readable keys to source count columns (no derived metrics)."""
    under_18_keys = [
        "male_under_5", "male_5_9", "male_10_14", "male_15_17",
        "female_under_5", "female_5_9", "female_10_14", "female_15_17",
    ]
    age_65_plus_keys = [
        "male_65_66", "male_67_69", "male_70_74", "male_75_79", "male_80_84", "male_85_plus",
        "female_65_66", "female_67_69", "female_70_74", "female_75_79", "female_80_84", "female_85_plus",
    ]
    disability_keys = [
        "disab_male_under_5", "disab_male_5_17", "disab_male_18_34",
        "disab_male_35_64", "disab_male_65_74", "disab_male_75_plus",
        "disab_female_under_5", "disab_female_5_17", "disab_female_18_34",
        "disab_female_35_64", "disab_female_65_74", "disab_female_75_plus",
    ]

    def _bucket(keys: list[str]) -> int | None:
        values = [raw.get(k) for k in keys]
        if all(v is None for v in values):
            return None
        return sum(v or 0 for v in values)

    population = raw.get("population")
    if population is not None and population <= 0:
        population = None
    median_income = raw.get("median_household_income")
    if median_income is not None and median_income <= 0:
        median_income = None

    below_poverty = raw.get("below_poverty")
    if below_poverty is not None and below_poverty < 0:
        below_poverty = None
    poverty_universe = raw.get("poverty_universe")
    if poverty_universe is not None and poverty_universe <= 0:
        poverty_universe = None

    households_total = raw.get("households_total")
    if households_total is not None and households_total <= 0:
        households_total = None
    households_no_vehicle = raw.get("households_no_vehicle")
    if households_no_vehicle is not None and households_no_vehicle <= 0:
        households_no_vehicle = None

    disability_universe = raw.get("disability_universe")
    if disability_universe is not None and disability_universe <= 0:
        disability_universe = None
    veteran = raw.get("veteran")
    if veteran is not None and veteran < 0:
        veteran = None
    veteran_universe = raw.get("veteran_universe")
    if veteran_universe is not None and veteran_universe <= 0:
        veteran_universe = None

    return {
        "population_count": population,
        "median_household_income_usd": median_income,
        "below_poverty_count": below_poverty,
        "poverty_universe_count": poverty_universe,
        "households_no_vehicle_count": households_no_vehicle,
        "households_total_count": households_total,
        "population_under_18_count": _bucket(under_18_keys),
        "population_65_plus_count": _bucket(age_65_plus_keys),
        "population_with_disability_count": _bucket(disability_keys),
        "disability_universe_count": disability_universe,
        "veteran_count": veteran,
        "veteran_universe_count": veteran_universe,
    }


def derive_indicator_payload(raw: dict[str, int | None]) -> dict[str, Any]:
    """Legacy wrapper — returns source counts only for backward compat in tests."""
    return build_source_from_acs_raw(raw)


def _upsert_geography(
    db: Session,
    *,
    geoid: str,
    geo_type: GeoLevel,
    state_fips: str,
    name: str | None,
    vintage: int,
    geom_geojson: dict[str, Any] | None,
    include_geometry: bool,
) -> tuple[uuid.UUID, bool]:
    """Returns (id, was_new)."""
    existing_id = db.execute(
        select(models.CensusGeography.id).where(
            models.CensusGeography.geoid == geoid,
            models.CensusGeography.geo_type == geo_type,
            models.CensusGeography.vintage == vintage,
        )
    ).scalar_one_or_none()

    if existing_id is not None:
        if include_geometry and geom_geojson is not None:
            db.execute(
                text(
                    """
                    UPDATE census_geographies
                       SET name = :name,
                           state_fips = :state_fips,
                           geom = ST_Multi(ST_GeomFromGeoJSON(:gj))::geometry(MultiPolygon, 4326)
                     WHERE id = :id
                    """
                ),
                {
                    "name": name,
                    "state_fips": state_fips,
                    "gj": json.dumps(geom_geojson),
                    "id": existing_id,
                },
            )
        else:
            db.execute(
                text(
                    """
                    UPDATE census_geographies
                       SET name = :name, state_fips = :state_fips
                     WHERE id = :id
                    """
                ),
                {"name": name, "state_fips": state_fips, "id": existing_id},
            )
        return existing_id, False

    new_id = uuid.uuid4()
    if geom_geojson is not None:
        db.execute(
            text(
                """
                INSERT INTO census_geographies (id, geoid, geo_type, state_fips, name, vintage, geom)
                VALUES (
                    :id, :geoid, :geo_type, :state_fips, :name, :vintage,
                    ST_Multi(ST_GeomFromGeoJSON(:gj))::geometry(MultiPolygon, 4326)
                )
                """
            ),
            {
                "id": new_id,
                "geoid": geoid,
                "geo_type": geo_type,
                "state_fips": state_fips,
                "name": name,
                "vintage": vintage,
                "gj": json.dumps(geom_geojson),
            },
        )
    else:
        db.execute(
            text(
                """
                INSERT INTO census_geographies (id, geoid, geo_type, state_fips, name, vintage, geom)
                VALUES (:id, :geoid, :geo_type, :state_fips, :name, :vintage, NULL)
                """
            ),
            {
                "id": new_id,
                "geoid": geoid,
                "geo_type": geo_type,
                "state_fips": state_fips,
                "name": name,
                "vintage": vintage,
            },
        )
    return new_id, True


def _upsert_indicator(
    db: Session,
    *,
    geography_id: uuid.UUID,
    state_fips: str,
    vintage: int,
    source: dict[str, Any],
    source_payload: dict[str, Any] | None,
    source_ingested_at: datetime,
) -> None:
    existing = db.execute(
        select(models.CensusIndicator.id).where(
            models.CensusIndicator.census_geography_id == geography_id,
            models.CensusIndicator.vintage == vintage,
            models.CensusIndicator.source == "acs5",
        )
    ).scalar_one_or_none()

    payload_json = json.dumps(source_payload) if source_payload else None
    params = {
        **source,
        "state_fips": state_fips,
        "source_ingested_at": source_ingested_at,
        "source_payload": payload_json,
    }

    if existing is not None:
        db.execute(
            text(
                """
                UPDATE census_indicators
                   SET state_fips = :state_fips,
                       population_count = :population_count,
                       median_household_income_usd = :median_household_income_usd,
                       below_poverty_count = :below_poverty_count,
                       poverty_universe_count = :poverty_universe_count,
                       households_no_vehicle_count = :households_no_vehicle_count,
                       households_total_count = :households_total_count,
                       population_under_18_count = :population_under_18_count,
                       population_65_plus_count = :population_65_plus_count,
                       population_with_disability_count = :population_with_disability_count,
                       disability_universe_count = :disability_universe_count,
                       veteran_count = :veteran_count,
                       veteran_universe_count = :veteran_universe_count,
                       source_ingested_at = :source_ingested_at,
                       source_payload = CAST(:source_payload AS jsonb)
                 WHERE id = :id
                """
            ),
            {**params, "id": existing},
        )
        return

    db.execute(
        text(
            """
            INSERT INTO census_indicators (
                id, census_geography_id, state_fips, vintage, source,
                population_count, median_household_income_usd,
                below_poverty_count, poverty_universe_count,
                households_no_vehicle_count, households_total_count,
                population_under_18_count, population_65_plus_count,
                population_with_disability_count, disability_universe_count,
                veteran_count, veteran_universe_count,
                source_ingested_at, source_payload, underserved_flag
            ) VALUES (
                :id, :geography_id, :state_fips, :vintage, 'acs5',
                :population_count, :median_household_income_usd,
                :below_poverty_count, :poverty_universe_count,
                :households_no_vehicle_count, :households_total_count,
                :population_under_18_count, :population_65_plus_count,
                :population_with_disability_count, :disability_universe_count,
                :veteran_count, :veteran_universe_count,
                :source_ingested_at, CAST(:source_payload AS jsonb), false
            )
            """
        ),
        {
            "id": uuid.uuid4(),
            "geography_id": geography_id,
            "vintage": vintage,
            **params,
        },
    )


def _ingest_geo_level(
    session: Session,
    client: httpx.Client,
    *,
    state_fips: str,
    vintage: int,
    geo_level: GeoLevel,
    acs: dict[str, dict[str, int | None]],
    overwrite: bool,
    include_geometry: bool,
    limit: int | None,
    geo_stats: GeoIngestStats,
    on_progress: Callable[[str, int, int], None] | None = None,
) -> None:
    for feature in _fetch_tiger_features(client, state_fips, geo_level):
        props = feature.get("properties") or {}
        geoid = str(props.get("GEOID") or "").strip()
        geometry = feature.get("geometry")
        if not geoid:
            continue
        geo_stats.total += 1
        if not overwrite:
            existing = session.execute(
                select(models.CensusGeography.id).where(
                    models.CensusGeography.geoid == geoid,
                    models.CensusGeography.geo_type == geo_level,
                    models.CensusGeography.vintage == vintage,
                )
            ).scalar_one_or_none()
            if existing is not None:
                geo_stats.skipped += 1
                continue

        geo_id, was_new = _upsert_geography(
            session,
            geoid=geoid,
            geo_type=geo_level,
            state_fips=state_fips,
            name=props.get("NAME"),
            vintage=vintage,
            geom_geojson=geometry if include_geometry else None,
            include_geometry=include_geometry,
        )
        if was_new:
            geo_stats.loaded += 1
        raw = acs.get(geoid)
        if raw is not None:
            from app.config import get_settings

            settings = get_settings()
            source_payload = raw if settings.census_retain_source_payload else None
            _upsert_indicator(
                session,
                geography_id=geo_id,
                state_fips=state_fips,
                vintage=vintage,
                source=build_source_from_acs_raw(raw),
                source_payload=source_payload,
                source_ingested_at=datetime.now(UTC),
            )
            geo_stats.indicators_loaded += 1
        if geo_stats.total % 200 == 0:
            session.commit()
            if on_progress is not None:
                on_progress(geo_level, geo_stats.total, geo_stats.loaded)
        if limit and geo_stats.total >= limit:
            break


def ensure_block_groups_loaded(
    db: Session,
    *,
    state_fips: str,
    vintage: int,
    overwrite_incomplete: bool = True,
) -> int:
    """Load block groups + ACS if missing or incomplete for state/vintage."""
    state_fips = state_fips.strip().zfill(2)
    row = db.execute(
        text(
            """
            SELECT COUNT(*)::int AS n
              FROM census_geographies
             WHERE state_fips = :state_fips
               AND geo_type = 'block group'
               AND vintage = :vintage
               AND geom IS NOT NULL
            """
        ),
        {"state_fips": state_fips, "vintage": vintage},
    ).one()
    existing = int(row.n or 0)
    expected = KANSAS_EXPECTED_COUNTS.get("block group") if state_fips == "20" else None
    if existing and (not overwrite_incomplete or expected is None or existing >= expected):
        return existing

    with httpx.Client(follow_redirects=True, timeout=180) as client:
        if expected is None:
            expected = tiger_expected_count(client, state_fips, "block group")
        acs = _fetch_acs(client, state_fips, vintage, "block group")
        stats = GeoIngestStats()
        _ingest_geo_level(
            db,
            client,
            state_fips=state_fips,
            vintage=vintage,
            geo_level="block group",
            acs=acs,
            overwrite=True,
            include_geometry=True,
            limit=None,
            geo_stats=stats,
        )
        db.commit()
    return int(
        db.execute(
            text(
                """
                SELECT COUNT(*)::int FROM census_geographies
                 WHERE state_fips = :state_fips
                   AND geo_type = 'block group'
                   AND vintage = :vintage
                   AND geom IS NOT NULL
                """
            ),
            {"state_fips": state_fips, "vintage": vintage},
        ).scalar_one()
        or 0
    )


def purge_census_data(
    db: Session,
    *,
    state_fips: str,
    vintage: int,
) -> dict[str, int]:
    """Delete loaded census geometry + ACS demographics for one state + vintage.

    Removes ``census_indicators`` for the state/vintage geographies, then drops
    the ``census_geographies`` rows for that vintage.

    Health indicators (CDC PLACES) FK onto census geometry with ``ON DELETE
    CASCADE``, so naively dropping the geometry would destroy unrelated health
    data. To honor "remove the census geometry, but leave CDC data untouched" we
    first **re-anchor** any health rows on this vintage's geographies onto the
    newest same-geoid/geo-type geography of a *different* vintage (skipping any
    move that would collide with an existing health row). A geography with no
    such alternative still has a health child afterwards and is left in place so
    its CDC data survives. The caller commits.
    """
    state_fips = str(state_fips).zfill(2)
    geo_ids = [
        row[0]
        for row in db.execute(
            select(models.CensusGeography.id).where(
                models.CensusGeography.state_fips == state_fips,
                models.CensusGeography.vintage == vintage,
            )
        ).all()
    ]
    if not geo_ids:
        return {
            "indicators_deleted": 0,
            "geographies_deleted": 0,
            "health_reanchored": 0,
        }

    indicators_deleted = (
        db.query(models.CensusIndicator)
        .filter(models.CensusIndicator.census_geography_id.in_(geo_ids))
        .delete(synchronize_session=False)
    )

    # Re-anchor CDC health onto an equivalent geography of another vintage so
    # the geometry for this vintage can be dropped without cascading health away.
    health_reanchored = db.execute(
        text(
            """
            UPDATE health_indicators hi
               SET census_geography_id = keep.id
              FROM census_geographies old
              JOIN LATERAL (
                    SELECT ng.id
                      FROM census_geographies ng
                     WHERE ng.geoid = old.geoid
                       AND ng.geo_type = old.geo_type
                       AND ng.vintage <> old.vintage
                     ORDER BY ng.vintage DESC
                     LIMIT 1
              ) keep ON true
             WHERE hi.census_geography_id = old.id
               AND old.state_fips = :state_fips
               AND old.vintage = :vintage
               AND NOT EXISTS (
                    SELECT 1
                      FROM health_indicators ex
                     WHERE ex.census_geography_id = keep.id
                       AND ex.vintage = hi.vintage
                       AND ex.source = hi.source
               )
            """
        ),
        {"state_fips": state_fips, "vintage": vintage},
    ).rowcount

    # Drop geometry rows for this vintage that have no remaining health child
    # (those without an alternate-vintage home keep their CDC data and stay).
    health_geo_ids = {
        row[0]
        for row in db.execute(
            select(models.HealthIndicator.census_geography_id).where(
                models.HealthIndicator.census_geography_id.in_(geo_ids)
            )
        ).all()
    }
    deletable_geo_ids = [gid for gid in geo_ids if gid not in health_geo_ids]
    geographies_deleted = 0
    if deletable_geo_ids:
        geographies_deleted = (
            db.query(models.CensusGeography)
            .filter(models.CensusGeography.id.in_(deletable_geo_ids))
            .delete(synchronize_session=False)
        )

    return {
        "indicators_deleted": int(indicators_deleted or 0),
        "geographies_deleted": int(geographies_deleted or 0),
        "health_reanchored": int(health_reanchored or 0),
    }


def get_county_demographics(
    db: Session,
    *,
    county_fips: str,
    vintage: int,
) -> dict[str, Any] | None:
    """Return ACS county-level indicators (direct estimates, not tract rollups)."""
    county_fips = county_fips.strip().zfill(5)
    row = db.execute(
        text(
            """
            SELECT cg.geoid,
                   cg.name,
                   cg.state_fips,
                   ci.population_count AS population,
                   ci.households_total_count AS households_total,
                   ci.median_household_income_usd AS median_household_income,
                   ci.pct_population_under_18 AS pct_age_under_18,
                   ci.pct_population_18_64 AS pct_age_18_64,
                   ci.pct_population_65_plus AS pct_age_65_plus,
                   ci.pct_below_poverty,
                   ci.pct_households_no_vehicle AS pct_no_vehicle,
                   ci.mobility_need_score,
                   (
                     SELECT SUM(COALESCE(cti.population_count, 0) * hi.health_burden_score)
                            / NULLIF(SUM(COALESCE(cti.population_count, 0)), 0)
                       FROM census_geographies ctg
                       JOIN census_indicators cti
                         ON cti.census_geography_id = ctg.id
                        AND cti.vintage = :vintage
                       JOIN LATERAL (
                         SELECT health_burden_score
                           FROM health_indicators
                          WHERE census_geography_id = ctg.id
                          ORDER BY vintage DESC
                          LIMIT 1
                       ) hi ON true
                      WHERE ctg.geo_type = 'tract'
                        AND ctg.vintage = :vintage
                        AND LEFT(ctg.geoid, 5) = :county_fips
                   ) AS health_burden_score
              FROM census_geographies cg
              JOIN census_indicators ci
                ON ci.census_geography_id = cg.id
               AND ci.vintage = :vintage
             WHERE cg.geo_type = 'county'
               AND cg.geoid = :county_fips
               AND cg.vintage = :vintage
            """
        ),
        {"county_fips": county_fips, "vintage": vintage},
    ).mappings().first()
    return dict(row) if row else None


def get_geography_demographics(
    db: Session,
    *,
    geoid: str,
    vintage: int,
    geo_type: GeoLevel = "tract",
) -> dict[str, Any] | None:
    row = db.execute(
        text(
            """
            SELECT cg.geoid,
                   cg.geo_type,
                   cg.name,
                   cg.state_fips,
                   ci.source,
                   ci.population_count AS population,
                   ci.median_household_income_usd AS median_household_income,
                   ci.pct_population_under_18 AS pct_age_under_18,
                   ci.pct_population_18_64 AS pct_age_18_64,
                   ci.pct_population_65_plus AS pct_age_65_plus,
                   ci.pct_households_no_vehicle AS pct_no_vehicle,
                   ci.pct_below_poverty,
                   ci.mobility_need_score,
                   ci.underserved_flag,
                   ci.source_payload AS raw,
                   ci.population_count,
                   ci.median_household_income_usd,
                   ci.below_poverty_count,
                   ci.poverty_universe_count,
                   ci.households_no_vehicle_count,
                   ci.households_total_count,
                   ci.population_under_18_count,
                   ci.population_65_plus_count,
                   ci.pct_population_under_18,
                   ci.pct_population_18_64,
                   ci.pct_population_65_plus,
                   ci.pct_households_no_vehicle,
                   ci.population_density_per_km2,
                   ci.derived_at
              FROM census_geographies cg
              JOIN census_indicators ci
                ON ci.census_geography_id = cg.id
               AND ci.vintage = :vintage
             WHERE cg.geo_type = :geo_type
               AND cg.geoid = :geoid
               AND cg.vintage = :vintage
            """
        ),
        {"geoid": geoid.strip(), "vintage": vintage, "geo_type": geo_type},
    ).mappings().first()
    if row is None:
        return None
    payload = dict(row)
    payload["vintage"] = vintage
    return payload


def ingest_state(
    *,
    state_fips: str,
    vintage: int,
    overwrite: bool = True,
    include_geometry: bool = True,
    dry_run: bool = False,
    limit: int | None = None,
    verbose: bool = False,
    on_progress: Callable[[int, int], None] | None = None,
) -> CensusIngestStats:
    """Load county, tract, and block-group polygons + ACS for ``state_fips``."""
    state_fips = state_fips.strip().zfill(2)
    stats = CensusIngestStats(state_fips=state_fips, vintage=vintage, dry_run=dry_run)
    _append_census_ingest_log(
        {
            "phase": "census_ingest",
            "source": "census_ingest",
            "event": "start",
            "state_fips": state_fips,
            "vintage": vintage,
            "dry_run": dry_run,
            "log_path": str(census_ingest_log_path()),
        }
    )

    with httpx.Client(follow_redirects=True, timeout=180) as client:
        acs_by_level = {
            level: _fetch_acs(client, state_fips, vintage, level, verbose=verbose)
            for level in ("county", "tract", "block group")
        }
        if dry_run:
            dry_map = {
                "county": stats.counties,
                "tract": stats.tracts,
                "block group": stats.block_groups,
            }
            for level, geo_stats in dry_map.items():
                features = list(_fetch_tiger_features(client, state_fips, level))  # type: ignore[arg-type]
                geo_stats.total = len(features)
                geo_stats.indicators_loaded = sum(
                    1
                    for f in features
                    if (f.get("properties") or {}).get("GEOID") in acs_by_level[level]  # type: ignore[index]
                )
            stats.tracts_total = stats.tracts.total
            stats.indicators_loaded = (
                stats.counties.indicators_loaded
                + stats.tracts.indicators_loaded
                + stats.block_groups.indicators_loaded
            )
            return stats

        session = SessionLocal()
        try:
            level_map: list[tuple[GeoLevel, GeoIngestStats]] = [
                ("county", stats.counties),
                ("tract", stats.tracts),
                ("block group", stats.block_groups),
            ]
            for geo_level, geo_stats in level_map:
                level_limit = limit if geo_level == "tract" else None

                def _progress(level: str, total: int, loaded: int) -> None:
                    if on_progress is not None and level == "tract":
                        on_progress(total, loaded)

                _ingest_geo_level(
                    session,
                    client,
                    state_fips=state_fips,
                    vintage=vintage,
                    geo_level=geo_level,
                    acs=acs_by_level[geo_level],
                    overwrite=overwrite,
                    include_geometry=include_geometry,
                    limit=level_limit,
                    geo_stats=geo_stats,
                    on_progress=_progress,
                )
            session.commit()
            from app.services.census_derive import derive_census_indicators_for_state

            derive_census_indicators_for_state(session, state_fips=state_fips, vintage=vintage)
        finally:
            session.close()

    stats.tracts_total = stats.tracts.total
    stats.tracts_loaded = stats.tracts.loaded
    stats.tracts_skipped = stats.tracts.skipped
    stats.indicators_loaded = (
        stats.counties.indicators_loaded
        + stats.tracts.indicators_loaded
        + stats.block_groups.indicators_loaded
    )

    for geo_level, geo_stats in [
        ("county", stats.counties),
        ("tract", stats.tracts),
        ("block group", stats.block_groups),
    ]:
        expected = KANSAS_EXPECTED_COUNTS.get(geo_level) if state_fips == "20" else None
        if expected is not None and geo_stats.total < expected:
            stats.completeness_warnings.append(
                f"{geo_level}: loaded {geo_stats.total}, expected {expected} for Kansas"
            )
        if geo_stats.total > 0 and geo_stats.indicators_loaded < geo_stats.total:
            stats.completeness_warnings.append(
                f"{geo_level}: {geo_stats.total - geo_stats.indicators_loaded} geographies missing ACS indicators"
            )

    return stats


# Backward-compatible aliases for tract-only callers
def _fetch_tracts(
    client: httpx.Client, state_fips: str, *, verbose: bool = False
) -> Iterable[dict[str, Any]]:
    return _fetch_tiger_features(client, state_fips, "tract", verbose=verbose)
