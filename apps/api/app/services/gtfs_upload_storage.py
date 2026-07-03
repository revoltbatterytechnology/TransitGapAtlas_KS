"""Save uploaded GTFS ZIPs under DATA_DIR/uploads for ingest."""

from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import HTTPException, UploadFile


async def save_gtfs_zip_upload(
    upload: UploadFile,
    *,
    data_dir: Path,
    max_bytes: int,
) -> Path:
    """Stream upload to ``data_dir/uploads/<uuid>.zip``; validate ZIP magic bytes."""
    uploads_dir = (data_dir / "uploads").resolve()
    uploads_dir.mkdir(parents=True, exist_ok=True)
    dest = uploads_dir / f"{uuid.uuid4()}.zip"

    total = 0
    checked_magic = False

    try:
        with dest.open("wb") as out:
            while True:
                chunk = await upload.read(1024 * 1024)
                if not chunk:
                    break
                if not checked_magic:
                    if not chunk.startswith(b"PK"):
                        raise HTTPException(status_code=400, detail="file is not a ZIP archive")
                    checked_magic = True
                total += len(chunk)
                if total > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"upload exceeds maximum size ({max_bytes} bytes)",
                    )
                out.write(chunk)

        if not checked_magic:
            raise HTTPException(status_code=400, detail="empty upload")

        return dest
    except HTTPException:
        dest.unlink(missing_ok=True)
        raise
