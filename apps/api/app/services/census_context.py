"""Census context loader for AI Insight runs.

Responsibilities:

* ``load_census_rows`` — read intersecting rows from ``census_geographies`` +
  ``census_indicators`` for the supplied bbox + vintage. This is the primary
  source for KPI computation (Need / Equity / Accessibility).
* ``summarize_census_rows`` — produce a compact NDJSON-friendly summary used
  by the insights run logger (tract counts, aggregates, sample rows).
* ``probe_census_api`` — optional diagnostic call to ACS5 mirroring the
  ingest audit shape. Logged only; KPIs still come from PostGIS.

Kept separate from ``kpi_engine.py`` so the insights orchestrator can run the
load + log step immediately after OSM, before scores are computed.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import models
from app.services.ingest_source_audit import audit_census_acs_kansas_commute
from app.services.census_ingest import KANSAS_EXPECTED_COUNTS
from app.services.need_score import composite_need, composite_need_sql

logger = logging.getLogger(__name__)

LATEST_ACS_VINTAGE = 2024


def load_census_rows(
    db: Session,
    *,
    bbox: tuple[float, float, float, float],
    vintage: int,
) -> list[dict[str, Any]]:
    """Pull census tract centroids + indicators intersecting ``bbox``.

    Returns one row per tract with keys ``geoid``, ``population``,
    ``mobility_need_score``, ``lon``, ``lat``. Missing indicator joins surface
    as ``None`` (callers filter them out).
    """

    composite_expr = composite_need_sql("ci.mobility_need_score", "hi.health_burden_score")
    sql = text(
        f"""
        SELECT
            cg.geoid AS geoid,
            ci.population_count AS population,
            ci.mobility_need_score AS mobility_need_score,
            hi.health_burden_score AS health_burden_score,
            {composite_expr} AS composite_need_score,
            ST_X(ST_Centroid(cg.geom)) AS lon,
            ST_Y(ST_Centroid(cg.geom)) AS lat
        FROM census_geographies cg
        LEFT JOIN census_indicators ci
          ON ci.census_geography_id = cg.id
         AND ci.vintage = :vintage
        LEFT JOIN LATERAL (
            SELECT health_burden_score
              FROM health_indicators
             WHERE census_geography_id = cg.id
             ORDER BY vintage DESC
             LIMIT 1
        ) hi ON true
        WHERE cg.geom IS NOT NULL
          AND cg.geo_type = 'tract'
          AND cg.geom && ST_MakeEnvelope(:minx, :miny, :maxx, :maxy, 4326)
        """
    )
    rows = db.execute(
        sql,
        {
            "minx": bbox[0],
            "miny": bbox[1],
            "maxx": bbox[2],
            "maxy": bbox[3],
            "vintage": vintage,
        },
    ).mappings().all()
    return [dict(r) for r in rows]


def summarize_census_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Compact summary suitable for NDJSON / console logging."""

    tract_count = len(rows)
    tracts_with_indicators = sum(
        1 for r in rows if r.get("mobility_need_score") is not None
    )
    total_population = sum(int(r.get("population") or 0) for r in rows)
    need_scores = [
        float(r["composite_need_score"])
        for r in rows
        if r.get("composite_need_score") is not None
    ]
    if not need_scores:
        need_scores = [
            float(r["mobility_need_score"])
            for r in rows
            if r.get("mobility_need_score") is not None
        ]
    need_min = min(need_scores) if need_scores else None
    need_max = max(need_scores) if need_scores else None
    need_mean = (sum(need_scores) / len(need_scores)) if need_scores else None

    sample = [
        {
            "geoid": r.get("geoid"),
            "population": int(r["population"]) if r.get("population") is not None else None,
            "mobility_need_score": (
                round(float(r["mobility_need_score"]), 4)
                if r.get("mobility_need_score") is not None
                else None
            ),
            "composite_need_score": (
                round(float(r["composite_need_score"]), 4)
                if r.get("composite_need_score") is not None
                else None
            ),
        }
        for r in rows[:3]
    ]
    return {
        "tract_count": tract_count,
        "tracts_with_indicators": tracts_with_indicators,
        "total_population": total_population,
        "mobility_need_score": {
            "min": need_min,
            "max": need_max,
            "mean": need_mean,
        },
        "sample_tracts": sample,
    }


def probe_census_api(*, vintage: int) -> dict[str, Any]:
    """Optional diagnostic ACS5 call. Always returns a dict; on error reports
    an ``error`` field instead of raising."""

    settings = get_settings()
    try:
        with httpx.Client(timeout=60) as client:
            payload = audit_census_acs_kansas_commute(
                client,
                vintage=vintage,
                api_key=settings.census_api_key,
            )
    except Exception as exc:
        logger.warning("Census API probe failed: %s", exc)
        return {
            "source": "census_acs5",
            "vintage": vintage,
            "error": f"{type(exc).__name__}: {exc}",
            "api_key_set": bool(settings.census_api_key),
        }
    payload["api_key_set"] = bool(settings.census_api_key)
    return payload


def load_census_rows_for_vintage(
    db: Session,
    *,
    vintage: int,
    state_fips: str = "20",
) -> list[dict[str, Any]]:
    """Pull all census tract rows + indicators for a vintage (statewide scope)."""

    composite_expr = composite_need_sql("ci.mobility_need_score", "hi.health_burden_score")
    sql = text(
        f"""
        SELECT
            cg.geoid AS geoid,
            ci.population_count AS population,
            ci.mobility_need_score AS mobility_need_score,
            hi.health_burden_score AS health_burden_score,
            {composite_expr} AS composite_need_score,
            ST_X(ST_Centroid(cg.geom)) AS lon,
            ST_Y(ST_Centroid(cg.geom)) AS lat
        FROM census_geographies cg
        LEFT JOIN census_indicators ci
          ON ci.census_geography_id = cg.id
         AND ci.vintage = :vintage
        LEFT JOIN LATERAL (
            SELECT health_burden_score
              FROM health_indicators
             WHERE census_geography_id = cg.id
             ORDER BY vintage DESC
             LIMIT 1
        ) hi ON true
        WHERE cg.vintage = :vintage
          AND cg.state_fips = :state_fips
          AND cg.geo_type = 'tract'
          AND cg.geom IS NOT NULL
        ORDER BY cg.geoid
        """
    )
    rows = db.execute(
        sql,
        {"vintage": vintage, "state_fips": state_fips},
    ).mappings().all()
    return [dict(r) for r in rows]


def get_census_db_info(
    db: Session,
    *,
    vintage: int | None = None,
    state_fips: str = "20",
) -> dict[str, Any]:
    """Aggregate census table counts + a summary for the requested state and vintage."""

    settings = get_settings()
    resolved_vintage = vintage if vintage is not None else settings.census_acs_vintage
    resolved_state = str(state_fips).strip().zfill(2)
    api_key = settings.census_api_key
    api_key_configured = isinstance(api_key, str) and api_key.strip() != ""

    census_areas_count = (
        db.scalar(
            select(func.count())
            .select_from(models.CensusArea)
            .where(models.CensusArea.geoid.like(f"{resolved_state}%"))
        )
        or 0
    )

    by_vintage_rows = db.execute(
        text(
            """
            SELECT
                cg.vintage AS vintage,
                COUNT(DISTINCT cg.id) AS geography_count,
                COUNT(ci.id) AS indicator_count,
                COUNT(DISTINCT CASE WHEN cg.geom IS NOT NULL THEN cg.id END)
                    AS geographies_with_geometry
            FROM census_geographies cg
            LEFT JOIN census_indicators ci
              ON ci.census_geography_id = cg.id
             AND ci.vintage = cg.vintage
            WHERE cg.state_fips = :state_fips
            GROUP BY cg.vintage
            ORDER BY cg.vintage DESC
            """
        ),
        {"state_fips": resolved_state},
    ).mappings().all()

    geography_count = (
        db.scalar(
            select(func.count())
            .select_from(models.CensusGeography)
            .where(
                models.CensusGeography.vintage == resolved_vintage,
                models.CensusGeography.state_fips == resolved_state,
            )
        )
        or 0
    )
    geographies_with_geometry = (
        db.scalar(
            select(func.count())
            .select_from(models.CensusGeography)
            .where(
                models.CensusGeography.vintage == resolved_vintage,
                models.CensusGeography.state_fips == resolved_state,
                models.CensusGeography.geom.isnot(None),
            )
        )
        or 0
    )
    indicator_count = (
        db.scalar(
            select(func.count(models.CensusIndicator.id))
            .select_from(models.CensusIndicator)
            .join(
                models.CensusGeography,
                models.CensusGeography.id == models.CensusIndicator.census_geography_id,
            )
            .where(
                models.CensusIndicator.vintage == resolved_vintage,
                models.CensusGeography.state_fips == resolved_state,
            )
        )
        or 0
    )

    by_geo_type_rows = db.execute(
        select(
            models.CensusGeography.geo_type,
            func.count().label("n"),
        )
        .where(
            models.CensusGeography.vintage == resolved_vintage,
            models.CensusGeography.state_fips == resolved_state,
        )
        .group_by(models.CensusGeography.geo_type)
    ).all()
    by_geo_type = {str(geo_type): int(count) for geo_type, count in by_geo_type_rows}

    by_source_rows = db.execute(
        select(
            models.CensusIndicator.source,
            func.count().label("n"),
        )
        .join(
            models.CensusGeography,
            models.CensusGeography.id == models.CensusIndicator.census_geography_id,
        )
        .where(
            models.CensusIndicator.vintage == resolved_vintage,
            models.CensusGeography.state_fips == resolved_state,
        )
        .group_by(models.CensusIndicator.source)
    ).all()
    by_source = {str(source): int(count) for source, count in by_source_rows}

    rows = load_census_rows_for_vintage(
        db, vintage=resolved_vintage, state_fips=resolved_state
    )
    summary = summarize_census_rows(rows)

    by_geo_type_vintage_rows = db.execute(
        text(
            """
            SELECT geo_type, COUNT(*)::int AS n
              FROM census_geographies
             WHERE state_fips = :state_fips
               AND vintage = :vintage
             GROUP BY geo_type
            """
        ),
        {"vintage": resolved_vintage, "state_fips": resolved_state},
    ).all()
    loaded_by_type = {str(r.geo_type): int(r.n) for r in by_geo_type_vintage_rows}

    kansas_expected = resolved_state == "20"
    expected_counts = (
        {
            "county": KANSAS_EXPECTED_COUNTS.get("county"),
            "tract": KANSAS_EXPECTED_COUNTS.get("tract"),
            "block_group": KANSAS_EXPECTED_COUNTS.get("block group"),
        }
        if kansas_expected
        else None
    )
    completeness_warnings: list[dict[str, Any]] = []
    if kansas_expected:
        for geo_type, expected in [
            ("county", KANSAS_EXPECTED_COUNTS.get("county")),
            ("tract", KANSAS_EXPECTED_COUNTS.get("tract")),
            ("block group", KANSAS_EXPECTED_COUNTS.get("block group")),
        ]:
            loaded = loaded_by_type.get(geo_type, 0)
            if expected is not None and loaded < expected:
                completeness_warnings.append(
                    {
                        "geo_type": geo_type,
                        "loaded": loaded,
                        "expected": expected,
                        "message": (
                            f"{geo_type}: {loaded} loaded, expected {expected} for Kansas"
                        ),
                    }
                )

    available_vintages = [int(r["vintage"]) for r in by_vintage_rows]

    return {
        "state_fips": resolved_state,
        "configured_acs_vintage": settings.census_acs_vintage,
        "latest_acs_vintage": LATEST_ACS_VINTAGE,
        "api_key_configured": api_key_configured,
        "geography_count": geography_count,
        "geographies_with_geometry": geographies_with_geometry,
        "indicator_count": indicator_count,
        "census_areas_count": census_areas_count,
        "by_vintage": [dict(r) for r in by_vintage_rows],
        "available_vintages": available_vintages,
        "by_geo_type": by_geo_type,
        "by_source": by_source,
        "summary": summary,
        "summary_vintage": resolved_vintage,
        "expected_counts": expected_counts,
        "completeness_warnings": completeness_warnings,
    }


def compact_probe_summary(payload: dict[str, Any]) -> dict[str, Any]:
    """Trim a probe payload for logging without leaking the full per-row dataset."""

    response = payload.get("response_structure") or {}
    aggregates = payload.get("kansas_statewide_aggregates_truncated") or {}
    samples = payload.get("sample_rows_trimmed") or []
    return {
        "source": payload.get("source"),
        "vintage": payload.get("vintage"),
        "error": payload.get("error"),
        "api_key_set": payload.get("api_key_set"),
        "data_row_count": response.get("data_row_count"),
        "column_count": response.get("column_count"),
        "aggregates": aggregates,
        "sample_row_count": len(samples),
        "first_sample_row": samples[0] if samples else None,
    }
