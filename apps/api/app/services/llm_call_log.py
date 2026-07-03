"""Dedicated NDJSON log of every LLM call.

Separate from the per-run insights log (``analysis_log``): this records the full
LLM interaction — input (system + payload), output (raw + parsed), the model,
wall-clock duration, and token usage — so calls can be audited / costed later.
One file per insight run: ``{DATA_DIR}/logs/llm_{run_id}.ndjson`` (falls back to
``llm_calls.ndjson`` when no run id is supplied). Best-effort: any logging error
is swallowed so it never breaks an insight run.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config import get_settings

logger = logging.getLogger(__name__)


def llm_log_path(run_id: str | uuid.UUID | None) -> Path:
    settings = get_settings()
    log_dir = Path(settings.data_dir).resolve() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    name = f"llm_{run_id}.ndjson" if run_id else "llm_calls.ndjson"
    return log_dir / name


def log_llm_call(
    *,
    run_id: str | uuid.UUID | None,
    stage: str | None,
    model: str | None,
    status: str,
    duration_ms: int,
    system: str,
    payload: Any,
    raw_output: str | None = None,
    parsed: dict[str, Any] | None = None,
    usage: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    """Append one LLM-call record. ``status`` is one of:
    ``ok`` | ``no_key`` | ``http_error`` | ``invalid_envelope`` | ``exception``.
    """
    settings = get_settings()
    if not settings.llm_call_log_enabled:
        return
    record: dict[str, Any] = {
        "ts": datetime.now(UTC).isoformat(),
        "run_id": str(run_id) if run_id else None,
        "stage": stage,
        "model": model,
        "status": status,
        "duration_ms": duration_ms,
        "tokens": usage or {},
        "input": {"system": system, "payload": payload},
        "output": {"raw": raw_output, "parsed": parsed},
    }
    if error:
        record["error"] = error
    try:
        path = llm_log_path(run_id)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, default=str) + "\n")
    except Exception:  # noqa: BLE001
        logger.exception("failed to write LLM call log")
