"""Tract metrics compute and derive API."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db import get_session
from app.db import models
from app.services.job_runner import run_job, unlink_async_job_log
from app.services.state_scope import require_state_fips
from app.services.tract_metrics_derive import derive_tract_metrics_for_run
from app.services.tract_metrics_jobs import (
    create_tract_metrics_compute_job,
    delete_tract_metrics_compute_job_data,
    tract_metrics_job_handler,
)

router = APIRouter(prefix="/tract-metrics", tags=["tract-metrics"])


class TractMetricsComputeRequest(BaseModel):
    state_fips: str = Field(..., min_length=2, max_length=2)
    analysis_run_id: uuid.UUID
    accessibility_run_id: uuid.UUID | None = None


class TractMetricsJobAccepted(BaseModel):
    job_id: uuid.UUID
    status: str = "queued"


class TractMetricsDeriveResult(BaseModel):
    state_fips: str
    analysis_run_id: uuid.UUID
    updated: int


class TractMetricsJobDeleteResult(BaseModel):
    job_id: uuid.UUID
    rows_deleted: int


@router.post("/compute", response_model=TractMetricsJobAccepted, status_code=status.HTTP_202_ACCEPTED)
def trigger_tract_metrics_compute(
    payload: TractMetricsComputeRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_session),
) -> TractMetricsJobAccepted:
    try:
        resolved = require_state_fips(db, payload.state_fips)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    job_id = create_tract_metrics_compute_job(
        analysis_run_id=payload.analysis_run_id,
        state_fips=resolved,
        accessibility_run_id=payload.accessibility_run_id,
        triggered_by="manual",
    )

    def _runner() -> None:
        run_job(
            job_id,
            tract_metrics_job_handler(
                analysis_run_id=payload.analysis_run_id,
                state_fips=resolved,
                accessibility_run_id=payload.accessibility_run_id,
            ),
        )

    background_tasks.add_task(_runner)
    return TractMetricsJobAccepted(job_id=job_id)


@router.delete(
    "/runs/{job_id}",
    response_model=TractMetricsJobDeleteResult,
    summary="Delete a tract metrics compute job and the tract_metrics rows it produced.",
)
def delete_tract_metrics_compute_run(
    job_id: uuid.UUID,
    db: Session = Depends(get_session),
) -> TractMetricsJobDeleteResult:
    job = db.get(models.AsyncJob, job_id)
    if job is None:
        raise HTTPException(
            status_code=404, detail="tract metrics compute job not found"
        )
    try:
        counts = delete_tract_metrics_compute_job_data(
            db,
            kind=job.kind,
            status=job.status,
            params=dict(job.params or {}),
        )
    except ValueError as exc:
        msg = str(exc)
        if msg == "job is still active":
            raise HTTPException(status_code=409, detail=msg) from exc
        if msg == "not a tract metrics compute job":
            raise HTTPException(status_code=400, detail=msg) from exc
        raise HTTPException(status_code=400, detail=msg) from exc

    unlink_async_job_log(job_id)
    db.delete(job)
    db.commit()
    return TractMetricsJobDeleteResult(
        job_id=job_id, rows_deleted=counts["rows_deleted"]
    )


@router.post("/derive", response_model=TractMetricsDeriveResult)
def trigger_tract_metrics_derive(
    db: Session = Depends(get_session),
    state_fips: str = Query(..., min_length=2, max_length=2),
    analysis_run_id: uuid.UUID = Query(...),
) -> TractMetricsDeriveResult:
    try:
        resolved = require_state_fips(db, state_fips)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    updated = derive_tract_metrics_for_run(
        db, state_fips=resolved, analysis_run_id=analysis_run_id
    )
    return TractMetricsDeriveResult(
        state_fips=resolved, analysis_run_id=analysis_run_id, updated=updated
    )
