"""r5py TransportNetwork build + cache for schedule-aware transit routing.

The build is heavy (loads OSM PBF + every GTFS ZIP through Conveyal R5 over
JPype) so we keep a single in-process ``TransportNetwork`` instance and only
rebuild when the inputs change.

Inputs
------
* **OSM PBF** — Kansas extract from Geofabrik (``R5_OSM_PBF_PATH``).
* **GTFS ZIPs** — every ``feed_imports`` row whose ``storage_uri`` still
  points to a file on disk (these are produced by ``gtfs_ingest.py``).

Cache layout (``DATA_DIR/r5`` by default)::

    r5/
      bundle/<network_id>/        symlinks to OSM PBF + GTFS ZIPs
      manifest.json               last successful build summary

The manifest carries the input fingerprint (OSM mtime, GTFS checksums) so a
rebuild is a no-op when nothing has changed. Successful builds also update
the in-memory cached network and timestamp.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import SessionLocal, models
from app.services.analysis_log import RunLogger

logger = logging.getLogger(__name__)


class R5NetworkError(RuntimeError):
    """Raised when the TransportNetwork cannot be built or loaded."""


@dataclass
class BundleFeed:
    feed_import_id: uuid.UUID
    agency_feed_name: str | None
    storage_uri: Path
    checksum: str | None


@dataclass
class BundleInputs:
    osm_pbf: Path
    feeds: list[BundleFeed] = field(default_factory=list)

    def signature(self) -> str:
        """Stable fingerprint over OSM mtime + GTFS checksums/sizes."""
        parts: list[str] = []
        if self.osm_pbf.exists():
            stat = self.osm_pbf.stat()
            parts.append(f"osm:{int(stat.st_mtime)}:{stat.st_size}")
        else:
            parts.append("osm:missing")
        for feed in sorted(self.feeds, key=lambda f: str(f.feed_import_id)):
            token = feed.checksum or ""
            if feed.storage_uri.exists():
                size = feed.storage_uri.stat().st_size
                token = token or f"size:{size}"
            parts.append(f"feed:{feed.feed_import_id}:{token}")
        return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]


@dataclass
class NetworkStatus:
    available: bool
    osm_pbf_path: str | None
    osm_pbf_exists: bool
    feed_count: int
    feeds: list[dict[str, Any]]
    last_built_at: str | None
    signature: str | None
    cache_dir: str
    error: str | None = None


_CACHE_LOCK = threading.Lock()
_CACHED_NETWORK: Any | None = None
_CACHED_SIGNATURE: str | None = None
_CACHED_BUILT_AT: datetime | None = None


def _settings() -> Settings:
    return get_settings()


def _bundle_root(settings: Settings | None = None) -> Path:
    cfg = settings or _settings()
    root = Path(cfg.r5_data_dir_resolved)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _manifest_path(settings: Settings | None = None) -> Path:
    return _bundle_root(settings) / "manifest.json"


def _resolve_inputs(db: Session, settings: Settings) -> BundleInputs:
    if not settings.r5_osm_pbf_path:
        raise R5NetworkError(
            "R5_OSM_PBF_PATH is not configured; download a state-level OSM "
            "extract (e.g. kansas-latest.osm.pbf from Geofabrik) and set "
            "R5_OSM_PBF_PATH to its absolute path."
        )
    osm_path = Path(settings.r5_osm_pbf_path)
    if not osm_path.is_file():
        raise R5NetworkError(
            f"R5_OSM_PBF_PATH does not exist: {osm_path}. Download a Geofabrik "
            "OSM extract and mount it into the API container."
        )

    rows = db.execute(
        select(
            models.FeedImport.id,
            models.FeedImport.storage_uri,
            models.FeedImport.checksum,
            models.Feed.name,
        )
        .join(models.Feed, models.Feed.id == models.FeedImport.feed_id)
        .where(models.FeedImport.status == "succeeded")
        .where(models.FeedImport.storage_uri.isnot(None))
        .order_by(models.FeedImport.created_at.desc())
    ).all()

    feeds: list[BundleFeed] = []
    seen_feeds: set[uuid.UUID] = set()
    for fi_id, storage_uri, checksum, feed_name in rows:
        path = Path(storage_uri)
        if not path.is_file():
            continue
        if fi_id in seen_feeds:
            continue
        seen_feeds.add(fi_id)
        feeds.append(
            BundleFeed(
                feed_import_id=fi_id,
                agency_feed_name=feed_name,
                storage_uri=path,
                checksum=checksum,
            )
        )

    if not feeds:
        raise R5NetworkError(
            "no GTFS imports with on-disk storage_uri are available; ingest "
            "at least one feed before building the r5 graph."
        )

    return BundleInputs(osm_pbf=osm_path, feeds=feeds)


def _stage_bundle(inputs: BundleInputs, settings: Settings) -> Path:
    """Materialise the bundle directory r5py reads: OSM PBF + GTFS zip copies."""
    signature = inputs.signature()
    bundle_dir = _bundle_root(settings) / "bundle" / signature
    bundle_dir.mkdir(parents=True, exist_ok=True)

    osm_target = bundle_dir / inputs.osm_pbf.name
    _refresh_link(osm_target, inputs.osm_pbf)

    for feed in inputs.feeds:
        stem = feed.storage_uri.stem
        target_name = f"{stem}.zip" if not stem.endswith(".zip") else stem
        target = bundle_dir / target_name
        _refresh_link(target, feed.storage_uri)
    return bundle_dir


def _refresh_link(target: Path, source: Path) -> None:
    """Hard-link the source into the bundle (falls back to copy on cross-device)."""
    try:
        if target.exists() or target.is_symlink():
            target.unlink()
    except OSError:
        pass
    try:
        os.link(source, target)
    except OSError:
        try:
            target.symlink_to(source)
        except OSError:
            target.write_bytes(source.read_bytes())


def network_status(db: Session | None = None) -> NetworkStatus:
    settings = _settings()
    osm_path = settings.r5_osm_pbf_path
    osm_exists = bool(osm_path) and Path(osm_path).is_file()

    manifest: dict[str, Any] = {}
    manifest_file = _manifest_path(settings)
    if manifest_file.is_file():
        try:
            manifest = json.loads(manifest_file.read_text())
        except (json.JSONDecodeError, OSError):
            manifest = {}

    feeds_meta: list[dict[str, Any]] = []
    feed_count = 0
    if db is not None:
        try:
            inputs = _resolve_inputs(db, settings)
            feed_count = len(inputs.feeds)
            feeds_meta = [
                {
                    "feed_import_id": str(f.feed_import_id),
                    "agency_feed_name": f.agency_feed_name,
                    "storage_uri": str(f.storage_uri),
                    "checksum": f.checksum,
                }
                for f in inputs.feeds
            ]
        except R5NetworkError as exc:
            return NetworkStatus(
                available=_CACHED_NETWORK is not None,
                osm_pbf_path=osm_path,
                osm_pbf_exists=osm_exists,
                feed_count=0,
                feeds=[],
                last_built_at=_CACHED_BUILT_AT.isoformat() if _CACHED_BUILT_AT else manifest.get("built_at"),
                signature=_CACHED_SIGNATURE or manifest.get("signature"),
                cache_dir=str(_bundle_root(settings)),
                error=str(exc),
            )

    return NetworkStatus(
        available=_CACHED_NETWORK is not None,
        osm_pbf_path=osm_path,
        osm_pbf_exists=osm_exists,
        feed_count=feed_count,
        feeds=feeds_meta,
        last_built_at=_CACHED_BUILT_AT.isoformat() if _CACHED_BUILT_AT else manifest.get("built_at"),
        signature=_CACHED_SIGNATURE or manifest.get("signature"),
        cache_dir=str(_bundle_root(settings)),
        error=None,
    )


def is_available() -> bool:
    return _CACHED_NETWORK is not None


def get_network(
    *,
    db: Session | None = None,
    force_rebuild: bool = False,
    run_log: RunLogger | None = None,
) -> Any:
    """Return a cached ``r5py.TransportNetwork``; build it on demand.

    Callers without a ``Session`` will get the cached network when one exists
    but cannot trigger a fresh build (we need DB rows to find GTFS ZIPs).
    """
    global _CACHED_NETWORK, _CACHED_SIGNATURE, _CACHED_BUILT_AT

    with _CACHE_LOCK:
        if _CACHED_NETWORK is not None and not force_rebuild:
            return _CACHED_NETWORK

        if db is None:
            if _CACHED_NETWORK is not None:
                return _CACHED_NETWORK
            raise R5NetworkError(
                "r5 TransportNetwork is not loaded; pass a Session so it can be built."
            )

        settings = _settings()
        inputs = _resolve_inputs(db, settings)
        signature = inputs.signature()

        if (
            _CACHED_NETWORK is not None
            and _CACHED_SIGNATURE == signature
            and not force_rebuild
        ):
            return _CACHED_NETWORK

        if run_log is not None:
            run_log.info(
                "r5_build_start",
                "building r5py TransportNetwork",
                {
                    "osm_pbf": str(inputs.osm_pbf),
                    "feed_count": len(inputs.feeds),
                    "signature": signature,
                },
            )

        started = time.monotonic()
        bundle_dir = _stage_bundle(inputs, settings)
        try:
            import r5py  # local import — heavy, only needed for build/use
        except ImportError as exc:  # pragma: no cover - depends on container build
            raise R5NetworkError(
                "r5py is not installed in this image; rebuild apps/api with the "
                "updated requirements.txt (includes r5py and an OpenJDK)."
            ) from exc

        gtfs_files = sorted(str(p) for p in bundle_dir.glob("*.zip"))
        try:
            network = r5py.TransportNetwork(
                osm_pbf=str(bundle_dir / inputs.osm_pbf.name),
                gtfs=gtfs_files,
            )
        except Exception as exc:  # noqa: BLE001
            if run_log is not None:
                run_log.error(
                    "r5_build_failed",
                    f"{type(exc).__name__}: {exc}",
                )
            raise R5NetworkError(f"r5py.TransportNetwork failed: {exc}") from exc

        _CACHED_NETWORK = network
        _CACHED_SIGNATURE = signature
        _CACHED_BUILT_AT = datetime.utcnow()
        _write_manifest(settings, inputs, signature, _CACHED_BUILT_AT)
        if run_log is not None:
            run_log.info(
                "r5_build_done",
                "TransportNetwork ready",
                {
                    "signature": signature,
                    "duration_s": round(time.monotonic() - started, 2),
                    "feed_count": len(inputs.feeds),
                },
            )
        return network


def _write_manifest(
    settings: Settings,
    inputs: BundleInputs,
    signature: str,
    built_at: datetime,
) -> None:
    payload = {
        "signature": signature,
        "built_at": built_at.isoformat(),
        "osm_pbf": str(inputs.osm_pbf),
        "feeds": [
            {
                "feed_import_id": str(f.feed_import_id),
                "agency_feed_name": f.agency_feed_name,
                "storage_uri": str(f.storage_uri),
                "checksum": f.checksum,
            }
            for f in inputs.feeds
        ],
    }
    try:
        _manifest_path(settings).write_text(json.dumps(payload, indent=2))
    except OSError:
        logger.exception("failed to write r5 manifest")


def build_network_job(
    *,
    job_id: uuid.UUID,
    run_log: RunLogger | None = None,
    force_rebuild: bool = False,
) -> dict[str, Any]:
    """Job runner entry point: build the network using a fresh session."""
    session = SessionLocal()
    try:
        try:
            network = get_network(
                db=session,
                force_rebuild=force_rebuild,
                run_log=run_log,
            )
        except R5NetworkError as exc:
            return {
                "status": "failed",
                "error": str(exc),
                "signature": _CACHED_SIGNATURE,
            }
        status = network_status(session)
        return {
            "status": "succeeded",
            "signature": status.signature,
            "built_at": status.last_built_at,
            "feed_count": status.feed_count,
            "available": status.available and network is not None,
        }
    finally:
        session.close()
