"""Orchestrate Stages 2–4 plus route-market labeling after a successful GTFS import."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

from app.config import Settings, get_settings
from app.db import SessionLocal, models
from app.services.pipeline_log import write_pipeline_log
from app.services.normalize import run_normalize
from app.services.semantic import run_semantic
from app.services.postgis import run_postgis
from app.services.route_market_classifier import run_route_market_classification
from app.services.gtfs_ingest import refresh_feed_import_bbox
from app.services.ibg_route_metrics import apply_ibg_route_metrics


def run_post_ingest_pipeline(feed_import_id: uuid.UUID, settings: Settings | None = None) -> None:
    """Run normalization → semantic enrichment → PostGIS load → route-market labeling.

    Multi-state ingest behavior: GTFS data is **never** trimmed by geography during ingest.
    State filtering happens at query/UI time only. ``feed_import.bbox`` is refreshed from
    the loaded stops/shapes.

    Failures set ``feed_import.status`` to ``pipeline_failed``, ``error_log``, and
    ``metadata_json.pipeline_error`` without reverting the loaded GTFS tables.
    """
    settings = settings or get_settings()
    if not settings.pipeline_enabled:
        return

    data_dir = Path(settings.data_dir)
    session = SessionLocal()
    try:
        fi = session.get(models.FeedImport, feed_import_id)
        if fi is None or fi.status not in ("succeeded", "pipeline_failed"):
            return
        agency_feed = session.get(models.Feed, fi.feed_id)
        if agency_feed is None:
            return

        fi.status = "running"
        session.commit()

        refresh_feed_import_bbox(session, fi)
        session.flush()

        bundle = run_normalize(
            session,
            feed_import=fi,
            agency_feed=agency_feed,
            settings=settings,
            data_dir=data_dir,
        )
        run_semantic(
            feed_import=fi,
            agency_feed=agency_feed,
            bundle=bundle,
            settings=settings,
            data_dir=data_dir,
        )

        run_postgis(session, feed_import=fi, bundle=bundle, data_dir=data_dir)

        pipeline_warnings: list[dict] = []

        try:
            run_route_market_classification(
                session,
                feed_import=fi,
                agency_feed=agency_feed,
                settings=settings,
                data_dir=data_dir,
            )
        except Exception as exc:  # noqa: BLE001
            msg = f"{type(exc).__name__}: {exc}"
            write_pipeline_log(
                data_dir,
                feed_import_id,
                stage=5,
                step="route_market_failed",
                message=msg,
            )
            pipeline_warnings.append({"step": "route_market_failed", "error": msg})

        ibg_stats: dict | None = None
        try:
            ibg_stats = apply_ibg_route_metrics(session, agency_feed.id, feed_import_id=fi.id)
        except Exception as exc:  # noqa: BLE001
            msg = f"{type(exc).__name__}: {exc}"
            write_pipeline_log(
                data_dir,
                feed_import_id,
                stage=5,
                step="ibg_metrics_failed",
                message=msg,
            )
            pipeline_warnings.append({"step": "ibg_metrics_failed", "error": msg})

        meta = dict(fi.metadata_json or {})
        meta["pipeline"] = {
            "completed_at": datetime.now(UTC).isoformat(),
            "counts": {
                "gtfs_routes": len(bundle.gtfs_routes),
                "gtfs_stops": len(bundle.gtfs_stops),
                "external_routes": len(bundle.external_routes),
                "pois": len(bundle.pois),
                "census_areas": len(bundle.census_areas),
            },
            "ibg_metrics": ibg_stats,
        }
        if pipeline_warnings:
            meta["pipeline_warnings"] = pipeline_warnings
        meta.pop("pipeline_error", None)
        fi.metadata_json = meta
        fi.status = "succeeded"
        if pipeline_warnings:
            warn_text = "\n".join(f"[WARN] {w['step']}: {w['error']}" for w in pipeline_warnings)
            fi.error_log = warn_text
        else:
            fi.error_log = None
        session.commit()
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        write_pipeline_log(
            data_dir,
            feed_import_id,
            stage=0,
            step="pipeline_failed",
            message=f"{type(exc).__name__}: {exc}",
        )
        session2 = SessionLocal()
        try:
            fi2 = session2.get(models.FeedImport, feed_import_id)
            if fi2 is not None:
                m = dict(fi2.metadata_json or {})
                err_text = f"{type(exc).__name__}: {exc}"
                m["pipeline_error"] = err_text
                fi2.metadata_json = m
                fi2.status = "pipeline_failed"
                prev = fi2.error_log or ""
                fi2.error_log = (prev + "\n" if prev else "") + err_text
                if fi2.error_log and len(fi2.error_log) > 16000:
                    fi2.error_log = fi2.error_log[-16000:]
                session2.commit()
        finally:
            session2.close()
    finally:
        session.close()
