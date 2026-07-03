from __future__ import annotations

import csv
import io
import uuid

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import get_session, models
from app.services.agency_geo_cache import get_or_build_agency_geo
from app.services.import_agencies import agencies_for_import, agencies_to_read
from app.services.state_scope import (
    nullable_column_state_filter,
    resolve_state_fips,
)
from app.schemas.catalog import (
    AgencyRead,
    AgencyGeoCard,
    AgencyCatalogImportReport,
    AgencyCatalogLinkBody,
)

router = APIRouter(prefix="/agencies", tags=["agencies"])


def _decode_uploaded_csv(raw: bytes) -> str:
    """Decode CSV bytes from common sources (Excel export, macOS Numbers, UTF-16, legacy ANSI)."""
    if not raw:
        return ""

    if raw.startswith(b"\xff\xfe"):
        return raw.decode("utf-16-le")
    if raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16-be")

    for encoding in ("utf-8-sig", "utf-8", "cp1252", "mac_roman"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue

    return raw.decode("latin-1")


def _norm_header(h: str | None) -> str:
    """Normalize CSV header keys so Excel / BOM / hyphenated exports still match."""
    if not h:
        return ""
    return (
        str(h)
        .replace("\ufeff", "")
        .replace("\u200b", "")
        .strip()
        .lower()
        .replace(" ", "_")
        .replace("-", "_")
    )


def _cell(row_norm: dict[str, str], *keys: str) -> str | None:
    for k in keys:
        v = row_norm.get(k)
        if v:
            return v
    return None


@router.get("", response_model=list[AgencyRead])
def list_catalog_entries(
    db: Session = Depends(get_session),
    state_fips: str | None = Query(
        default=None,
        description="Filter by state FIPS (e.g. '20') or USPS code ('KS').",
    ),
    feed_id: uuid.UUID | None = Query(
        default=None, description="Filter to operators linked to a single GTFS feed."
    ),
    feed_import_id: uuid.UUID | None = Query(
        default=None,
        description="Count routes from this import snapshot instead of across all of the feed's succeeded imports.",
    ),
    limit: int = 500,
    offset: int = 0,
) -> list[AgencyRead]:
    stmt = select(models.Agency).order_by(models.Agency.name)
    if feed_id is not None:
        stmt = stmt.where(models.Agency.feed_id == feed_id)
    if state_fips:
        try:
            resolved = resolve_state_fips(db, state_fips)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if resolved is not None:
            stmt = stmt.where(
                nullable_column_state_filter(
                    models.Agency.state_fips,
                    resolved,
                )
            )
    agencies = list(
        db.scalars(
            stmt.offset(max(offset, 0)).limit(min(max(limit, 1), 2000))
        ).all()
    )
    return agencies_to_read(db, agencies, feed_import_id=feed_import_id)


@router.get("/geo", response_model=list[AgencyGeoCard])
def list_agencies_geo(
    feed_import_id: uuid.UUID = Query(
        ..., description="GTFS import snapshot to map operators against."
    ),
    census_year: int = Query(
        ...,
        ge=2010,
        le=2030,
        description="ACS / census vintage used to select tract geometry.",
    ),
    state_fips: str | None = Query(
        default=None,
        description="Override the feed's state for census selection (FIPS or USPS).",
    ),
    county_fips: str | None = Query(
        default=None, description="Filter to operators serving this county FIPS."
    ),
    tract_geoid: str | None = Query(
        default=None, description="Filter to operators serving this tract GEOID."
    ),
    db: Session = Depends(get_session),
) -> list[AgencyGeoCard]:
    feed_import = db.get(models.FeedImport, feed_import_id)
    if feed_import is None:
        raise HTTPException(status_code=404, detail="feed import not found")

    resolved_state: str | None = None
    if state_fips:
        try:
            resolved_state = resolve_state_fips(db, state_fips)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if resolved_state is None:
        feed = db.get(models.Feed, feed_import.feed_id)
        resolved_state = feed.state_fips if feed is not None else None
    if resolved_state is None:
        raise HTTPException(
            status_code=400, detail="could not resolve a state for this feed import"
        )

    return get_or_build_agency_geo(
        db,
        feed_import_id=feed_import_id,
        census_year=census_year,
        state_fips=resolved_state,
        county_fips=county_fips,
        tract_geoid=tract_geoid,
    )


@router.patch("/{entry_id}", response_model=AgencyRead)
def link_catalog_entry(
    entry_id: uuid.UUID,
    body: AgencyCatalogLinkBody,
    db: Session = Depends(get_session),
) -> models.Agency:
    row = db.get(models.Agency, entry_id)
    if row is None:
        raise HTTPException(status_code=404, detail="catalog entry not found")
    if body.feed_id is not None:
        feed = db.get(models.Feed, body.feed_id)
        if feed is None:
            raise HTTPException(status_code=404, detail="agency feed not found")
    if body.name is not None:
        row.name = body.name.strip()
    row.feed_id = body.feed_id
    db.commit()
    db.refresh(row)
    return row


@router.delete("/{entry_id}")
def delete_catalog_entry(
    entry_id: uuid.UUID,
    db: Session = Depends(get_session),
) -> Response:
    row = db.get(models.Agency, entry_id)
    if row is None:
        raise HTTPException(status_code=404, detail="catalog entry not found")
    route_count = db.scalar(
        select(func.count()).select_from(models.Route).where(
            models.Route.agency_id == entry_id
        )
    ) or 0
    if route_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot delete agency with {route_count} route(s). Remove the linked GTFS feed first.",
        )
    db.delete(row)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/import", response_model=AgencyCatalogImportReport)
async def import_catalog_csv(
    db: Session = Depends(get_session),
    file: UploadFile = File(..., description="CSV with operator/agency rows"),
) -> AgencyCatalogImportReport:
    raw = await file.read()
    if not raw.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="CSV file is empty",
        )

    text = _decode_uploaded_csv(raw).lstrip("\ufeff")

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise HTTPException(status_code=400, detail="CSV has no header row")

    errors: list[str] = []
    rows_read = 0
    created = 0
    updated = 0

    for i, raw_row in enumerate(reader, start=2):
        rows_read += 1
        row_norm: dict[str, str] = {}
        for k, v in raw_row.items():
            key = _norm_header(k)
            if not key:
                continue
            row_norm[key] = str(v).strip() if v is not None else ""

        name = _cell(row_norm, "agency_name", "name", "operator")
        if not name:
            errors.append(f"line {i}: missing agency name")
            continue

        data_source = _cell(row_norm, "data_source", "source")
        source_date = _cell(row_norm, "source_date", "source_record_date")
        download_date = _cell(row_norm, "download_date", "download_recorded_at")
        url = _cell(row_norm, "url", "catalog_url", "gtfs_url")

        meta_extra = {k: v for k, v in row_norm.items() if v}

        existing = db.scalars(
            select(models.Agency).where(models.Agency.name == name).limit(1)
        ).first()

        if existing:
            existing.data_source = data_source or existing.data_source
            existing.source_date_note = source_date or existing.source_date_note
            existing.download_date_note = download_date or existing.download_date_note
            existing.catalog_url = url or existing.catalog_url
            m = dict(existing.metadata_json or {})
            m["csv_row"] = meta_extra
            existing.metadata_json = m
            updated += 1
        else:
            db.add(
                models.Agency(
                    name=name,
                    data_source=data_source,
                    source_date_note=source_date,
                    download_date_note=download_date,
                    catalog_url=url,
                    metadata_json={"csv_row": meta_extra},
                )
            )
            created += 1

    db.commit()
    return AgencyCatalogImportReport(
        rows_read=rows_read,
        rows_created=created,
        rows_updated=updated,
        errors=errors[:50],
    )
