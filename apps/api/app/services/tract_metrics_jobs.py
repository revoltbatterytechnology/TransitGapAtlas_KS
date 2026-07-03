"""Async job wrapper for tract metrics compute + derive."""

from __future__ import annotations

import logging
import uuid
from typing import Any, Callable

from sqlalchemy import text

from app.db import SessionLocal
from app.services.job_runner import create_job, run_job
from app.services.tract_metrics import compute_tract_metrics_for_run
from app.services.tract_metrics_derive import derive_tract_metrics_for_run

logger = logging.getLogger(__name__)


def execute_tract_metrics_for_run(
    db,
    *,
    analysis_run_id: uuid.UUID,
    state_fips: str,
    accessibility_run_id: uuid.UUID | None = None,
) -> dict[str, int]:
    written = compute_tract_metrics_for_run(
        db,
        analysis_run_id=analysis_run_id,
        state_fips=state_fips,
        accessibility_run_id=accessibility_run_id,
    )
    derived = derive_tract_metrics_for_run(
        db,
        state_fips=state_fips,
        analysis_run_id=analysis_run_id,
    )
    return {"written": written, "derived": derived}


def create_tract_metrics_compute_job(
    *,
    analysis_run_id: uuid.UUID,
    state_fips: str,
    accessibility_run_id: uuid.UUID | None = None,
    triggered_by: str = "manual",
) -> uuid.UUID:
    state_fips = state_fips.zfill(2)
    return create_job(
        kind="tract_metrics_compute",
        params={
            "state_fips": state_fips,
            "analysis_run_id": str(analysis_run_id),
            "accessibility_run_id": (
                str(accessibility_run_id) if accessibility_run_id else None
            ),
            "triggered_by": triggered_by,
        },
        scope={"state_fips": state_fips},
    )


def delete_tract_metrics_compute_job_data(
    db,
    *,
    kind: str,
    status: str,
    params: dict[str, Any],
) -> dict[str, int]:
    """Remove the tract_metrics rows produced by a tract metrics compute job.

    Rows are keyed by (state_fips, geoid, analysis_run_id); deleting by the
    job's analysis_run_id clears the slice this job computed. Reruns for the
    same analysis run write the same rows, so this is idempotent.
    """
    if kind != "tract_metrics_compute":
        raise ValueError("not a tract metrics compute job")

    run_id_raw = params.get("analysis_run_id")
    if not run_id_raw:
        raise ValueError("job has no analysis_run_id")

    clauses = ["analysis_run_id = :run_id"]
    bind: dict[str, Any] = {"run_id": str(run_id_raw)}
    state_fips_raw = str(params.get("state_fips") or "").strip()
    if state_fips_raw:
        clauses.append("state_fips = :state_fips")
        bind["state_fips"] = state_fips_raw.zfill(2)

    result = db.execute(
        text(f"DELETE FROM tract_metrics WHERE {' AND '.join(clauses)}"),
        bind,
    )
    return {"rows_deleted": int(result.rowcount or 0)}


def tract_metrics_job_handler(
    *,
    analysis_run_id: uuid.UUID,
    state_fips: str,
    accessibility_run_id: uuid.UUID | None = None,
) -> Callable[..., dict[str, Any]]:
    state_fips = state_fips.zfill(2)

    def _do(_ctx) -> dict[str, Any]:
        session = SessionLocal()
        try:
            result = execute_tract_metrics_for_run(
                session,
                analysis_run_id=analysis_run_id,
                state_fips=state_fips,
                accessibility_run_id=accessibility_run_id,
            )
            result["analysis_run_id"] = str(analysis_run_id)
            return result
        finally:
            session.close()

    return _do


def run_tract_metrics_compute_job(
    *,
    analysis_run_id: uuid.UUID,
    state_fips: str,
    accessibility_run_id: uuid.UUID | None = None,
    triggered_by: str = "manual",
) -> uuid.UUID:
    """Create an async job, run compute + derive to completion, return job id."""
    job_id = create_tract_metrics_compute_job(
        analysis_run_id=analysis_run_id,
        state_fips=state_fips,
        accessibility_run_id=accessibility_run_id,
        triggered_by=triggered_by,
    )
    run_job(
        job_id,
        tract_metrics_job_handler(
            analysis_run_id=analysis_run_id,
            state_fips=state_fips,
            accessibility_run_id=accessibility_run_id,
        ),
    )
    return job_id


def run_tract_metrics_after_gap_analysis(
    *,
    analysis_run_id: uuid.UUID,
    state_fips: str,
) -> uuid.UUID:
    """Run tract metrics immediately after a successful gap analysis run."""
    from app.db import SessionLocal
    from app.services.county_scores import latest_accessibility_run_id

    state_fips = state_fips.zfill(2)
    accessibility_run_id: uuid.UUID | None = None
    session = SessionLocal()
    try:
        accessibility_run_id = latest_accessibility_run_id(session, state_fips=state_fips)
    finally:
        session.close()

    logger.info(
        "tract metrics auto-run for gap analysis run_id=%s state_fips=%s accessibility_run_id=%s",
        analysis_run_id,
        state_fips,
        accessibility_run_id,
    )
    return run_tract_metrics_compute_job(
        analysis_run_id=analysis_run_id,
        state_fips=state_fips,
        accessibility_run_id=accessibility_run_id,
        triggered_by="gap_analysis",
    )
