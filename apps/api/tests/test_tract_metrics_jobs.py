"""Tests for tract metrics job orchestration."""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock, patch

from app.services.tract_metrics_jobs import (
    create_tract_metrics_compute_job,
    execute_tract_metrics_for_run,
    run_tract_metrics_compute_job,
)


@patch("app.services.tract_metrics_jobs.derive_tract_metrics_for_run", return_value=7)
@patch("app.services.tract_metrics_jobs.compute_tract_metrics_for_run", return_value=9)
def test_execute_tract_metrics_for_run(mock_compute, mock_derive) -> None:
    db = MagicMock()
    run_id = uuid.uuid4()

    result = execute_tract_metrics_for_run(
        db,
        analysis_run_id=run_id,
        state_fips="20",
    )

    assert result == {"written": 9, "derived": 7}
    mock_compute.assert_called_once_with(
        db,
        analysis_run_id=run_id,
        state_fips="20",
        accessibility_run_id=None,
    )
    mock_derive.assert_called_once_with(
        db,
        state_fips="20",
        analysis_run_id=run_id,
    )


@patch("app.services.tract_metrics_jobs.run_job")
@patch("app.services.tract_metrics_jobs.create_job", return_value=uuid.uuid4())
def test_run_tract_metrics_compute_job(mock_create_job, mock_run_job) -> None:
    run_id = uuid.uuid4()
    job_id = run_tract_metrics_compute_job(
        analysis_run_id=run_id,
        state_fips="20",
        triggered_by="gap_analysis",
    )

    assert job_id == mock_create_job.return_value
    mock_create_job.assert_called_once()
    mock_run_job.assert_called_once()


@patch("app.services.tract_metrics_jobs.create_job", return_value=uuid.uuid4())
def test_create_tract_metrics_compute_job_records_trigger(mock_create_job) -> None:
    run_id = uuid.uuid4()
    job_id = create_tract_metrics_compute_job(
        analysis_run_id=run_id,
        state_fips="20",
        triggered_by="gap_analysis",
    )

    assert job_id == mock_create_job.return_value
    kwargs = mock_create_job.call_args.kwargs
    assert kwargs["kind"] == "tract_metrics_compute"
    assert kwargs["params"]["analysis_run_id"] == str(run_id)
    assert kwargs["params"]["triggered_by"] == "gap_analysis"
