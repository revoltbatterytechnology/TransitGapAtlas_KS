"""Per-import NDJSON trace: inputs/outputs per step (truncated for size)."""

from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_SECRET_KEYS = re.compile(r"(key|token|secret|password|api_key)", re.I)


def truncate_for_log(
    obj: Any,
    *,
    max_str: int = 800,
    max_list: int = 1,
    max_dict_keys: int = 35,
    max_depth: int = 8,
    _depth: int = 0,
) -> Any:
    """Shrink structures for NDJSON: first list item only, short strings, limited depth."""
    if _depth >= max_depth:
        return "…"
    if obj is None or isinstance(obj, bool | int | float):
        return obj
    if isinstance(obj, str):
        return obj[:max_str] + ("…" if len(obj) > max_str else "")
    if isinstance(obj, list):
        head = [
            truncate_for_log(x, max_str=max_str, max_list=max_list, max_dict_keys=max_dict_keys, max_depth=max_depth, _depth=_depth + 1)
            for x in obj[:max_list]
        ]
        if len(obj) > max_list:
            head.append(f"… (+{len(obj) - max_list} more)")
        return head
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for i, (k, v) in enumerate(obj.items()):
            if i >= max_dict_keys:
                out["…"] = f"+{len(obj) - max_dict_keys} keys"
                break
            sk = str(k)[:80]
            out[sk] = truncate_for_log(
                v,
                max_str=max_str,
                max_list=max_list,
                max_dict_keys=max_dict_keys,
                max_depth=max_depth,
                _depth=_depth + 1,
            )
        return out
    return str(obj)[:max_str]


def redact_secrets(obj: Any) -> Any:
    """Remove obvious secret fields from dict-like structures (shallow recurse)."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            ks = str(k)
            if _SECRET_KEYS.search(ks):
                out[ks] = "***REDACTED***"
            elif isinstance(v, dict):
                out[ks] = redact_secrets(v)
            elif isinstance(v, list):
                out[ks] = [redact_secrets(x) if isinstance(x, dict) else x for x in v[:5]]
            else:
                out[ks] = v
        return out
    return obj


def append_pipeline_detail(
    data_dir: Path,
    feed_import_id: uuid.UUID,
    *,
    phase: str,
    stage: int | None,
    step: str,
    input_data: Any | None = None,
    output_data: Any | None = None,
    duration_ms: float | None = None,
) -> None:
    """Append one JSON line to `logs/pipeline_detail_{import_id}.ndjson`.

    Use ``input_data`` / ``output_data`` only (stored in NDJSON as ``input`` / ``output`` keys).
    Avoid a formal parameter named ``input`` — some call paths treat it as invalid.
    """

    log_dir = data_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / f"pipeline_detail_{feed_import_id}.ndjson"
    rec: dict[str, Any] = {
        "ts": datetime.now(UTC).isoformat(),
        "phase": phase,
        "step": step,
    }
    if stage is not None:
        rec["stage"] = stage
    if duration_ms is not None:
        rec["duration_ms"] = round(duration_ms, 2)
    if input_data is not None:
        rec["input"] = truncate_for_log(redact_secrets(input_data))
    if output_data is not None:
        rec["output"] = truncate_for_log(redact_secrets(output_data))
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, default=str) + "\n")

def maybe_append_detail(
    settings: Any,
    data_dir: Path,
    feed_import_id: uuid.UUID,
    **kwargs: Any,
) -> None:
    """No-op when ``pipeline_detail_log`` is False on settings."""
    if not getattr(settings, "pipeline_detail_log", True):
        return
    if "input" in kwargs:
        kwargs["input_data"] = kwargs.pop("input")
    if "output" in kwargs:
        kwargs["output_data"] = kwargs.pop("output")
    append_pipeline_detail(data_dir, feed_import_id, **kwargs)
