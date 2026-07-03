"""LEHD Workplace Area Characteristics (WAC) ingest.

The Census Bureau publishes LEHD WAC data as gzipped CSVs at
``https://lehd.ces.census.gov/data/lodes/LODES8/<state>/wac/``. Each row keys on
a 15-digit Census block GEOID and includes the total jobs count (``C000``) and
several sector breakdowns (``CNS01``..``CNS20``).

This ingest aggregates block-level rows up to **block group** (12-digit GEOID)
because Kansas Census coverage stops at the block-group level here (see
``census_geographies``). We attach the block-group centroid from existing
``census_geographies`` rows so the accessibility engine can use them directly
as r5py origins/destinations.

For PoC use the caller can either:

* Point at a public LODES WAC URL (e.g.
  ``https://lehd.ces.census.gov/data/lodes/LODES8/ks/wac/ks_wac_S000_JT00_2022.csv.gz``)
* Or upload a CSV locally and pass a ``file://`` URI.
"""

from __future__ import annotations

import csv
import gzip
import io
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any, Iterable

import httpx
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.constants.us_states import find_state_by_fips

logger = logging.getLogger(__name__)


LODES_BASE_URL = "https://lehd.ces.census.gov/data/lodes/LODES8"
DEFAULT_SEGMENT = "S000"  # total jobs across all worker types
DEFAULT_JOB_TYPE = "JT00"  # all jobs


# Subset of WAC columns we persist as a sector summary alongside the total.
SECTOR_COLUMNS: dict[str, str] = {
    "CNS01": "agriculture_mining",
    "CNS04": "construction",
    "CNS05": "manufacturing",
    "CNS07": "retail",
    "CNS09": "information",
    "CNS10": "finance_insurance",
    "CNS12": "professional",
    "CNS15": "education",
    "CNS16": "health_care",
    "CNS17": "arts_entertainment",
    "CNS18": "accommodation_food",
    "CNS20": "public_administration",
}


@dataclass
class EmploymentIngestStats:
    state_fips: str
    vintage: int
    rows_fetched: int = 0
    block_groups_written: int = 0
    blocks_skipped: int = 0
    centroids_attached: int = 0
    source_url: str | None = None
    error: str | None = None
    sector_totals: dict[str, int] = field(default_factory=dict)
    total_jobs: int = 0


def _resolve_state_code(state_fips: str) -> str:
    ref = find_state_by_fips(state_fips)
    if ref is None:
        raise ValueError(f"unknown state_fips: {state_fips!r}")
    return ref.code.lower()


def _default_lodes_url(state_fips: str, vintage: int) -> str:
    state_code = _resolve_state_code(state_fips)
    return (
        f"{LODES_BASE_URL}/{state_code}/wac/"
        f"{state_code}_wac_{DEFAULT_SEGMENT}_{DEFAULT_JOB_TYPE}_{vintage}.csv.gz"
    )


def _open_lodes_stream(url: str, timeout_s: float = 120.0) -> io.TextIOBase:
    if url.startswith("file://"):
        path = url[len("file://") :]
        raw = open(path, "rb").read()
    else:
        with httpx.Client(follow_redirects=True, timeout=timeout_s) as client:
            resp = client.get(url)
            resp.raise_for_status()
            raw = resp.content
    if url.endswith(".gz"):
        return io.TextIOWrapper(io.BytesIO(gzip.decompress(raw)), encoding="utf-8")
    return io.StringIO(raw.decode("utf-8"))


def _iter_block_rows(stream: io.TextIOBase) -> Iterable[dict[str, str]]:
    reader = csv.DictReader(stream)
    for row in reader:
        yield row


def _safe_int(value: Any) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def run_employment_ingest(
    db: Session,
    *,
    state_fips: str,
    vintage: int,
    source_url: str | None = None,
    geo_type: str = "block group",
) -> EmploymentIngestStats:
    """Fetch and persist LEHD WAC jobs counts for one state vintage."""

    if state_fips is None or len(state_fips) != 2:
        raise ValueError("state_fips must be a 2-digit FIPS code")
    if vintage < 2010 or vintage > 2030:
        raise ValueError("vintage must be between 2010 and 2030")
    if geo_type not in ("block group", "tract"):
        raise ValueError("geo_type must be 'block group' or 'tract'")

    url = source_url or _default_lodes_url(state_fips, vintage)
    stats = EmploymentIngestStats(
        state_fips=state_fips,
        vintage=vintage,
        source_url=url,
    )

    try:
        stream = _open_lodes_stream(url)
    except Exception as exc:  # noqa: BLE001
        stats.error = f"{type(exc).__name__}: {exc}"
        return stats

    aggregated: dict[str, dict[str, Any]] = {}
    sector_totals: dict[str, int] = {label: 0 for label in SECTOR_COLUMNS.values()}
    total_jobs = 0

    with stream:
        for row in _iter_block_rows(stream):
            stats.rows_fetched += 1
            block_geoid = str(row.get("w_geocode") or "").strip()
            if len(block_geoid) < 12:
                stats.blocks_skipped += 1
                continue
            target_geoid = block_geoid[:12] if geo_type == "block group" else block_geoid[:11]
            c000 = _safe_int(row.get("C000"))
            if c000 <= 0:
                continue
            bucket = aggregated.setdefault(
                target_geoid,
                {
                    "jobs_total": 0,
                    "jobs_by_sector": {label: 0 for label in SECTOR_COLUMNS.values()},
                },
            )
            bucket["jobs_total"] += c000
            for col, label in SECTOR_COLUMNS.items():
                value = _safe_int(row.get(col))
                bucket["jobs_by_sector"][label] += value
                sector_totals[label] += value
            total_jobs += c000

    if not aggregated:
        stats.error = "no rows aggregated from source"
        return stats

    stats.sector_totals = sector_totals
    stats.total_jobs = total_jobs

    upsert_sql = text(
        """
        INSERT INTO employment_workplaces (
            id, state_fips, geoid, geo_type, vintage,
            jobs_total, jobs_by_sector, centroid, source,
            metadata_json, created_at, updated_at
        )
        VALUES (
            gen_random_uuid(), :state_fips, :geoid, :geo_type, :vintage,
            :jobs_total, CAST(:jobs_by_sector AS jsonb),
            ST_SetSRID(ST_GeomFromText(CAST(:centroid_wkt AS text)), 4326),
            'lehd_wac',
            CAST(:metadata_json AS jsonb),
            now(),
            now()
        )
        ON CONFLICT (geoid, geo_type, vintage) DO UPDATE
            SET jobs_total = EXCLUDED.jobs_total,
                jobs_by_sector = EXCLUDED.jobs_by_sector,
                centroid = COALESCE(EXCLUDED.centroid, employment_workplaces.centroid),
                metadata_json = employment_workplaces.metadata_json || EXCLUDED.metadata_json,
                updated_at = now()
        """
    )

    centroids = _load_centroids(db, state_fips=state_fips, geo_type=geo_type)

    import json as _json

    for geoid, bucket in aggregated.items():
        centroid_wkt = None
        lon_lat = centroids.get(geoid)
        if lon_lat is not None:
            centroid_wkt = f"POINT({lon_lat[0]} {lon_lat[1]})"
            stats.centroids_attached += 1
        db.execute(
            upsert_sql,
            {
                "state_fips": state_fips,
                "geoid": geoid,
                "geo_type": geo_type,
                "vintage": vintage,
                "jobs_total": int(bucket["jobs_total"]),
                "jobs_by_sector": _json.dumps(bucket["jobs_by_sector"]),
                "centroid_wkt": centroid_wkt,
                "metadata_json": _json.dumps({"source_url": url, "vintage": vintage}),
            },
        )
        stats.block_groups_written += 1

    db.commit()
    return stats


def _load_centroids(
    db: Session, *, state_fips: str, geo_type: str
) -> dict[str, tuple[float, float]]:
    rows = db.execute(
        text(
            """
            SELECT geoid,
                   ST_X(ST_Centroid(geom)) AS lon,
                   ST_Y(ST_Centroid(geom)) AS lat
              FROM census_geographies
             WHERE state_fips = :state_fips
               AND geo_type = :geo_type
               AND geom IS NOT NULL
            """
        ),
        {"state_fips": state_fips, "geo_type": geo_type},
    ).all()
    out: dict[str, tuple[float, float]] = {}
    for row in rows:
        if row.geoid and row.lon is not None and row.lat is not None:
            out[str(row.geoid)] = (float(row.lon), float(row.lat))
    return out


def employment_summary(
    db: Session,
    *,
    state_fips: str | None = None,
    geo_type: str | None = None,
) -> dict[str, Any]:
    where: list[str] = []
    params: dict[str, Any] = {}
    if state_fips:
        where.append("state_fips = :state_fips")
        params["state_fips"] = state_fips
    if geo_type:
        where.append("geo_type = :geo_type")
        params["geo_type"] = geo_type
    where_sql = f"WHERE {' AND '.join(where)}" if where else ""

    row = db.execute(
        text(
            f"""
            SELECT COUNT(*)::int AS rows,
                   COALESCE(SUM(jobs_total), 0)::bigint AS total_jobs,
                   COUNT(DISTINCT state_fips)::int AS state_count,
                   MAX(vintage) AS latest_vintage,
                   COUNT(*) FILTER (WHERE centroid IS NOT NULL)::int AS with_centroid
              FROM employment_workplaces
             {where_sql}
            """
        ),
        params,
    ).one()
    by_state = db.execute(
        text(
            f"""
            SELECT state_fips,
                   COUNT(*)::int AS rows,
                   COALESCE(SUM(jobs_total), 0)::bigint AS total_jobs,
                   MAX(vintage) AS vintage
              FROM employment_workplaces
             {where_sql}
             GROUP BY state_fips
             ORDER BY total_jobs DESC
            """
        ),
        params,
    ).all()
    return {
        "rows": int(row.rows or 0),
        "total_jobs": int(row.total_jobs or 0),
        "state_count": int(row.state_count or 0),
        "latest_vintage": int(row.latest_vintage) if row.latest_vintage is not None else None,
        "with_centroid": int(row.with_centroid or 0),
        "by_state": [
            {
                "state_fips": r.state_fips,
                "rows": int(r.rows or 0),
                "total_jobs": int(r.total_jobs or 0),
                "vintage": int(r.vintage) if r.vintage is not None else None,
            }
            for r in by_state
        ],
    }


def list_employment_centroids(
    db: Session,
    *,
    state_fips: str,
    geo_type: str = "block group",
    vintage: int | None = None,
    limit: int = 50_000,
) -> list[dict[str, Any]]:
    params: dict[str, Any] = {
        "state_fips": state_fips,
        "geo_type": geo_type,
        "limit": limit,
    }
    vintage_clause = ""
    if vintage is not None:
        vintage_clause = "AND vintage = :vintage"
        params["vintage"] = vintage
    rows = db.execute(
        text(
            f"""
            SELECT geoid,
                   jobs_total,
                   ST_X(centroid) AS lon,
                   ST_Y(centroid) AS lat
              FROM employment_workplaces
             WHERE state_fips = :state_fips
               AND geo_type = :geo_type
               AND centroid IS NOT NULL
               {vintage_clause}
             ORDER BY jobs_total DESC
             LIMIT :limit
            """
        ),
        params,
    ).all()
    return [
        {
            "geoid": str(r.geoid),
            "jobs_total": int(r.jobs_total or 0),
            "lon": float(r.lon),
            "lat": float(r.lat),
        }
        for r in rows
    ]


def delete_employment_ingest_job_data(
    db: Session,
    *,
    job_id: uuid.UUID,
    kind: str,
    status: str,
    params: dict[str, Any],
    scope: dict[str, Any],
) -> dict[str, int]:
    if kind != "employment_ingest":
        raise ValueError("not an employment ingest job")
    if status in ("running", "queued"):
        raise ValueError("job is still active")

    state_fips = str(params.get("state_fips") or scope.get("state_fips") or "").strip().zfill(2)
    vintage = params.get("vintage")
    geo_type = str(params.get("geo_type") or "block group")
    if not state_fips or vintage is None:
        raise ValueError("job has no state_fips or vintage")

    result = db.execute(
        text(
            """
            DELETE FROM employment_workplaces
             WHERE state_fips = :state_fips
               AND vintage = :vintage
               AND geo_type = :geo_type
            """
        ),
        {
            "state_fips": state_fips,
            "vintage": int(vintage),
            "geo_type": geo_type,
        },
    )
    return {"rows_deleted": int(result.rowcount or 0)}
