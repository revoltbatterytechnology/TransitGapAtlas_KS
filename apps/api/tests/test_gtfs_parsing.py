"""Pure-function smoke tests for the GTFS ingest helpers.

These avoid PostGIS so they can run in any Python 3.11 env.
"""

from __future__ import annotations

import io
import zipfile
from datetime import time

from app.services.gtfs_ingest import (
    _ingest_feed_info,
    _parse_date,
    _parse_time,
    _to_bool,
    _to_float,
    _to_int,
    strip_empty_gtfs_txt_files,
)


class _FakeFeedImport:
    def __init__(self) -> None:
        self.feed_start_date = None
        self.feed_end_date = None
        self.metadata_json: dict = {}


def test_parse_time_handles_24_plus_hours() -> None:
    clamped, seconds = _parse_time("25:30:00")
    assert clamped == time(1, 30, 0)
    assert seconds == 25 * 3600 + 30 * 60


def test_parse_time_blank() -> None:
    assert _parse_time("") == (None, None)
    assert _parse_time(None) == (None, None)


def test_parse_date_yyyymmdd() -> None:
    assert _parse_date("20260101").isoformat() == "2026-01-01"
    assert _parse_date(None) is None
    assert _parse_date("not-a-date") is None


def test_to_int_and_float() -> None:
    assert _to_int("3") == 3
    assert _to_int("") is None
    assert _to_float("1.5") == 1.5
    assert _to_float(None) is None


def test_to_bool() -> None:
    assert _to_bool("1") is True
    assert _to_bool("0") is False
    assert _to_bool(None) is False


def _make_gtfs_zip(members: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, body in members.items():
            zf.writestr(name, body)
    return buf.getvalue()


def test_strip_empty_gtfs_txt_removes_header_only_table() -> None:
    raw = _make_gtfs_zip(
        {
            "agency.txt": "agency_id,agency_name\n1,Test Agency\n",
            "transfers.txt": "from_stop_id,to_stop_id,transfer_type\n",
        }
    )
    cleaned, removed = strip_empty_gtfs_txt_files(raw)
    assert removed == ["transfers.txt"]
    with zipfile.ZipFile(io.BytesIO(cleaned)) as zf:
        assert "agency.txt" in zf.namelist()
        assert "transfers.txt" not in zf.namelist()


def test_strip_empty_gtfs_txt_noop_when_all_tables_have_rows() -> None:
    raw = _make_gtfs_zip(
        {
            "agency.txt": "agency_id,agency_name\n1,Test Agency\n",
            "transfers.txt": "from_stop_id,to_stop_id,transfer_type\n1,2,0\n",
        }
    )
    cleaned, removed = strip_empty_gtfs_txt_files(raw)
    assert removed == []
    assert cleaned is raw


def test_ingest_feed_info_populates_dates_and_metadata() -> None:
    raw = _make_gtfs_zip(
        {
            "feed_info.txt": (
                "feed_publisher_name,feed_publisher_url,feed_lang,"
                "feed_start_date,feed_end_date,feed_version\n"
                "Lawrence Transit,http://www.lawrencetransit.org,en,"
                "20250801,20260731,17.0\n"
            ),
        }
    )
    fi = _FakeFeedImport()
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        result = _ingest_feed_info(fi, zf)  # type: ignore[arg-type]

    assert result is not None
    assert fi.feed_start_date.isoformat() == "2025-08-01"
    assert fi.feed_end_date.isoformat() == "2026-07-31"
    info = fi.metadata_json["feed_info"]
    assert info["feed_publisher_name"] == "Lawrence Transit"
    assert info["feed_publisher_url"] == "http://www.lawrencetransit.org"
    assert info["feed_lang"] == "en"
    assert info["feed_version"] == "17.0"


def test_ingest_feed_info_missing_file_is_noop() -> None:
    raw = _make_gtfs_zip(
        {"agency.txt": "agency_id,agency_name\n1,Test Agency\n"}
    )
    fi = _FakeFeedImport()
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        result = _ingest_feed_info(fi, zf)  # type: ignore[arg-type]

    assert result is None
    assert fi.feed_start_date is None
    assert fi.feed_end_date is None
    assert "feed_info" not in fi.metadata_json
