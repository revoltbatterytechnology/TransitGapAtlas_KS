"""Aggregate platform service status for the dashboard / settings UI."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.exc import ProgrammingError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import models
from app.services.census_context import get_census_db_info
from app.services import r5_network


def _safe_count(db: Session, model: type) -> int | None:
    """Return row count, or ``None`` when the table has not been migrated yet."""
    try:
        return db.scalar(select(func.count()).select_from(model)) or 0
    except ProgrammingError:
        db.rollback()
        return None
    except SQLAlchemyError:
        db.rollback()
        raise


def get_services_health(db: Session) -> dict[str, Any]:
    """Return a compact snapshot of every major pipeline service."""
    settings = get_settings()
    postgis = db.execute(text("SELECT PostGIS_Version()")).scalar()

    active_feeds = (
        db.scalar(
            select(func.count())
            .select_from(models.Feed)
            .where(models.Feed.is_active.is_(True))
        )
        or 0
    )
    succeeded_imports = (
        db.scalar(
            select(func.count())
            .select_from(models.FeedImport)
            .where(models.FeedImport.status == "succeeded")
        )
        or 0
    )

    census = get_census_db_info(db)
    by_vintage = census.get("by_vintage") or []
    census_geographies_total = sum(int(v.get("geography_count") or 0) for v in by_vintage)
    census_indicators_total = sum(int(v.get("indicator_count") or 0) for v in by_vintage)
    census_vintage_count = len(by_vintage)
    census_loaded = len(census.get("available_vintages") or []) > 0

    try:
        r5 = r5_network.network_status(db)
        r5_payload = {
            "available": r5.available,
            "osm_configured": bool(r5.osm_pbf_path),
            "osm_exists": r5.osm_pbf_exists,
            "feed_count": r5.feed_count,
            "last_built_at": r5.last_built_at,
            "error": r5.error,
        }
    except Exception as exc:  # noqa: BLE001
        r5_payload = {
            "available": False,
            "osm_configured": bool(settings.r5_osm_pbf_path),
            "osm_exists": False,
            "feed_count": 0,
            "last_built_at": None,
            "error": str(exc),
        }

    destinations_count = _safe_count(db, models.Destination)
    employment_count = _safe_count(db, models.EmploymentWorkplace)
    taz_count = _safe_count(db, models.TazGeography)
    accessibility_runs = _safe_count(db, models.AccessibilityRun)
    accessibility_succeeded: int | None
    if accessibility_runs is None:
        accessibility_succeeded = None
    else:
        try:
            accessibility_succeeded = (
                db.scalar(
                    select(func.count())
                    .select_from(models.AccessibilityRun)
                    .where(models.AccessibilityRun.status == "succeeded")
                )
                or 0
            )
        except ProgrammingError:
            db.rollback()
            accessibility_succeeded = None
    gap_runs = (
        db.scalar(
            select(func.count())
            .select_from(models.AnalysisRun)
            .where(models.AnalysisRun.kind == "gap")
        )
        or 0
    )
    insight_runs = (
        db.scalar(select(func.count()).select_from(models.LlmInsightRun)) or 0
    )
    energy_runs = (
        db.scalar(select(func.count()).select_from(models.FastsimRun)) or 0
    )

    census_key = bool(census.get("api_key_configured"))
    r5_ready = bool(r5_payload.get("available"))

    services: list[dict[str, Any]] = [
        {
            "id": "api",
            "label": "API · PostGIS",
            "status": "ok",
            "detail": str(postgis).split(" ")[0] if postgis else "connected",
        },
        {
            "id": "census",
            "label": "Census ACS5 + TIGER",
            "status": (
                "ok"
                if census_loaded and census_key
                else "degraded"
                if census_loaded
                else "not_configured"
                if not census_key
                else "unavailable"
            ),
            "detail": (
                f"{census_geographies_total:,} geographies · "
                f"{census_indicators_total:,} indicators"
                + (
                    f" ({census_vintage_count} vintages)"
                    if census_vintage_count > 1
                    else ""
                )
            ),
            "counts": {
                "geographies": census_geographies_total,
                "indicators": census_indicators_total,
                "census_areas": census.get("census_areas_count"),
                "vintage": census.get("configured_acs_vintage"),
                "vintage_count": census_vintage_count,
                "by_vintage": by_vintage,
                "api_key_configured": census_key,
            },
        },
        {
            "id": "gtfs",
            "label": "GTFS feeds",
            "status": "ok" if succeeded_imports else "degraded",
            "detail": (
                f"{active_feeds} active feed{'s' if active_feeds != 1 else ''} · "
                f"{succeeded_imports} succeeded import{'s' if succeeded_imports != 1 else ''}"
            ),
            "counts": {
                "active_feeds": active_feeds,
                "succeeded_imports": succeeded_imports,
            },
        },
        {
            "id": "destinations",
            "label": "Destinations ingest",
            "status": "ok" if destinations_count else "degraded",
            "detail": (
                f"{destinations_count:,} POI rows loaded"
                if destinations_count is not None
                else "table not migrated"
            ),
            "counts": {"destinations": destinations_count},
        },
        {
            "id": "employment",
            "label": "LEHD employment",
            "status": (
                "ok"
                if employment_count
                else "degraded"
                if employment_count is not None
                else "not_configured"
            ),
            "detail": (
                f"{employment_count:,} workplace rows (auto-fetched by accessibility)"
                if employment_count is not None
                else "run migration 0013_r5_accessibility"
            ),
            "counts": {"workplaces": employment_count},
        },
        {
            "id": "accessibility",
            "label": "Accessibility engine",
            "status": (
                "ok"
                if accessibility_succeeded
                else "degraded"
                if accessibility_runs is not None
                else "not_configured"
            ),
            "detail": (
                f"{accessibility_succeeded}/{accessibility_runs} runs succeeded"
                if accessibility_runs
                else "no runs yet — requires r5 graph"
                if accessibility_runs is not None
                else "run migration 0013_r5_accessibility"
            ),
            "counts": {
                "runs": accessibility_runs,
                "succeeded": accessibility_succeeded,
            },
        },
        {
            "id": "gap",
            "label": "Gap analysis",
            "status": "ok" if gap_runs else "degraded",
            "detail": f"{gap_runs} run{'s' if gap_runs != 1 else ''} queued or completed",
            "counts": {"runs": gap_runs},
        },
        {
            "id": "insights",
            "label": "KPI · Insights",
            "status": "ok" if insight_runs else "degraded",
            "detail": f"{insight_runs} insight run{'s' if insight_runs != 1 else ''}",
            "counts": {"runs": insight_runs},
        },
        {
            "id": "energy",
            "label": "FASTSim energy",
            "status": "ok" if energy_runs else "degraded",
            "detail": f"{energy_runs} simulation run{'s' if energy_runs != 1 else ''}",
            "counts": {"runs": energy_runs},
        },
    ]

    return {
        "api_status": "ok",
        "postgis": str(postgis) if postgis else None,
        "census_acs_vintage": settings.census_acs_vintage,
        "census_api_key_configured": census_key,
        "services": services,
    }
