from __future__ import annotations

import json
import uuid
from enum import Enum
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query

from app.config import get_settings
from app.schemas.logs import LogReadResponse

router = APIRouter(prefix="/logs", tags=["logs"])


class LogKind(str, Enum):
    pipeline = "pipeline"
    pipeline_detail = "pipeline_detail"
    ingest_sources = "ingest_sources"
    census_ingest = "census_ingest"
    insights = "insights"
    gap_analysis = "gap_analysis"
    energy = "energy"


_RUN_ID_KINDS = {LogKind.insights, LogKind.gap_analysis, LogKind.energy}


def _resolve_log_path(
    kind: LogKind,
    *,
    feed_import_id: uuid.UUID | None,
    run_id: uuid.UUID | None,
) -> Path:
    settings = get_settings()
    log_dir = Path(settings.data_dir).resolve() / "logs"
    if kind == LogKind.ingest_sources:
        return log_dir / "ingest_sources.ndjson"
    if kind == LogKind.census_ingest:
        return log_dir / "census_ingest.ndjson"
    if kind in _RUN_ID_KINDS:
        if run_id is None:
            raise HTTPException(
                status_code=422,
                detail="run_id is required for this log_kind",
            )
        if kind == LogKind.insights:
            return log_dir / f"insights_{run_id}.ndjson"
        if kind == LogKind.gap_analysis:
            return log_dir / f"gap_{run_id}.ndjson"
        return log_dir / f"energy_{run_id}.ndjson"
    if feed_import_id is None:
        raise HTTPException(status_code=422, detail="feed_import_id is required for this log_kind")
    if kind == LogKind.pipeline:
        return log_dir / f"pipeline_{feed_import_id}.log"
    return log_dir / f"pipeline_detail_{feed_import_id}.ndjson"


@router.get("/read", response_model=LogReadResponse)
def read_logs(
    log_kind: LogKind = Query(),
    feed_import_id: uuid.UUID | None = Query(default=None),
    run_id: uuid.UUID | None = Query(default=None),
    offset: int = Query(default=0, ge=0, le=10_000_000),
    limit: int = Query(default=500, ge=1, le=20_000),
) -> LogReadResponse:
    path = _resolve_log_path(
        log_kind, feed_import_id=feed_import_id, run_id=run_id
    )
    if not path.is_file():
        raise HTTPException(status_code=404, detail="log file not found")

    entries: list[dict] = []
    skipped = 0
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            stripped = line.strip()
            if not stripped:
                continue
            if skipped < offset:
                skipped += 1
                continue
            if len(entries) >= limit:
                break
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, dict):
                    entries.append(parsed)
                else:
                    entries.append({"value": parsed})
            except json.JSONDecodeError:
                entries.append({"raw": stripped, "parse_error": True})

    return LogReadResponse(
        log_kind=log_kind.value,
        feed_import_id=feed_import_id,
        run_id=run_id,
        file=str(path),
        offset=offset,
        limit=limit,
        count=len(entries),
        entries=entries,
    )
