"""One-off: strip blank or header-only GTFS ``*.txt`` tables from stored archives.

r5 rejects zips that include empty optional tables (e.g. ``transfers.txt`` with
only a header row). Ingest now sanitizes on save; run this to fix archives that
were stored before that change.

Examples::

    docker compose exec api python -m app.scripts.strip_empty_gtfs_txt --dry-run
    docker compose exec api python -m app.scripts.strip_empty_gtfs_txt
"""

from __future__ import annotations

import argparse
import hashlib
import logging
from pathlib import Path

from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal, models
from app.services.gtfs_ingest import strip_empty_gtfs_txt_files

logger = logging.getLogger(__name__)


def _rewrite_archive(path: Path, cleaned: bytes, *, dry_run: bool) -> Path:
    new_checksum = hashlib.sha256(cleaned).hexdigest()
    new_path = path.with_name(f"{new_checksum}.gtfs.zip")
    if dry_run:
        return new_path

    new_path.write_bytes(cleaned)
    if new_path != path:
        path.unlink(missing_ok=True)
    return new_path


def _update_feed_imports(db, old_path: Path, new_path: Path, new_checksum: str) -> int:
    rows = list(
        db.scalars(
            select(models.FeedImport).where(models.FeedImport.storage_uri == str(old_path))
        ).all()
    )
    for row in rows:
        row.storage_uri = str(new_path)
        row.checksum = new_checksum
    if rows:
        db.commit()
    return len(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="Directory containing *.gtfs.zip files (default: DATA_DIR).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report changes without writing files or updating feed_imports.",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)

    settings = get_settings()
    data_dir = (args.data_dir or Path(settings.data_dir)).resolve()
    if not data_dir.is_dir():
        raise SystemExit(f"data directory not found: {data_dir}")

    archives = sorted(data_dir.glob("*.gtfs.zip"))
    if not archives:
        logger.info("no *.gtfs.zip files under %s", data_dir)
        return

    changed = 0
    with SessionLocal() as db:
        for path in archives:
            raw = path.read_bytes()
            cleaned, removed = strip_empty_gtfs_txt_files(raw)
            if not removed:
                continue

            new_checksum = hashlib.sha256(cleaned).hexdigest()
            new_path = _rewrite_archive(path, cleaned, dry_run=args.dry_run)
            db_rows = 0
            if not args.dry_run:
                db_rows = _update_feed_imports(db, path, new_path, new_checksum)

            changed += 1
            logger.info(
                "%s %s: removed %s (db_rows=%s)",
                "would fix" if args.dry_run else "fixed",
                path.name,
                ", ".join(removed),
                db_rows,
            )

    logger.info(
        "done: %s %d of %d archives",
        "would change" if args.dry_run else "changed",
        changed,
        len(archives),
    )


if __name__ == "__main__":
    main()
