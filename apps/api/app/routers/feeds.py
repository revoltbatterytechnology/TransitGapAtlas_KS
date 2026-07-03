from __future__ import annotations

import logging
import uuid
from datetime import datetime
from enum import Enum
from pathlib import Path

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from pydantic import HttpUrl, TypeAdapter, ValidationError
from sqlalchemy import case, desc, func, select, delete, text
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile as StarletteUploadFile

from app.config import Settings, get_settings
from app.db import SessionLocal, get_session, models
from app.schemas.feeds import (
    AgencyImportSummary,
    FeedCreate,
    FeedRead,
    FeedImportCreate,
    FeedImportRead,
    FeedImportListItem,
    FeedImportReloadAccepted,
    ImportChainNode,
    ImportChainStatus,
)
from app.services.auto_analysis_chain import (
    _parse_skip_steps,
    cancel_chain_runs,
    dismiss_chain,
    energy_skipped,
    init_chain_placeholder,
    request_chain_cancel,
    run_auto_analysis_chain,
)
from app.services.energy import run_energy_after_import
from app.services.gtfs_ingest import ingest_feed, purge_gtfs_for_feed_import
from app.services.gtfs_shape_synthesis import synthesize_shapes_for_import
from app.services.import_agencies import agencies_for_import, agencies_for_imports
from app.services.gtfs_upload_storage import save_gtfs_zip_upload
from app.services.post_ingest_pipeline import run_post_ingest_pipeline
from app.services.state_scope import default_state_fips, resolve_state_fips
from app.services.tenant_context import get_organization_id

router = APIRouter(prefix="/feeds", tags=["feeds"])

logger = logging.getLogger(__name__)

_uri_adapter = TypeAdapter(HttpUrl)


def _gtfs_import_count_subqueries():
    """Grouped counts per ``feed_import_id`` for list endpoints."""
    route_counts_sq = (
        select(models.Route.feed_import_id.label("fid"), func.count().label("n"))
        .group_by(models.Route.feed_import_id)
        .subquery()
    )
    stops_counts_sq = (
        select(models.Stop.feed_import_id.label("fid"), func.count().label("n"))
        .group_by(models.Stop.feed_import_id)
        .subquery()
    )
    shapes_counts_sq = (
        select(models.Shape.feed_import_id.label("fid"), func.count().label("n"))
        .group_by(models.Shape.feed_import_id)
        .subquery()
    )
    return route_counts_sq, stops_counts_sq, shapes_counts_sq


def _multipart_text_uri(uri_field: object | None) -> str | None:
    """Parse multipart ``source_uri`` as a plain URL string (never ``str(UploadFile)``)."""
    if uri_field is None:
        return None
    if isinstance(uri_field, StarletteUploadFile):
        if not (uri_field.filename or "").strip():
            return None
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Field source_uri must be a plain text URL, not a file attachment. "
                "Example: -F source_uri=https://example.com/gtfs.zip "
                "or omit source_uri when using -F file=@your.zip"
            ),
        )
    text = str(uri_field).strip()
    return text or None


def _multipart_zip_field(file_field: object | None) -> StarletteUploadFile | None:
    """Return the upload only when it looks like a real file part (filename present)."""
    if isinstance(file_field, StarletteUploadFile) and (file_field.filename or "").strip():
        return file_field
    return None


class FeedImportReloadScope(str, Enum):
    pipeline = "pipeline"
    gtfs = "gtfs"


_TRIGGER_IMPORT_OPENAPI_EXTRA: dict = {
    "requestBody": {
        "required": False,
        "description": (
            "JSON: optional `source_uri` (HTTPS URL to GTFS zip); empty body uses the feed's stored `gtfs_url`. "
            "Multipart: send `file` (GTFS zip) **or** form field `source_uri`, not both; omit both to use `gtfs_url`."
        ),
        "content": {
            "application/json": {
                "schema": FeedImportCreate.model_json_schema(),
            },
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "properties": {
                        "file": {
                            "type": "string",
                            "format": "binary",
                            "description": "GTFS archive (.zip)",
                        },
                        "source_uri": {
                            "type": "string",
                            "description": "HTTPS URL to GTFS zip (omit if uploading `file`)",
                        },
                    },
                },
            },
        },
    },
}


@router.get("", response_model=list[FeedRead])
def list_feeds(
    db: Session = Depends(get_session),
    organization_id: uuid.UUID | None = Depends(get_organization_id),
    state_fips: str | None = Query(
        default=None,
        description="Filter by state FIPS (e.g. '20') or USPS code ('KS').",
    ),
) -> list[FeedRead]:
    stmt = select(models.Feed).order_by(models.Feed.name)
    if organization_id is not None:
        stmt = stmt.where(
            (models.Feed.organization_id.is_(None))
            | (models.Feed.organization_id == organization_id)
        )
    try:
        resolved = resolve_state_fips(db, state_fips)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if resolved is not None:
        stmt = stmt.where(models.Feed.state_fips == resolved)
    feeds = list(db.scalars(stmt).all())
    if not feeds:
        return []

    route_counts = {
        fid: int(c)
        for fid, c in db.execute(
            select(models.Route.feed_id, func.count())
            .where(models.Route.feed_id.in_([f.id for f in feeds]))
            .group_by(models.Route.feed_id)
        ).all()
    }

    out: list[FeedRead] = []
    for f in feeds:
        last_imp = db.scalars(
            select(models.FeedImport)
            .where(models.FeedImport.feed_id == f.id)
            .order_by(
                case((models.FeedImport.status == "succeeded", 0), else_=1),
                models.FeedImport.imported_at.desc().nullslast(),
                models.FeedImport.created_at.desc(),
            )
            .limit(1)
        ).first()
        out.append(
            FeedRead(
                id=f.id,
                name=f.name,
                short_name=f.short_name,
                state_fips=f.state_fips,
                gtfs_url=f.gtfs_url,
                is_active=f.is_active,
                created_at=f.created_at,
                route_count=route_counts.get(f.id, 0),
                latest_import_status=last_imp.status if last_imp else None,
                latest_import_id=last_imp.id if last_imp else None,
                latest_import_at=(
                    (last_imp.imported_at or last_imp.created_at) if last_imp else None
                ),
            )
        )
    return out


@router.post("", response_model=FeedRead, status_code=status.HTTP_201_CREATED)
def create_feed(
    payload: FeedCreate,
    db: Session = Depends(get_session),
    organization_id: uuid.UUID | None = Depends(get_organization_id),
) -> models.Feed:
    try:
        state_fips = resolve_state_fips(db, payload.state_fips) or default_state_fips(db)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    feed = models.Feed(
        organization_id=organization_id,
        name=payload.name,
        short_name=payload.short_name,
        state_fips=state_fips,
        gtfs_url=str(payload.gtfs_url) if payload.gtfs_url else None,
        license_notes=payload.license_notes,
        contact_email=payload.contact_email,
    )
    db.add(feed)
    db.commit()
    db.refresh(feed)
    return feed


@router.get("/imports", response_model=list[FeedImportListItem])
def list_all_feed_imports(
    db: Session = Depends(get_session),
    state_fips: str | None = Query(default=None, min_length=2, max_length=2),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[FeedImportListItem]:
    route_counts_sq, stops_counts_sq, shapes_counts_sq = _gtfs_import_count_subqueries()
    stmt = (
        select(
            models.FeedImport,
            models.Feed.name,
            func.coalesce(route_counts_sq.c.n, 0).label("routes_count"),
            func.coalesce(stops_counts_sq.c.n, 0).label("stops_count"),
            func.coalesce(shapes_counts_sq.c.n, 0).label("shapes_count"),
        )
        .join(models.Feed, models.FeedImport.feed_id == models.Feed.id)
        .outerjoin(route_counts_sq, route_counts_sq.c.fid == models.FeedImport.id)
        .outerjoin(stops_counts_sq, stops_counts_sq.c.fid == models.FeedImport.id)
        .outerjoin(shapes_counts_sq, shapes_counts_sq.c.fid == models.FeedImport.id)
        .order_by(desc(models.FeedImport.created_at))
        .offset(offset)
        .limit(limit)
    )
    if state_fips:
        try:
            resolved = resolve_state_fips(db, state_fips)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        stmt = stmt.where(models.Feed.state_fips == resolved)
    rows = db.execute(stmt).all()
    feed_imports = [row[0] for row in rows]
    agencies_by_import = agencies_for_imports(db, feed_imports)
    out: list[FeedImportListItem] = []
    for fi, feed_name, rc, sc, shc in rows:
        base = FeedImportRead.model_validate(fi).model_dump(mode="json")
        out.append(
            FeedImportListItem.model_validate(
                {
                    **base,
                    "feed_name": feed_name,
                    "routes_count": int(rc or 0),
                    "stops_count": int(sc or 0),
                    "shapes_count": int(shc or 0),
                    "agencies": agencies_by_import.get(fi.id, []),
                }
            )
        )
    return out


@router.get(
    "/imports/{import_id}/agencies",
    response_model=list[AgencyImportSummary],
    summary="Agencies linked to a feed import with per-agency route counts",
)
def list_import_agencies(
    import_id: uuid.UUID,
    db: Session = Depends(get_session),
) -> list[AgencyImportSummary]:
    fi = db.get(models.FeedImport, import_id)
    if fi is None:
        raise HTTPException(status_code=404, detail="feed import not found")
    return agencies_for_import(db, fi)


@router.post(
    "/imports/{import_id}/reload",
    response_model=FeedImportReloadAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Re-run pipeline or full GTFS ingest for an import",
    description=(
        "**pipeline** — runs stages 2–4 over the already-loaded GTFS rows; import must have "
        "**succeeded** (GTFS loaded) or **pipeline_failed** (GTFS loaded but a prior pipeline run errored). "
        "**gtfs** — re-parses the GTFS ZIP only (``ingest_feed``) using ``storage_uri`` if the "
        "ZIP still exists, otherwise ``source_uri``; leaves the import **succeeded** without "
        "re-running stages 2–4 (use **pipeline** for those). Multi-state ingest: GTFS is never "
        "geographically trimmed — state filtering happens at query/UI time."
    ),
)
def reload_feed_import(
    import_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_session),
    scope: FeedImportReloadScope = Query(
        default=FeedImportReloadScope.pipeline,
        description="pipeline = stages 2–4; requires GTFS load finished (succeeded or pipeline_failed)",
    ),
) -> FeedImportReloadAccepted:
    fi = db.get(models.FeedImport, import_id)
    if fi is None:
        raise HTTPException(status_code=404, detail="feed import not found")

    if scope == FeedImportReloadScope.pipeline:
        if fi.status not in ("succeeded", "pipeline_failed"):
            raise HTTPException(
                status_code=400,
                detail="pipeline reload requires GTFS load finished (status succeeded or pipeline_failed)",
            )
        background_tasks.add_task(_run_pipeline_rerun_task, import_id)
        return FeedImportReloadAccepted(import_id=import_id, scope=scope.value, status="queued")

    source = _resolve_reingest_source(fi)
    if not source:
        raise HTTPException(
            status_code=400,
            detail="gtfs reload needs a stored ZIP (storage_uri on disk) or source_uri URL/path",
        )
    # GTFS reload re-parses the ZIP only; ingest_feed marks the import succeeded.
    # Stages 2–4 stay available via the separate "pipeline" reload.
    background_tasks.add_task(
        _run_import_task, import_id, source, None, run_pipeline=False
    )
    return FeedImportReloadAccepted(import_id=import_id, scope=scope.value, status="queued")


def _normalize_status(raw: str | None) -> str:
    """Collapse run/job status vocabularies to queued|running|succeeded|failed|cancelled."""
    s = (raw or "").strip().lower()
    if s in ("succeeded", "complete", "completed", "done"):
        return "succeeded"
    if s in ("running", "in_progress", "ingesting"):
        return "running"
    if s in ("cancelled", "canceled"):
        return "cancelled"
    if s == "skipped":
        return "skipped"
    if s in ("failed", "error"):
        return "failed"
    return "queued"


@router.get(
    "/imports/{import_id}/chain",
    response_model=ImportChainStatus,
    summary="Auto analysis chain progress for an import (delivery-line nodes)",
    description=(
        "Live status for the post-import statewide analysis chain plus the import "
        "and energy nodes, ordered for a delivery-line UI. Chain step state is read "
        "from ``feed_import.metadata_json.auto_chain``; the energy node is resolved "
        "live from the linked FASTSim run."
    ),
)
def get_import_chain(
    import_id: uuid.UUID, db: Session = Depends(get_session)
) -> ImportChainStatus:
    fi = db.get(models.FeedImport, import_id)
    if fi is None:
        raise HTTPException(status_code=404, detail="feed import not found")
    return _build_chain_status(db, fi)


def _build_chain_status(
    db: Session, fi: models.FeedImport
) -> ImportChainStatus:
    import_id = fi.id
    meta = fi.metadata_json or {}
    chain = meta.get("auto_chain") or {}
    chain_steps = chain.get("steps") or {}

    settings = get_settings()
    chain_disabled = not settings.auto_analysis_chain
    skip_steps = _parse_skip_steps(settings.auto_analysis_chain_skip_steps)

    feed = db.get(models.Feed, fi.feed_id)
    feed_name = feed.name if feed is not None else None

    nodes: list[ImportChainNode] = []

    import_node_status = (
        "succeeded"
        if fi.status == "succeeded"
        else "failed"
        if fi.status in ("failed", "pipeline_failed")
        else "running"
        if fi.status in ("running", "pending", "queued", "ingesting")
        else _normalize_status(fi.status)
    )
    nodes.append(
        ImportChainNode(
            key="import",
            label="GTFS import & pipeline",
            status=import_node_status,
            run_id=str(fi.id),
            error=fi.error_log if import_node_status == "failed" else None,
        )
    )

    # 2–5. Auto-chain analysis steps.
    _STEP_LABELS = {
        "accessibility": "Accessibility",
        "gap_statewide": "Gap analysis + tract",
        "ai_insights": "AI insights"
    }
    for key in ("gap_statewide", "accessibility", "ai_insights"):
        node = chain_steps.get(key) or {}
        raw_status = node.get("status")
        if raw_status:
            step_status = _normalize_status(raw_status)
        elif chain_disabled or key in skip_steps:
            # No chain row yet (or chain off / step skipped) → it won't run.
            step_status = "skipped"
        else:
            step_status = "queued"
        nodes.append(
            ImportChainNode(
                key=key,
                label=_STEP_LABELS[key],
                status=step_status,
                run_id=node.get("run_id"),
                job_id=node.get("job_id"),
                started_at=node.get("started_at"),
                finished_at=node.get("finished_at"),
                error=node.get("error"),
            )
        )

    # 6. Energy — queued separately; resolve live from the linked FASTSim run.
    energy_run_id = meta.get("energy_run_id")
    energy_error: str | None = None
    if energy_run_id:
        try:
            er = db.get(models.FastsimRun, uuid.UUID(str(energy_run_id)))
        except (ValueError, TypeError):
            er = None
        energy_status = _normalize_status(er.status) if er is not None else "queued"
        if er is not None:
            energy_error = er.error_log if energy_status == "failed" else None
    elif (not settings.auto_energy_after_ingest) or energy_skipped(settings):
        # Energy will never run → terminal, don't keep the banner active.
        energy_status = "skipped"
    else:
        energy_status = "queued"
    nodes.append(
        ImportChainNode(
            key="energy",
            label="Energy run (this import)",
            status=energy_status,
            run_id=str(energy_run_id) if energy_run_id else None,
            error=energy_error,
        )
    )

    # The banner should appear as soon as the import itself is in progress, even
    # before the chain is seeded — so a running import counts as "started".
    import_in_progress = import_node_status in ("queued", "running")
    started = bool(chain) or bool(energy_run_id) or import_in_progress
    # A failed/cancelled import can't progress, so its still-queued placeholder
    # analysis steps must not keep the banner "active".
    import_blocked = import_node_status in ("failed", "cancelled")
    active = (
        started
        and not import_blocked
        and (
            import_in_progress
            or any(n.status in ("queued", "running") for n in nodes[1:])
        )
    )
    return ImportChainStatus(
        import_id=import_id,
        feed_name=feed_name,
        import_status=fi.status,
        started=started,
        active=active,
        dismissed=bool(chain.get("dismissed")),
        triggered_at=chain.get("triggered_at"),
        nodes=nodes,
    )


@router.get(
    "/imports/active-chain",
    response_model=ImportChainStatus | None,
    summary="Most recent in-progress / non-dismissed import chain for the settings page",
    description=(
        "Returns the chain status for the most recent feed import that is either "
        "currently in progress (GTFS load / pipeline running) or has a started, "
        "non-dismissed auto analysis chain — so the settings page can surface live "
        "progress immediately on queue and survive reloads/navigation. Returns "
        "``null`` when there is nothing to show."
    ),
)
def get_active_import_chain(
    db: Session = Depends(get_session),
    state_fips: str | None = Query(default=None),
) -> ImportChainStatus | None:
    resolved: str | None = None
    if state_fips:
        try:
            resolved = resolve_state_fips(db, state_fips)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    row = db.execute(
        text(
            """
            SELECT fi.id
              FROM feed_imports fi
              JOIN feeds f ON f.id = fi.feed_id
             WHERE (CAST(:state AS text) IS NULL OR f.state_fips = :state)
               AND (
                     fi.status IN ('queued', 'pending', 'running', 'ingesting')
                  OR (
                       fi.metadata_json -> 'auto_chain' IS NOT NULL
                       AND COALESCE(
                             fi.metadata_json -> 'auto_chain' ->> 'dismissed', 'false'
                           ) <> 'true'
                     )
                   )
             ORDER BY fi.created_at DESC
             LIMIT 1
            """
        ),
        {"state": resolved},
    ).first()
    if row is None:
        return None
    fi = db.get(models.FeedImport, row[0])
    if fi is None:
        return None
    return _build_chain_status(db, fi)


@router.post(
    "/imports/{import_id}/chain/dismiss",
    response_model=ImportChainStatus,
    summary="Hide a finished/stopped auto analysis chain banner",
    description=(
        "Marks the chain dismissed so the settings page stops surfacing it. Intended "
        "for terminal chains (finished, errored, or user-stopped)."
    ),
)
def dismiss_import_chain(
    import_id: uuid.UUID, db: Session = Depends(get_session)
) -> ImportChainStatus:
    fi = db.get(models.FeedImport, import_id)
    if fi is None:
        raise HTTPException(status_code=404, detail="feed import not found")
    dismiss_chain(import_id)
    db.expire_all()
    fi = db.get(models.FeedImport, import_id)
    return _build_chain_status(db, fi)


@router.post(
    "/imports/{import_id}/chain/stop",
    response_model=ImportChainStatus,
    summary="Stop the post-import auto analysis chain",
    description=(
        "Requests cancellation of the auto analysis chain: no further steps start, "
        "queued and running step nodes are marked cancelled, and any still-active run "
        "rows (accessibility, gap, AI insights, tract metrics, energy) are flagged "
        "cancelled. A step already mid-computation cannot be force-killed. Returns the "
        "updated chain status."
    ),
)
def stop_import_chain(
    import_id: uuid.UUID, db: Session = Depends(get_session)
) -> ImportChainStatus:
    fi = db.get(models.FeedImport, import_id)
    if fi is None:
        raise HTTPException(status_code=404, detail="feed import not found")
    request_chain_cancel(import_id)
    cancel_chain_runs(import_id)
    db.expire_all()
    return get_import_chain(import_id, db)


def _remove_feed_import(db: Session, fi: models.FeedImport) -> None:
    """Purge GTFS rows, energy runs, and on-disk ZIP for one import."""
    purge_gtfs_for_feed_import(
        db, feed_id=fi.feed_id, feed_import_id=fi.id
    )
    db.execute(delete(models.FastsimRun).where(models.FastsimRun.feed_import_id == fi.id))
    if fi.storage_uri:
        Path(fi.storage_uri).unlink(missing_ok=True)
    db.delete(fi)


@router.delete(
    "/imports/{import_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete one feed import and its GTFS/pipeline rows for that ingest",
)
def delete_feed_import(import_id: uuid.UUID, db: Session = Depends(get_session)) -> Response:
    fi = db.get(models.FeedImport, import_id)
    if fi is None:
        raise HTTPException(status_code=404, detail="feed import not found")
    _remove_feed_import(db, fi)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{feed_id}", response_model=FeedRead)
def get_feed(feed_id: uuid.UUID, db: Session = Depends(get_session)) -> models.Feed:
    feed = db.get(models.Feed, feed_id)
    if not feed:
        raise HTTPException(status_code=404, detail="agency feed not found")
    return feed


@router.delete(
    "/{feed_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete agency feed and all imports, GTFS tables, and cascade-linked rows",
)
def delete_agency_feed(feed_id: uuid.UUID, db: Session = Depends(get_session)) -> Response:
    feed = db.get(models.Feed, feed_id)
    if feed is None:
        raise HTTPException(status_code=404, detail="agency feed not found")
    imports = db.scalars(
        select(models.FeedImport).where(models.FeedImport.feed_id == feed_id)
    ).all()
    for fi in imports:
        _remove_feed_import(db, fi)
    db.delete(feed)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{feed_id}/imports", response_model=list[FeedImportListItem])
def list_imports(feed_id: uuid.UUID, db: Session = Depends(get_session)) -> list[FeedImportListItem]:
    feed = db.get(models.Feed, feed_id)
    if feed is None:
        raise HTTPException(status_code=404, detail="agency feed not found")
    route_counts_sq, stops_counts_sq, shapes_counts_sq = _gtfs_import_count_subqueries()
    stmt = (
        select(
            models.FeedImport,
            func.coalesce(route_counts_sq.c.n, 0).label("routes_count"),
            func.coalesce(stops_counts_sq.c.n, 0).label("stops_count"),
            func.coalesce(shapes_counts_sq.c.n, 0).label("shapes_count"),
        )
        .where(models.FeedImport.feed_id == feed_id)
        .outerjoin(route_counts_sq, route_counts_sq.c.fid == models.FeedImport.id)
        .outerjoin(stops_counts_sq, stops_counts_sq.c.fid == models.FeedImport.id)
        .outerjoin(shapes_counts_sq, shapes_counts_sq.c.fid == models.FeedImport.id)
        .order_by(models.FeedImport.created_at.desc())
    )
    rows = db.execute(stmt).all()
    feed_imports = [row[0] for row in rows]
    agencies_by_import = agencies_for_imports(db, feed_imports)
    out: list[FeedImportListItem] = []
    for fi, rc, sc, shc in rows:
        base = FeedImportRead.model_validate(fi).model_dump(mode="json")
        out.append(
            FeedImportListItem.model_validate(
                {
                    **base,
                    "feed_name": feed.name,
                    "routes_count": int(rc or 0),
                    "stops_count": int(sc or 0),
                    "shapes_count": int(shc or 0),
                    "agencies": agencies_by_import.get(fi.id, []),
                }
            )
        )
    return out


@router.post(
    "/{feed_id}/imports",
    response_model=FeedImportRead,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue GTFS import (JSON or multipart)",
    description=(
        "**application/json** — same as before: optional `source_uri`; falls back to feed `gtfs_url`. "
        "**multipart/form-data** — send either `file` (GTFS .zip) **or** text field `source_uri` (HTTPS URL), not both. "
        "Multipart requests **do not** fall back to `agency_feed.gtfs_url` (use JSON body if you want that). "
        "Uploaded ZIP is written to `DATA_DIR/uploads/` and removed after ingest (success or failure)."
    ),
    openapi_extra=_TRIGGER_IMPORT_OPENAPI_EXTRA,
)
async def trigger_import(
    request: Request,
    feed_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_session),
) -> models.FeedImport:
    feed = db.get(models.Feed, feed_id)
    if not feed:
        raise HTTPException(status_code=404, detail="agency feed not found")

    settings = get_settings()
    cleanup_path: str | None = None
    source: str | None = None

    content_type = (request.headers.get("content-type") or "").split(";")[0].strip().lower()

    if content_type == "multipart/form-data":
        form = await request.form()
        zip_upload = _multipart_zip_field(form.get("file"))
        uri_str = _multipart_text_uri(form.get("source_uri"))

        if zip_upload is not None and uri_str:
            raise HTTPException(
                status_code=400,
                detail="use either multipart field 'file' or 'source_uri', not both",
            )

        if zip_upload is not None:
            path = await save_gtfs_zip_upload(
                zip_upload,
                data_dir=Path(settings.data_dir),
                max_bytes=settings.gtfs_upload_max_bytes,
            )
            cleanup_path = str(path)
            source = cleanup_path
        elif uri_str:
            try:
                source = str(_uri_adapter.validate_python(uri_str))
            except ValidationError as exc:
                raise HTTPException(status_code=422, detail="invalid source_uri") from exc
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Multipart import requires a GTFS `file` upload or a textual `source_uri` URL. "
                    "If you used curl `-F file=@Merged_GTFS_Feed.zip`, the path must exist from "
                    "your shell cwd — curl silently omits missing files. "
                    "Multipart imports never fall back to agency_feed.gtfs_url; use JSON POST with {} "
                    "when you intend to use the feed's saved URL."
                ),
            )
    else:
        body_bytes = await request.body()
        if not body_bytes.strip():
            payload = FeedImportCreate()
        else:
            try:
                payload = FeedImportCreate.model_validate_json(body_bytes)
            except ValidationError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        source = str(payload.source_uri) if payload.source_uri else feed.gtfs_url

    if not source:
        raise HTTPException(
            status_code=400,
            detail="no GTFS source: set body source_uri, upload a file, or agency_feed.gtfs_url",
        )

    feed_import = models.FeedImport(feed_id=feed.id, source_uri=source, status="queued")
    db.add(feed_import)
    db.commit()
    db.refresh(feed_import)

    background_tasks.add_task(_run_import_task, feed_import.id, source, cleanup_path)
    return feed_import


def _resolve_reingest_source(fi: models.FeedImport) -> str | None:
    if fi.storage_uri:
        p = Path(fi.storage_uri)
        try:
            if p.is_file():
                return str(p.resolve())
        except OSError:
            pass
    return fi.source_uri


def _maybe_synthesize_shapes(
    import_id: uuid.UUID, feed_id: uuid.UUID, settings: Settings
) -> None:
    if not settings.shape_synthesis_enabled:
        return
    try:
        stats = synthesize_shapes_for_import(
            feed_id=feed_id,
            feed_import_id=import_id,
            settings=settings,
        )
        logger.info(
            "shape synthesis import_id=%s backend=%s patterns=%s shapes=%s trips=%s failures=%s",
            import_id,
            stats.backend,
            stats.patterns_considered,
            stats.shapes_inserted,
            stats.trips_updated,
            stats.pair_failures,
        )
    except Exception:
        logger.exception("shape synthesis failed import_id=%s", import_id)


def _run_pipeline_rerun_task(import_id: uuid.UUID) -> None:
    settings = get_settings()
    init_chain_placeholder(import_id, settings)
    fi = SessionLocal()
    try:
        rerun_import = fi.get(models.FeedImport, import_id)
        rerun_feed_id = rerun_import.feed_id if rerun_import is not None else None
    finally:
        fi.close()
    if rerun_feed_id is not None:
        _maybe_synthesize_shapes(import_id, rerun_feed_id, settings)
    run_post_ingest_pipeline(import_id, settings)
    with_status = SessionLocal()
    try:
        fi = with_status.get(models.FeedImport, import_id)
        pipeline_ok = fi is not None and fi.status == "succeeded"
    finally:
        with_status.close()
    if pipeline_ok and settings.auto_analysis_chain:
        run_auto_analysis_chain(import_id, settings)
    if pipeline_ok and settings.auto_energy_after_ingest and not energy_skipped(settings):
        run_energy_after_import(import_id)


def _run_import_task(
    import_id: uuid.UUID,
    source_uri: str,
    cleanup_path: str | None = None,
    run_pipeline: bool = True,
) -> None:
    """Background entry point: opens its own session, runs ingest, persists status.

    Chained stages: ingest → shape synthesis (OSRM, when enabled and the feed
    lacks ``shapes.txt``) → post-ingest pipeline → optional FASTSim energy run.
    Each step is gated on the previous one finishing without ``status='failed'``.

    When ``run_pipeline`` is ``False`` only the GTFS load runs: ``ingest_feed``
    already sets ``status='succeeded'`` once the ZIP is parsed, so the import is
    left GTFS-loaded without re-running stages 2–4 or the energy run.
    """
    settings = get_settings()
    session = SessionLocal()
    run_energy = False
    run_chain = False
    if run_pipeline:
        init_chain_placeholder(import_id, settings)
    try:
        feed_import = session.get(models.FeedImport, import_id)
        if not feed_import:
            return
        try:
            ingest_feed(
                session,
                feed_import=feed_import,
                source_uri=source_uri,
                data_dir=Path(settings.data_dir),
            )
            session.commit()
            if run_pipeline:
                _maybe_synthesize_shapes(import_id, feed_import.feed_id, settings)
                run_post_ingest_pipeline(import_id, settings)
                feed_import = session.get(models.FeedImport, import_id)
                pipeline_ok = (
                    feed_import is not None and feed_import.status == "succeeded"
                )
                run_energy = (
                    settings.auto_energy_after_ingest
                    and pipeline_ok
                    and not energy_skipped(settings)
                )
                run_chain = settings.auto_analysis_chain and pipeline_ok
        except Exception as exc:
            session.rollback()
            feed_import = session.get(models.FeedImport, import_id)
            if feed_import is not None:
                try:
                    purge_gtfs_for_feed_import(
                        session,
                        feed_id=feed_import.feed_id,
                        feed_import_id=feed_import.id,
                    )
                except Exception:
                    logger.exception(
                        "GTFS purge after failed import import_id=%s",
                        import_id,
                    )
                feed_import.status = "failed"
                feed_import.error_log = f"{type(exc).__name__}: {exc}"
                feed_import.imported_at = datetime.utcnow()
                session.commit()
    finally:
        if cleanup_path:
            Path(cleanup_path).unlink(missing_ok=True)
        session.close()

    if run_chain:
        run_auto_analysis_chain(import_id, settings)
    if run_energy:
        run_energy_after_import(import_id)
