"""Minimal GTFS ingestion for the Transit PoC.

Loads a static GTFS ZIP into the per-feed tables. Suitable for a Milestone 1
PoC: synchronous, single-file, and tolerant of optional GTFS files. For
production, swap to chunked pandas / COPY / async workers.
"""

from __future__ import annotations

import csv
import hashlib
import io
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime, time
from pathlib import Path
from time import sleep

import httpx
from geoalchemy2.elements import WKTElement
from shapely.geometry import LineString, Point, Polygon
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import models
from app.services.geo import shape_bbox_polygon
from app.services.ingest_source_audit import run_ingest_and_source_audits


def _commit_ingest_phase(db: Session, *, feed_import: models.FeedImport | None = None) -> None:
    """Persist flushed work and optionally refresh ORM state after ``expire_on_commit``."""
    db.commit()
    if feed_import is not None:
        db.refresh(feed_import)


def _norm_agency_name_match(name: str) -> str:
    """Case- and whitespace-insensitive comparison for agency / operator names."""

    return " ".join(name.split()).casefold()


def sync_agencies_from_gtfs(
    db: Session,
    feed_import: models.FeedImport,
    zf: zipfile.ZipFile,
) -> dict | None:
    rows = _read_csv(zf, "agency.txt")
    if not rows:
        return None

    feed_id = feed_import.feed_id
    catalog_entries = list(db.scalars(select(models.Agency)).all())
    created = 0
    updated = 0
    agencies: list[dict[str, str | None]] = []

    for r in rows:
        raw_name = (r.get("agency_name") or "").strip()
        if not raw_name:
            continue
        name = raw_name[:400] if len(raw_name) > 400 else raw_name
        norm = _norm_agency_name_match(name)
        gtfs_agency_id = (r.get("agency_id") or "").strip() or None
        gtfs_meta = {"agency_id": gtfs_agency_id, "agency_name": name}

        matched = None
        if gtfs_agency_id is not None:
            matched = next(
                (
                    e
                    for e in catalog_entries
                    if e.feed_id == feed_id and e.gtfs_agency_id == gtfs_agency_id
                ),
                None,
            )
        if matched is None:
            matched = next(
                (e for e in catalog_entries if _norm_agency_name_match(e.name) == norm),
                None,
            )
        if matched is not None:
            meta = dict(matched.metadata_json or {})
            meta["gtfs_agency"] = gtfs_meta
            meta["feed_import_id"] = str(feed_import.id)
            matched.metadata_json = meta
            matched.gtfs_agency_id = gtfs_agency_id
            if matched.feed_id is None:
                matched.feed_id = feed_id
            updated += 1
            agencies.append(
                {"name": name, "agency_id": gtfs_agency_id, "action": "updated"}
            )
        else:
            entry = models.Agency(
                name=name,
                data_source="gtfs",
                feed_id=feed_id,
                gtfs_agency_id=gtfs_agency_id,
                metadata_json={
                    "gtfs_agency": gtfs_meta,
                    "feed_import_id": str(feed_import.id),
                },
            )
            db.add(entry)
            db.flush()
            catalog_entries.append(entry)
            created += 1
            agencies.append(
                {"name": name, "agency_id": gtfs_agency_id, "action": "created"}
            )

    if not agencies:
        return None

    return {
        "action": "catalog_sync",
        "feed_id": str(feed_id),
        "created": created,
        "updated": updated,
        "agencies": agencies,
    }


@dataclass
class IngestStats:
    routes: int = 0
    stops: int = 0
    trips: int = 0
    stop_times: int = 0
    shapes: int = 0
    calendar: int = 0
    calendar_dates: int = 0


def _gtfs_txt_is_empty(content: bytes) -> bool:
    """True when a GTFS ``*.txt`` table has no data rows (blank or header-only)."""
    if not content.strip():
        return True
    text = content.decode("utf-8-sig")
    if not text.strip():
        return True
    rows = list(csv.reader(io.StringIO(text)))
    non_empty_rows = [row for row in rows if any(cell.strip() for cell in row)]
    if len(non_empty_rows) <= 1:
        return True
    return False


def strip_empty_gtfs_txt_files(raw: bytes) -> tuple[bytes, list[str]]:
    """Drop blank or header-only ``*.txt`` members so r5 and other loaders do not fail."""
    removed: list[str] = []
    with zipfile.ZipFile(io.BytesIO(raw)) as src:
        out_buf = io.BytesIO()
        with zipfile.ZipFile(out_buf, mode="w", compression=zipfile.ZIP_DEFLATED) as dst:
            for info in src.infolist():
                data = src.read(info.filename)
                if info.filename.lower().endswith(".txt") and _gtfs_txt_is_empty(data):
                    removed.append(info.filename)
                    continue
                dst.writestr(info, data)
    if not removed:
        return raw, removed
    return out_buf.getvalue(), removed


def _open_zip(source: str | Path, data_dir: Path) -> tuple[zipfile.ZipFile, bytes, str]:
    """Return an opened GTFS zip plus its raw bytes and on-disk storage path."""
    source_str = str(source)
    if source_str.startswith(("http://", "https://")):
        with httpx.Client(timeout=120, follow_redirects=True) as client:
            resp = client.get(source_str)
            resp.raise_for_status()
            raw = resp.content
            ct = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
    else:
        raw = Path(source_str).read_bytes()
        ct = ""

    if len(raw) < 4 or not raw.startswith(b"PK"):
        preview = raw[:240].decode("utf-8", errors="replace").replace("\n", " ").strip()
        if source_str.startswith(("http://", "https://")):
            raise ValueError(
                "Downloaded response is not a GTFS ZIP (valid zips start with bytes PK). "
                "Many registry URLs (e.g. agency homepages or /gtfs hubs) return HTML instead "
                "of the archive. Upload the .zip file via multipart, or paste a direct HTTPS "
                "link to the .zip file. "
                f"content-type={ct or 'unknown'}; preview={preview[:160]!r}"
            )
        raise ValueError(
            "File is not a ZIP archive (missing PK header). "
            "Choose a file ending in .zip or a path to a valid GTFS archive."
        )

    raw, _ = strip_empty_gtfs_txt_files(raw)

    checksum = hashlib.sha256(raw).hexdigest()
    data_dir.mkdir(parents=True, exist_ok=True)
    storage_path = data_dir / f"{checksum}.gtfs.zip"
    if not storage_path.exists():
        storage_path.write_bytes(raw)

    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise ValueError(
            f"Bytes looked like a zip but could not be opened as ZIP: {source_str!r}. "
            "Try re-downloading the GTFS archive or upload the file directly."
        ) from exc

    return zf, raw, str(storage_path)


def _read_csv(zf: zipfile.ZipFile, name: str) -> list[dict[str, str]]:
    if name not in zf.namelist():
        return []
    with zf.open(name) as fh:
        text_stream = io.TextIOWrapper(fh, encoding="utf-8-sig", newline="")
        return list(csv.DictReader(text_stream))


def _parse_time(value: str | None) -> tuple[time | None, int | None]:
    """GTFS allows hours >= 24; return both a clamped time and absolute seconds."""
    if not value:
        return None, None
    parts = value.split(":")
    if len(parts) != 3:
        return None, None
    h, m, s = (int(p) for p in parts)
    seconds = h * 3600 + m * 60 + s
    clamped = time(h % 24, m, s)
    return clamped, seconds


def _parse_date(value: str | None):
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y%m%d").date()
    except ValueError:
        return None


def _ingest_feed_info(feed_import: models.FeedImport, zf: zipfile.ZipFile) -> dict | None:
    rows = _read_csv(zf, "feed_info.txt")
    if not rows:
        return None
    row = rows[0]
    start_raw = (row.get("feed_start_date") or "").strip() or None
    end_raw = (row.get("feed_end_date") or "").strip() or None
    feed_import.feed_start_date = _parse_date(start_raw)
    feed_import.feed_end_date = _parse_date(end_raw)
    feed_info = {
        "feed_publisher_name": (row.get("feed_publisher_name") or "").strip() or None,
        "feed_publisher_url": (row.get("feed_publisher_url") or "").strip() or None,
        "feed_lang": (row.get("feed_lang") or "").strip() or None,
        "feed_version": (row.get("feed_version") or "").strip() or None,
        "feed_start_date": start_raw,
        "feed_end_date": end_raw,
    }
    meta = dict(feed_import.metadata_json or {})
    meta["feed_info"] = feed_info
    feed_import.metadata_json = meta
    return feed_info


def _to_int(value: str | None) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _to_float(value: str | None) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _to_bool(value: str | None) -> bool:
    return value == "1"


def _count_agency_feed(db: Session, model: type, feed_id: uuid.UUID) -> int:
    return int(
        db.scalar(select(func.count()).select_from(model).where(model.feed_id == feed_id))
        or 0
    )


def _count_feed_import(
    db: Session, model: type, feed_id: uuid.UUID, feed_import_id: uuid.UUID
) -> int:
    return int(
        db.scalar(
            select(func.count())
            .select_from(model)
            .where(
                model.feed_id == feed_id,
                model.feed_import_id == feed_import_id,
            )
        )
        or 0
    )


def _feed_bbox_polygon(
    db: Session,
    feed_id: uuid.UUID,
    *,
    feed_import_id: uuid.UUID,
) -> Polygon | None:
    rows = db.execute(
        text(
            """
            SELECT ST_X(s.geom) AS lon, ST_Y(s.geom) AS lat FROM stops s
            WHERE s.feed_id = CAST(:fid AS uuid)
              AND s.feed_import_id = CAST(:iid AS uuid)
              AND s.geom IS NOT NULL
            UNION ALL
            SELECT ST_X(ST_StartPoint(sh.geom)), ST_Y(ST_StartPoint(sh.geom)) FROM shapes sh
            WHERE sh.feed_id = CAST(:fid AS uuid)
              AND sh.feed_import_id = CAST(:iid AS uuid)
              AND sh.geom IS NOT NULL
            UNION ALL
            SELECT ST_X(ST_EndPoint(sh.geom)), ST_Y(ST_EndPoint(sh.geom)) FROM shapes sh
            WHERE sh.feed_id = CAST(:fid AS uuid)
              AND sh.feed_import_id = CAST(:iid AS uuid)
              AND sh.geom IS NOT NULL
            """
        ),
        {"fid": feed_id, "iid": feed_import_id},
    ).all()
    if not rows:
        return None
    points: list[Point] = []
    for row in rows:
        lon, lat = row[0], row[1]
        if lon is None or lat is None:
            continue
        points.append(Point(float(lon), float(lat)))
    return shape_bbox_polygon(points)


def refresh_feed_import_bbox(db: Session, feed_import: models.FeedImport) -> None:
    """Recompute ``feed_import.bbox`` from stops/shapes for this import snapshot."""
    poly = _feed_bbox_polygon(db, feed_import.feed_id, feed_import_id=feed_import.id)
    if poly is not None:
        feed_import.bbox = WKTElement(poly.wkt, srid=4326)
    else:
        feed_import.bbox = None


def ingest_feed(
    db: Session,
    *,
    feed_import: models.FeedImport,
    source_uri: str,
    data_dir: Path,
) -> IngestStats:
    """Download (or read), parse, and load a GTFS zip for the given import row.

    On success this function **always** ends with ``db.commit()`` so the caller should not assume a
    single enclosing transaction. When ``GTFS_INGEST_CHUNKED_TRANSACTIONS`` is true (default),
    additional commits happen between phases to shorten lock / WAL windows.
    """
    settings = get_settings()
    chunked = settings.gtfs_ingest_chunked_transactions
    commit_st_batches = (
        settings.gtfs_ingest_commit_every_stop_time_batches if chunked else 0
    )

    import_id = feed_import.id
    zf, raw, storage_path = _open_zip(source_uri, data_dir)
    feed_import.storage_uri = storage_path
    feed_import.checksum = hashlib.sha256(raw).hexdigest()
    feed_import.status = "ingesting"
    db.flush()
    if chunked:
        _commit_ingest_phase(db, feed_import=feed_import)

    _ingest_feed_info(feed_import, zf)
    db.flush()

    gtfs_catalog_sync = sync_agencies_from_gtfs(db, feed_import, zf)
    feed_id = feed_import.feed_id

    purge_gtfs_for_feed_import(db, feed_id=feed_id, feed_import_id=import_id)

    db.execute(
        delete(models.AgencyGeoSnapshot).where(
            models.AgencyGeoSnapshot.feed_import_id == import_id
        )
    )

    stats = IngestStats()

    stats.routes = _ingest_routes(db, zf, feed_id, import_id)
    stats.stops, stop_points = _ingest_stops(db, zf, feed_id, import_id)
    stats.trips = _ingest_trips(db, zf, feed_id, import_id)
    if chunked:
        _commit_ingest_phase(db, feed_import=feed_import)
        feed_id = feed_import.feed_id

    stats.stop_times = _ingest_stop_times(
        db,
        zf,
        feed_id,
        import_id,
        batch_size=settings.gtfs_ingest_stop_times_batch_size,
        batch_pause_seconds=settings.gtfs_ingest_batch_pause_seconds,
        chunked=chunked,
        commit_every_n_batches=commit_st_batches,
        feed_import=feed_import,
    )
    stats.shapes, shape_points = _ingest_shapes(db, zf, feed_id, import_id)
    stats.calendar = _ingest_calendar(db, zf, feed_id, import_id)
    stats.calendar_dates = _ingest_calendar_dates(db, zf, feed_id, import_id)
    if chunked:
        _commit_ingest_phase(db, feed_import=feed_import)
        feed_id = feed_import.feed_id

    routes_before_trim = stats.routes
    shapes_before_trim = stats.shapes

    # Full GTFS geometry preserved on ingest; state filtering happens at query time.
    bbox_points = stop_points + shape_points
    bbox_geom = shape_bbox_polygon(bbox_points)
    if bbox_geom is not None:
        feed_import.bbox = WKTElement(bbox_geom.wkt, srid=4326)

    if chunked:
        _commit_ingest_phase(db, feed_import=feed_import)
        feed_id = feed_import.feed_id

    audit_log_path = run_ingest_and_source_audits(
        settings,
        feed_import_id=import_id,
        feed_id=feed_id,
        zf=zf,
        bbox_geom=bbox_geom,
    )
    if chunked:
        _commit_ingest_phase(db, feed_import=feed_import)

    ingest_warnings: list[str] = []
    if routes_before_trim > 0 and shapes_before_trim == 0:
        ingest_warnings.append(
            "shapes.txt contained no linework (or points per shape); the dashboard draws routes from "
            "PostGIS shapes, so stops may appear while route lines do not."
        )

    meta: dict = {
        "files": sorted(zf.namelist()),
        "stats": stats.__dict__,
        "ingest_audit_log": str(audit_log_path),
    }
    if gtfs_catalog_sync:
        meta["gtfs_catalog_sync"] = gtfs_catalog_sync
    if ingest_warnings:
        meta["ingest_warnings"] = ingest_warnings
    feed_import.metadata_json = meta
    feed_import.status = "succeeded"
    feed_import.imported_at = datetime.utcnow()
    _commit_ingest_phase(db, feed_import=feed_import)

    return stats


def purge_gtfs_for_feed_import(
    db: Session,
    *,
    feed_id: uuid.UUID,
    feed_import_id: uuid.UUID,
) -> None:
    """Remove GTFS rows tied to a single import snapshot (reload / delete-import).

    Safe to call before re-ingesting the same ``feed_import`` row.
    """
    params = {"fid": feed_id, "iid": feed_import_id}
    db.execute(
        text(
            """
            DELETE FROM stop_times
            WHERE feed_id = CAST(:fid AS uuid)
              AND feed_import_id = CAST(:iid AS uuid)
            """
        ),
        params,
    )
    db.execute(
        text(
            """
            DELETE FROM trips
            WHERE feed_id = CAST(:fid AS uuid)
              AND feed_import_id = CAST(:iid AS uuid)
            """
        ),
        params,
    )
    db.execute(
        text(
            """
            DELETE FROM shapes
            WHERE feed_id = CAST(:fid AS uuid)
              AND feed_import_id = CAST(:iid AS uuid)
            """
        ),
        params,
    )
    db.execute(
        text(
            """
            DELETE FROM routes
            WHERE feed_id = CAST(:fid AS uuid)
              AND feed_import_id = CAST(:iid AS uuid)
            """
        ),
        params,
    )
    db.execute(
        text(
            """
            DELETE FROM stops
            WHERE feed_id = CAST(:fid AS uuid)
              AND feed_import_id = CAST(:iid AS uuid)
            """
        ),
        params,
    )
    db.execute(
        text(
            """
            DELETE FROM calendar
            WHERE feed_id = CAST(:fid AS uuid)
              AND feed_import_id = CAST(:iid AS uuid)
            """
        ),
        params,
    )
    db.execute(
        text(
            """
            DELETE FROM calendar_dates
            WHERE feed_id = CAST(:fid AS uuid)
              AND feed_import_id = CAST(:iid AS uuid)
            """
        ),
        params,
    )
    db.flush()


def _build_agency_lookup(
    db: Session, feed_id: uuid.UUID
) -> tuple[dict[str, uuid.UUID], uuid.UUID | None]:
    rows = db.execute(
        select(models.Agency.id, models.Agency.gtfs_agency_id).where(
            models.Agency.feed_id == feed_id
        )
    ).all()
    lookup: dict[str, uuid.UUID] = {}
    for agency_pk, gtfs_agency_id in rows:
        if gtfs_agency_id:
            lookup[gtfs_agency_id] = agency_pk
    single_fallback = rows[0][0] if len(rows) == 1 else None
    return lookup, single_fallback


def _ingest_routes(db: Session, zf: zipfile.ZipFile, feed_id: uuid.UUID, import_id: uuid.UUID) -> int:
    rows = _read_csv(zf, "routes.txt")
    if not rows:
        return 0
    agency_lookup, single_fallback = _build_agency_lookup(db, feed_id)
    payload = []
    for r in rows:
        gtfs_agency_str = (r.get("agency_id") or "").strip() or None
        agency_pk = agency_lookup.get(gtfs_agency_str) if gtfs_agency_str else None
        if agency_pk is None:
            agency_pk = single_fallback
        payload.append(
            {
                "pk": uuid.uuid4(),
                "feed_id": feed_id,
                "feed_import_id": import_id,
                "route_id": r["route_id"],
                "agency_id": agency_pk,
                "short_name": r.get("route_short_name") or None,
                "long_name": r.get("route_long_name") or None,
                "route_type": _to_int(r.get("route_type")),
                "description": r.get("route_desc") or None,
                "color": r.get("route_color") or None,
                "text_color": r.get("route_text_color") or None,
            }
        )
    db.bulk_insert_mappings(models.Route, payload)
    return len(payload)


def _ingest_stops(
    db: Session, zf: zipfile.ZipFile, feed_id: uuid.UUID, import_id: uuid.UUID
) -> tuple[int, list[Point]]:
    rows = _read_csv(zf, "stops.txt")
    if not rows:
        return 0, []
    payload = []
    points: list[Point] = []
    for r in rows:
        lat, lon = _to_float(r.get("stop_lat")), _to_float(r.get("stop_lon"))
        geom_value = None
        if lat is not None and lon is not None:
            point = Point(lon, lat)
            geom_value = WKTElement(point.wkt, srid=4326)
            points.append(point)
        payload.append(
            {
                "pk": uuid.uuid4(),
                "feed_id": feed_id,
                "feed_import_id": import_id,
                "stop_id": r["stop_id"],
                "stop_code": r.get("stop_code") or None,
                "name": r.get("stop_name") or None,
                "description": r.get("stop_desc") or None,
                "geom": geom_value,
                "zone_id": r.get("zone_id") or None,
                "parent_station": r.get("parent_station") or None,
                "location_type": _to_int(r.get("location_type")),
                "wheelchair_boarding": _to_int(r.get("wheelchair_boarding")),
            }
        )
    if payload:
        db.bulk_insert_mappings(models.Stop, payload)
    return len(payload), points


def _ingest_trips(db: Session, zf: zipfile.ZipFile, feed_id: uuid.UUID, import_id: uuid.UUID) -> int:
    rows = _read_csv(zf, "trips.txt")
    if not rows:
        return 0
    payload = [
        {
            "pk": uuid.uuid4(),
            "feed_id": feed_id,
            "feed_import_id": import_id,
            "trip_id": r["trip_id"],
            "route_id": r["route_id"],
            "service_id": r.get("service_id") or None,
            "shape_id": r.get("shape_id") or None,
            "headsign": r.get("trip_headsign") or None,
            "direction_id": _to_int(r.get("direction_id")),
            "block_id": r.get("block_id") or None,
        }
        for r in rows
    ]
    db.bulk_insert_mappings(models.Trip, payload)
    return len(payload)


def _ingest_stop_times(
    db: Session,
    zf: zipfile.ZipFile,
    feed_id: uuid.UUID,
    import_id: uuid.UUID,
    *,
    batch_size: int = 5000,
    batch_pause_seconds: float = 0.0,
    chunked: bool = False,
    commit_every_n_batches: int = 0,
    feed_import: models.FeedImport | None = None,
) -> int:
    rows = _read_csv(zf, "stop_times.txt")
    if not rows:
        return 0
    batch: list[dict] = []
    total = 0
    batches_since_commit = 0
    for r in rows:
        arr_t, arr_s = _parse_time(r.get("arrival_time"))
        dep_t, dep_s = _parse_time(r.get("departure_time"))
        batch.append(
            {
                "pk": uuid.uuid4(),
                "feed_id": feed_id,
                "feed_import_id": import_id,
                "trip_id": r["trip_id"],
                "stop_id": r["stop_id"],
                "stop_sequence": int(r["stop_sequence"]),
                "arrival_time": arr_t,
                "departure_time": dep_t,
                "arrival_seconds": arr_s,
                "departure_seconds": dep_s,
                "pickup_type": _to_int(r.get("pickup_type")),
                "drop_off_type": _to_int(r.get("drop_off_type")),
                "shape_dist_traveled": _to_float(r.get("shape_dist_traveled")),
            }
        )
        if len(batch) >= batch_size:
            db.bulk_insert_mappings(models.StopTime, batch)
            db.flush()
            total += len(batch)
            batch = []
            if batch_pause_seconds > 0:
                sleep(batch_pause_seconds)
            if chunked and commit_every_n_batches > 0:
                batches_since_commit += 1
                if batches_since_commit >= commit_every_n_batches:
                    _commit_ingest_phase(db, feed_import=feed_import)
                    batches_since_commit = 0
    if batch:
        db.bulk_insert_mappings(models.StopTime, batch)
        db.flush()
        total += len(batch)
        if batch_pause_seconds > 0:
            sleep(batch_pause_seconds)
        if chunked and commit_every_n_batches > 0:
            _commit_ingest_phase(db, feed_import=feed_import)
    return total


def _ingest_shapes(
    db: Session, zf: zipfile.ZipFile, feed_id: uuid.UUID, import_id: uuid.UUID
) -> tuple[int, list[Point]]:
    rows = _read_csv(zf, "shapes.txt")
    if not rows:
        return 0, []

    grouped: dict[str, list[tuple[int, float, float]]] = {}
    for r in rows:
        lat, lon = _to_float(r.get("shape_pt_lat")), _to_float(r.get("shape_pt_lon"))
        seq = _to_int(r.get("shape_pt_sequence"))
        if lat is None or lon is None or seq is None:
            continue
        grouped.setdefault(r["shape_id"], []).append((seq, lon, lat))

    payload = []
    sample_points: list[Point] = []
    for shape_id, pts in grouped.items():
        pts.sort(key=lambda x: x[0])
        coords = [(lon, lat) for _, lon, lat in pts]
        if len(coords) < 2:
            continue
        line = LineString(coords)
        sample_points.append(Point(coords[0]))
        sample_points.append(Point(coords[-1]))
        payload.append(
            {
                "pk": uuid.uuid4(),
                "feed_id": feed_id,
                "feed_import_id": import_id,
                "shape_id": shape_id,
                "geom": WKTElement(line.wkt, srid=4326),
                "length_m": None,
            }
        )
    if payload:
        db.bulk_insert_mappings(models.Shape, payload)
    return len(payload), sample_points


def _ingest_calendar(db: Session, zf: zipfile.ZipFile, feed_id: uuid.UUID, import_id: uuid.UUID) -> int:
    rows = _read_csv(zf, "calendar.txt")
    if not rows:
        return 0
    payload = [
        {
            "pk": uuid.uuid4(),
            "feed_id": feed_id,
            "feed_import_id": import_id,
            "service_id": r["service_id"],
            "monday": _to_bool(r.get("monday")),
            "tuesday": _to_bool(r.get("tuesday")),
            "wednesday": _to_bool(r.get("wednesday")),
            "thursday": _to_bool(r.get("thursday")),
            "friday": _to_bool(r.get("friday")),
            "saturday": _to_bool(r.get("saturday")),
            "sunday": _to_bool(r.get("sunday")),
            "start_date": _parse_date(r.get("start_date")),
            "end_date": _parse_date(r.get("end_date")),
        }
        for r in rows
    ]
    db.bulk_insert_mappings(models.Calendar, payload)
    return len(payload)


def _ingest_calendar_dates(
    db: Session, zf: zipfile.ZipFile, feed_id: uuid.UUID, import_id: uuid.UUID
) -> int:
    rows = _read_csv(zf, "calendar_dates.txt")
    if not rows:
        return 0
    payload = [
        {
            "pk": uuid.uuid4(),
            "feed_id": feed_id,
            "feed_import_id": import_id,
            "service_id": r["service_id"],
            "date": _parse_date(r["date"]),
            "exception_type": int(r["exception_type"]),
        }
        for r in rows
        if _parse_date(r.get("date")) is not None
    ]
    if payload:
        db.bulk_insert_mappings(models.CalendarDate, payload)
    return len(payload)
