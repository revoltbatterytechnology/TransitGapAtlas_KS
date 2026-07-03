"""Unit tests for async job runner helpers."""

from __future__ import annotations

from app.services.job_runner import _result_indicates_failure


def test_result_indicates_failure_on_failed_status() -> None:
    msg = _result_indicates_failure({"status": "failed", "error": "boom"})
    assert msg == "boom"


def test_result_indicates_failure_on_missing_status() -> None:
    msg = _result_indicates_failure({"status": "missing"})
    assert msg == "job reported status=missing"


def test_result_indicates_failure_none_on_success() -> None:
    assert _result_indicates_failure({"status": "succeeded", "rows": 3}) is None
    assert _result_indicates_failure({}) is None
    assert _result_indicates_failure(None) is None
