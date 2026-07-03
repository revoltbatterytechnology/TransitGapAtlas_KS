"""NDJSON + console logger for analytical runs (insights, gap analysis).

Mirrors ``pipeline_log.py`` but writes one file per run id and exposes a
``RunLogger`` helper so service code can log a step both to the file and to the
Python logger (which Docker / ``make logs`` surfaces). Nothing in this module
imports gap_analysis or kpi_engine; it is shared infrastructure.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from app.config import get_settings

LogKind = Literal[
    "insights",
    "gap_analysis",
    "census_ingest",
    "taz_ingest",
    "shape_synthesis",
    "energy",
    "anomaly_scan",
    "job",
]

_KIND_PREFIX: dict[str, str] = {
    "insights": "insights",
    "gap_analysis": "gap",
    "census_ingest": "census",
    "taz_ingest": "taz",
    "shape_synthesis": "shape",
    "energy": "energy",
    "anomaly_scan": "anomaly",
    "job": "job",
}


def log_path(kind: LogKind, run_id: uuid.UUID | str) -> Path:
    settings = get_settings()
    log_dir = Path(settings.data_dir).resolve() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    prefix = _KIND_PREFIX[kind]
    return log_dir / f"{prefix}_{run_id}.ndjson"


def write_entry(
    kind: LogKind,
    run_id: uuid.UUID | str,
    *,
    step: str,
    msg: str,
    data: dict[str, Any] | None = None,
) -> None:
    """Append one NDJSON entry to the run log file."""

    path = log_path(kind, run_id)
    payload: dict[str, Any] = {
        "ts": datetime.now(UTC).isoformat(),
        "step": step,
        "msg": msg,
    }
    if data is not None:
        payload["data"] = data
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, default=str) + "\n")


class RunLogger:
    """Convenience wrapper that fans an entry out to both ndjson + logger."""

    def __init__(
        self,
        kind: LogKind,
        run_id: uuid.UUID | str,
        logger: logging.Logger,
    ) -> None:
        self.kind = kind
        self.run_id = str(run_id)
        self.logger = logger

    def info(self, step: str, msg: str, data: dict[str, Any] | None = None) -> None:
        write_entry(self.kind, self.run_id, step=step, msg=msg, data=data)
        if data is not None:
            self.logger.info(
                "[%s %s] %s: %s | %s",
                self.kind,
                self.run_id[:8],
                step,
                msg,
                _compact(data),
            )
        else:
            self.logger.info("[%s %s] %s: %s", self.kind, self.run_id[:8], step, msg)

    def warn(self, step: str, msg: str, data: dict[str, Any] | None = None) -> None:
        write_entry(self.kind, self.run_id, step=step, msg=f"WARN: {msg}", data=data)
        if data is not None:
            self.logger.warning(
                "[%s %s] %s: %s | %s",
                self.kind,
                self.run_id[:8],
                step,
                msg,
                _compact(data),
            )
        else:
            self.logger.warning(
                "[%s %s] %s: %s", self.kind, self.run_id[:8], step, msg
            )

    def error(self, step: str, msg: str, data: dict[str, Any] | None = None) -> None:
        write_entry(self.kind, self.run_id, step=step, msg=f"ERROR: {msg}", data=data)
        if data is not None:
            self.logger.error(
                "[%s %s] %s: %s | %s",
                self.kind,
                self.run_id[:8],
                step,
                msg,
                _compact(data),
            )
        else:
            self.logger.error("[%s %s] %s: %s", self.kind, self.run_id[:8], step, msg)


def _compact(data: dict[str, Any]) -> str:
    try:
        return json.dumps(data, default=str, separators=(",", ":"))[:600]
    except (TypeError, ValueError):
        return repr(data)[:600]


def delete_run_log(kind: LogKind, run_id: uuid.UUID | str) -> bool:
    """Remove the log file for a run; returns True if a file was removed."""

    path = log_path(kind, run_id)
    if path.exists():
        try:
            path.unlink()
            return True
        except OSError:
            return False
    return False
