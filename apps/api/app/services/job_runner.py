"""Unified async job runner: status, logs, retries, progress, chaining.

Backed by the ``async_jobs`` table (see Alembic ``0009``). Long-running
operations across the platform — GTFS shape synthesis, census/TAZ ingest,
gap analysis, AI insights, energy runs — should funnel through this
abstraction so the web UI gets a consistent ``status / progress / logs``
shape regardless of which subsystem produced the work.

Design notes
------------
* Jobs are stored in PostgreSQL; this module never holds a SQLAlchemy
  session across threads. Each method opens its own short transaction.
* NDJSON logs live next to other run logs under ``DATA_DIR/logs/job_*.ndjson``
  and are wrapped by :class:`~app.services.analysis_log.RunLogger`.
* Retries are cooperative: the caller-provided ``func`` is invoked with a
  ``JobContext`` and can raise to trigger a retry up to ``max_attempts``.
* Chaining is metadata-only: callers stamp ``parent_job_id`` / append to
  ``child_job_ids`` when they enqueue downstream work.
"""

from __future__ import annotations

import logging
import time
import traceback
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import SessionLocal, models
from app.services.analysis_log import RunLogger

logger = logging.getLogger(__name__)


JobStatus = str  # 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'


@dataclass
class JobContext:
    """Context handed to the ``func`` passed to :func:`run_job`."""

    job_id: uuid.UUID
    kind: str
    params: dict[str, Any]
    scope: dict[str, Any]
    attempt: int
    log: RunLogger

    def progress(self, *, stage: str, percent: float | None = None, message: str | None = None) -> None:
        update_progress(self.job_id, stage=stage, percent=percent, message=message)
        if message:
            self.log.info(stage, message)


def create_job(
    *,
    kind: str,
    params: dict[str, Any] | None = None,
    scope: dict[str, Any] | None = None,
    parent_job_id: uuid.UUID | None = None,
    organization_id: uuid.UUID | None = None,
    max_attempts: int = 1,
) -> uuid.UUID:
    """Insert a queued job row and return its id."""
    session = SessionLocal()
    try:
        job = models.AsyncJob(
            kind=kind,
            status="queued",
            organization_id=organization_id,
            params=params or {},
            scope=scope or {},
            parent_job_id=parent_job_id,
            max_attempts=max(1, int(max_attempts)),
        )
        session.add(job)
        session.flush()
        if parent_job_id is not None:
            parent = session.get(models.AsyncJob, parent_job_id)
            if parent is not None:
                children = list(parent.child_job_ids or [])
                children.append(str(job.id))
                parent.child_job_ids = children
        session.commit()
        return job.id
    finally:
        session.close()


def get_job(job_id: uuid.UUID) -> models.AsyncJob | None:
    session = SessionLocal()
    try:
        return session.get(models.AsyncJob, job_id)
    finally:
        session.close()


def list_jobs(
    *,
    kind: str | None = None,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[models.AsyncJob]:
    session = SessionLocal()
    try:
        stmt = select(models.AsyncJob).order_by(models.AsyncJob.created_at.desc())
        if kind:
            stmt = stmt.where(models.AsyncJob.kind == kind)
        if status:
            stmt = stmt.where(models.AsyncJob.status == status)
        stmt = stmt.offset(offset).limit(limit)
        return list(session.scalars(stmt).all())
    finally:
        session.close()


def update_progress(
    job_id: uuid.UUID,
    *,
    stage: str,
    percent: float | None = None,
    message: str | None = None,
) -> None:
    session = SessionLocal()
    try:
        job = session.get(models.AsyncJob, job_id)
        if job is None:
            return
        progress = dict(job.progress or {})
        progress["stage"] = stage
        if percent is not None:
            progress["percent"] = max(0.0, min(100.0, float(percent)))
        if message is not None:
            progress["message"] = message
        progress["updated_at"] = datetime.utcnow().isoformat()
        job.progress = progress
        session.commit()
    finally:
        session.close()


def _set_status(
    session: Session,
    job_id: uuid.UUID,
    status: JobStatus,
    *,
    attempt: int | None = None,
    error: str | None = None,
    result: dict[str, Any] | None = None,
    started: bool = False,
    finished: bool = False,
) -> None:
    job = session.get(models.AsyncJob, job_id)
    if job is None:
        return
    job.status = status
    if attempt is not None:
        job.attempts = attempt
    if error is not None:
        job.error_log = error
    if result is not None:
        job.result = result
    if started:
        job.started_at = datetime.utcnow()
    if finished:
        job.finished_at = datetime.utcnow()


@contextmanager
def _short_session() -> Iterator[Session]:
    s = SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def _result_indicates_failure(result: dict[str, Any] | None) -> str | None:
    """Return an error message when a job func returned failure without raising."""
    if not result:
        return None
    status = result.get("status")
    if status in ("failed", "missing", "error"):
        err = result.get("error") or result.get("message")
        return str(err) if err else f"job reported status={status}"
    return None


def run_job(
    job_id: uuid.UUID,
    func: Callable[[JobContext], dict[str, Any] | None],
) -> None:
    """Execute ``func`` for an existing job row with retries + logging.

    The callable receives a :class:`JobContext`; its return value (if any)
    is persisted as ``async_jobs.result``. Exceptions trigger retries until
    ``max_attempts`` is exhausted, then mark the job ``failed``.
    """
    with _short_session() as s:
        job = s.get(models.AsyncJob, job_id)
        if job is None:
            logger.warning("run_job: job %s missing", job_id)
            return
        kind = job.kind
        params = dict(job.params or {})
        scope = dict(job.scope or {})
        max_attempts = max(1, int(job.max_attempts or 1))

    run_log = RunLogger("job", job_id, logger)
    run_log.info("start", f"running job kind={kind}", {"max_attempts": max_attempts})

    last_error: str | None = None
    result: dict[str, Any] | None = None
    for attempt in range(1, max_attempts + 1):
        with _short_session() as s:
            _set_status(
                s,
                job_id,
                "running",
                attempt=attempt,
                started=(attempt == 1),
            )
        ctx = JobContext(
            job_id=job_id,
            kind=kind,
            params=params,
            scope=scope,
            attempt=attempt,
            log=run_log,
        )
        try:
            result = func(ctx) or {}
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            tb = traceback.format_exc()
            run_log.error("attempt_failed", last_error, {"attempt": attempt, "trace": tb[-1500:]})
            if attempt < max_attempts:
                time.sleep(min(30.0, 1.5 ** attempt))
                continue
            with _short_session() as s:
                _set_status(
                    s,
                    job_id,
                    "failed",
                    attempt=attempt,
                    error=last_error,
                    finished=True,
                )
            return
        else:
            fail_msg = _result_indicates_failure(result)
            if fail_msg:
                run_log.error("job_failed", fail_msg, {"attempt": attempt})
                with _short_session() as s:
                    _set_status(
                        s,
                        job_id,
                        "failed",
                        attempt=attempt,
                        error=fail_msg,
                        result=result,
                        finished=True,
                    )
                return
            with _short_session() as s:
                _set_status(
                    s,
                    job_id,
                    "succeeded",
                    attempt=attempt,
                    result=result,
                    finished=True,
                )
            run_log.info("done", "job succeeded", {"attempt": attempt})
            return


def enqueue_and_run(
    *,
    kind: str,
    func: Callable[[JobContext], dict[str, Any] | None],
    params: dict[str, Any] | None = None,
    scope: dict[str, Any] | None = None,
    parent_job_id: uuid.UUID | None = None,
    max_attempts: int = 1,
) -> uuid.UUID:
    """Convenience: create a job row and execute it inline (call from a BackgroundTask).

    For chained pipelines callers can pass the new job id as ``parent_job_id``
    when enqueuing subsequent stages.
    """
    job_id = create_job(
        kind=kind,
        params=params,
        scope=scope,
        parent_job_id=parent_job_id,
        max_attempts=max_attempts,
    )
    run_job(job_id, func)
    return job_id


def unlink_async_job_log(job_id: uuid.UUID) -> None:
    settings = get_settings()
    log_path = Path(settings.data_dir).resolve() / "logs" / f"job_{job_id}.ndjson"
    if log_path.exists():
        try:
            log_path.unlink()
        except OSError:
            pass
