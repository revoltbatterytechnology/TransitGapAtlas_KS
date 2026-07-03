"""Manual r5py TransportNetwork management.

Schedule-aware travel-time matrices are computed inside the
accessibility pipeline — not exposed as standalone routing endpoints.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, BackgroundTasks, Depends, status
from sqlalchemy.orm import Session

from app.db import get_session
from app.schemas.routing import NetworkRebuildResponse, NetworkStatusResponse
from app.services import r5_network
from app.services.job_runner import create_job, run_job

router = APIRouter(prefix="/routing", tags=["routing"])

logger = logging.getLogger(__name__)


@router.get(
    "/network/status",
    response_model=NetworkStatusResponse,
    summary="Inspect the r5py TransportNetwork bundle (OSM + GTFS)",
)
def get_network_status(db: Session = Depends(get_session)) -> NetworkStatusResponse:
    status_obj = r5_network.network_status(db)
    return NetworkStatusResponse(**status_obj.__dict__)


@router.post(
    "/network/rebuild",
    response_model=NetworkRebuildResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Force a rebuild of the cached r5 TransportNetwork",
)
def trigger_network_rebuild(background_tasks: BackgroundTasks) -> NetworkRebuildResponse:
    job_id = create_job(
        kind="r5_graph_build",
        params={"trigger": "manual"},
        max_attempts=1,
    )

    def _do(ctx) -> dict:
        ctx.progress(stage="r5_build", message="rebuilding r5py TransportNetwork")
        return r5_network.build_network_job(
            job_id=ctx.job_id, run_log=ctx.log, force_rebuild=True
        )

    def _runner() -> None:
        try:
            run_job(job_id, _do)
        except Exception:  # noqa: BLE001
            logger.exception("r5 manual rebuild job failed (%s)", job_id)

    background_tasks.add_task(_runner)
    return NetworkRebuildResponse(job_id=str(job_id), status="queued")
