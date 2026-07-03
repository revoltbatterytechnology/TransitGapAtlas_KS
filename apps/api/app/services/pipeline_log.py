"""Short one-line logs for post-ingest pipeline stages."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path


def write_pipeline_log(
    data_dir: Path,
    feed_import_id: uuid.UUID,
    *,
    stage: int,
    step: str,
    message: str,
    **fields: object,
) -> None:
    log_dir = data_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / f"pipeline_{feed_import_id}.log"
    payload = {"ts": datetime.now(UTC).isoformat(), "stage": stage, "step": step, "msg": message}
    if fields:
        payload["data"] = fields
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, default=str) + "\n")
