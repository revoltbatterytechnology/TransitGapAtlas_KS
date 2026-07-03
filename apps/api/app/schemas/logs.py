from __future__ import annotations

import uuid
from typing import Any

from pydantic import BaseModel, Field


class LogReadResponse(BaseModel):
    log_kind: str
    feed_import_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None
    file: str
    offset: int
    limit: int
    count: int
    entries: list[dict[str, Any]] = Field(default_factory=list)
