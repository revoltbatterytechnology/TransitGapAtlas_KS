"""CDC PLACES tract-level health indicator ingest (source values only)."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.db import models

logger = logging.getLogger(__name__)

PLACES_GIS_DATASETS: dict[int, str] = {
    2020: "ib3w-k9rq",
    2021: "mb5y-ytti",
    2022: "shc3-fzig",
    2023: "hky2-3tpn",
    2024: "k9zj-b28y",
    2025: "yjkw-uj5s",
}

PLACES_MEASURES: dict[str, str] = {
    "DIABETES": "adult_diabetes_prevalence_pct",
    "OBESITY": "adult_obesity_prevalence_pct",
    "BPHIGH": "adult_high_blood_pressure_prevalence_pct",
    "ACCESS2": "adult_no_health_insurance_prevalence_pct",
    "DISABILITY": "adult_disability_prevalence_pct",
    "MHLTH": "adult_frequent_mental_distress_prevalence_pct",
}

PLACES_MEASURE_WIDE_COLUMNS: dict[str, str] = {
    measure_id: f"{measure_id.lower()}_crudeprev"
    for measure_id in PLACES_MEASURES
}


def _state_abbr(state_fips: str) -> str:
    from app.constants.us_states import find_state_by_fips

    ref = find_state_by_fips(state_fips.zfill(2))
    if ref is None:
        raise ValueError(f"unknown state_fips: {state_fips!r}")
    return ref.code


def _places_dataset_id(release_year: int) -> str:
    dataset_id = PLACES_GIS_DATASETS.get(release_year)
    if dataset_id is None:
        supported = ", ".join(str(y) for y in sorted(PLACES_GIS_DATASETS))
        raise ValueError(
            f"unsupported PLACES release year {release_year}; supported: {supported}"
        )
    return dataset_id


def fetch_places_rows(
    client: httpx.Client,
    *,
    state_fips: str,
    release_year: int,
) -> list[dict[str, Any]]:
    abbr = _state_abbr(state_fips)
    dataset_id = _places_dataset_id(release_year)
    url = f"https://data.cdc.gov/resource/{dataset_id}.json"
    params = {
        "$where": f"stateabbr='{abbr}'",
        "$limit": 50000,
    }
    resp = client.get(url, params=params, timeout=120)
    resp.raise_for_status()
    rows = resp.json()
    if not isinstance(rows, list):
        raise ValueError(f"unexpected PLACES response for release {release_year}")
    return rows


def build_source_from_places_rows(rows: list[dict[str, Any]]) -> dict[str, dict[str, float | None]]:
    out: dict[str, dict[str, float | None]] = {}
    for row in rows:
        geoid = str(row.get("tractfips") or row.get("locationid") or "").strip()
        if not geoid:
            continue
        bucket: dict[str, float | None] = {}
        for measure_id, col_name in PLACES_MEASURES.items():
            wide_col = PLACES_MEASURE_WIDE_COLUMNS[measure_id]
            raw = row.get(wide_col)
            if raw in (None, "", "."):
                bucket[col_name] = None
                continue
            try:
                bucket[col_name] = float(raw)
            except (TypeError, ValueError):
                bucket[col_name] = None
        out[geoid] = bucket
    return out


def ingest_places_for_state(
    db: Session,
    *,
    state_fips: str,
    release_year: int,
    retain_source_payload: bool = False,
) -> dict[str, int]:
    state_fips = state_fips.zfill(2)
    now = datetime.now(UTC)
    written = 0
    skipped = 0

    with httpx.Client(follow_redirects=True) as client:
        rows = fetch_places_rows(client, state_fips=state_fips, release_year=release_year)
    by_geoid = build_source_from_places_rows(rows)

    for geoid, measures in by_geoid.items():
        geo = db.scalar(
            select(models.CensusGeography.id).where(
                models.CensusGeography.geoid == geoid,
                models.CensusGeography.geo_type == "tract",
                models.CensusGeography.state_fips == state_fips,
            )
        )
        if geo is None:
            skipped += 1
            continue

        payload: dict[str, Any] = {
            "id": uuid.uuid4(),
            "geo_id": geo,
            "state_fips": state_fips,
            "vintage": release_year,
            "places_release_year": release_year,
            "places_data_version": f"cdc_places_gis_{_places_dataset_id(release_year)}",
            "source_ingested_at": now,
            **{col: measures.get(col) for col in PLACES_MEASURES.values()},
            "source_payload": measures if retain_source_payload else None,
        }
        db.execute(
            text(
                """
                INSERT INTO health_indicators (
                    id, census_geography_id, state_fips, vintage, source,
                    places_release_year, places_data_version,
                    adult_diabetes_prevalence_pct,
                    adult_obesity_prevalence_pct,
                    adult_high_blood_pressure_prevalence_pct,
                    adult_no_health_insurance_prevalence_pct,
                    adult_disability_prevalence_pct,
                    adult_frequent_mental_distress_prevalence_pct,
                    source_payload, source_ingested_at
                ) VALUES (
                    :id, :geo_id, :state_fips, :vintage, 'cdc_places',
                    :places_release_year, :places_data_version,
                    :adult_diabetes_prevalence_pct,
                    :adult_obesity_prevalence_pct,
                    :adult_high_blood_pressure_prevalence_pct,
                    :adult_no_health_insurance_prevalence_pct,
                    :adult_disability_prevalence_pct,
                    :adult_frequent_mental_distress_prevalence_pct,
                    CAST(:source_payload AS jsonb), :source_ingested_at
                )
                ON CONFLICT (census_geography_id, vintage, source)
                DO UPDATE SET
                    state_fips = EXCLUDED.state_fips,
                    places_release_year = EXCLUDED.places_release_year,
                    places_data_version = EXCLUDED.places_data_version,
                    adult_diabetes_prevalence_pct = EXCLUDED.adult_diabetes_prevalence_pct,
                    adult_obesity_prevalence_pct = EXCLUDED.adult_obesity_prevalence_pct,
                    adult_high_blood_pressure_prevalence_pct = EXCLUDED.adult_high_blood_pressure_prevalence_pct,
                    adult_no_health_insurance_prevalence_pct = EXCLUDED.adult_no_health_insurance_prevalence_pct,
                    adult_disability_prevalence_pct = EXCLUDED.adult_disability_prevalence_pct,
                    adult_frequent_mental_distress_prevalence_pct = EXCLUDED.adult_frequent_mental_distress_prevalence_pct,
                    source_payload = EXCLUDED.source_payload,
                    source_ingested_at = EXCLUDED.source_ingested_at
                """
            ),
            {
                **payload,
                "adult_diabetes_prevalence_pct": measures.get("adult_diabetes_prevalence_pct"),
                "adult_obesity_prevalence_pct": measures.get("adult_obesity_prevalence_pct"),
                "adult_high_blood_pressure_prevalence_pct": measures.get(
                    "adult_high_blood_pressure_prevalence_pct"
                ),
                "adult_no_health_insurance_prevalence_pct": measures.get(
                    "adult_no_health_insurance_prevalence_pct"
                ),
                "adult_disability_prevalence_pct": measures.get("adult_disability_prevalence_pct"),
                "adult_frequent_mental_distress_prevalence_pct": measures.get(
                    "adult_frequent_mental_distress_prevalence_pct"
                ),
                "source_payload": None if not retain_source_payload else measures,
            },
        )
        written += 1

    db.commit()
    return {"written": written, "skipped": skipped, "fetched_rows": len(rows)}


def delete_places_ingest_job_data(
    db: Session,
    *,
    job_id: uuid.UUID,
    kind: str,
    status: str,
    params: dict[str, Any],
    scope: dict[str, Any],
) -> dict[str, int]:
    del job_id
    if kind != "places_ingest":
        raise ValueError("not a places ingest job")
    if status in ("running", "queued"):
        raise ValueError("job is still active")

    state_fips = str(params.get("state_fips") or scope.get("state_fips") or "").strip().zfill(2)
    release_year = params.get("release_year")
    if not state_fips or release_year is None:
        raise ValueError("job has no state_fips or release_year")

    result = db.execute(
        text(
            """
            DELETE FROM health_indicators
             WHERE state_fips = :state_fips
               AND vintage = :release_year
               AND source = 'cdc_places'
            """
        ),
        {"state_fips": state_fips, "release_year": int(release_year)},
    )
    return {"indicators_deleted": int(result.rowcount or 0)}
