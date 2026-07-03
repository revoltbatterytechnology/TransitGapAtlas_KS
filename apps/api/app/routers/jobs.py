"""Unified async-job API: status, progress, logs, parent/child chaining."""

from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_session, models
from app.services.state_scope import async_job_state_filter, resolve_state_fips

router = APIRouter(prefix="/jobs", tags=["jobs"])


class JobRead(BaseModel):
    id: uuid.UUID
    kind: str
    status: str
    params: dict
    scope: dict
    progress: dict
    result: dict
    error_log: str | None
    attempts: int
    max_attempts: int
    parent_job_id: uuid.UUID | None
    child_job_ids: list[str]
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


@router.get("", response_model=list[JobRead])
def list_jobs(
    db: Session = Depends(get_session),
    kind: str | None = Query(default=None, description="Filter by job kind"),
    status: str | None = Query(default=None, description="queued|running|succeeded|failed|cancelled"),
    state_fips: str | None = Query(default=None, description="Filter by state (2-digit FIPS or USPS)"),
    parent_job_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[JobRead]:
    stmt = select(models.AsyncJob).order_by(models.AsyncJob.created_at.desc())
    if kind:
        stmt = stmt.where(models.AsyncJob.kind == kind)
    if status:
        stmt = stmt.where(models.AsyncJob.status == status)
    if state_fips:
        try:
            resolved = resolve_state_fips(db, state_fips)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if resolved is not None:
            stmt = stmt.where(async_job_state_filter(resolved))
    if parent_job_id is not None:
        stmt = stmt.where(models.AsyncJob.parent_job_id == parent_job_id)
    rows = db.scalars(stmt.offset(offset).limit(limit)).all()
    return [JobRead.model_validate(r) for r in rows]


@router.get("/{job_id}", response_model=JobRead)
def get_job(job_id: uuid.UUID, db: Session = Depends(get_session)) -> JobRead:
    job = db.get(models.AsyncJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    return JobRead.model_validate(job)


@router.get("/{job_id}/logs")
def get_job_logs(job_id: uuid.UUID, tail: int = Query(default=400, ge=1, le=5000)) -> dict:
    settings = get_settings()
    path = Path(settings.data_dir).resolve() / "logs" / f"job_{job_id}.ndjson"
    if not path.exists():
        return {"job_id": str(job_id), "lines": []}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {"job_id": str(job_id), "lines": []}
    return {"job_id": str(job_id), "lines": lines[-tail:]}
