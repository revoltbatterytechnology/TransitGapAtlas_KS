"""Thin abstraction over r5py for travel-time matrices.

Reachability metrics use ``TravelTimeMatrix`` rows filtered by a cutoff
threshold. ``r5py.Isochrones`` is disabled.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Iterable, Protocol, Sequence

from sqlalchemy.orm import Session

from app.config import get_settings
from app.services import r5_network

logger = logging.getLogger(__name__)


WALK = "WALK"
TRANSIT = "TRANSIT"
DEFAULT_MODES: tuple[str, ...] = (TRANSIT, WALK)


@dataclass
class Point:
    """Single origin/destination row passed to the engine."""

    point_id: str
    lon: float
    lat: float


@dataclass
class MatrixRow:
    from_id: str
    to_id: str
    travel_time_min: float | None  # None means unreachable within max_time


@dataclass
class IsochronePolygon:
    point_id: str
    cutoff_min: int
    geometry: dict[str, Any]  # GeoJSON geometry


@dataclass
class MatrixResult:
    rows: list[MatrixRow]
    requested_origins: int
    requested_destinations: int
    cells_returned: int
    departure: str
    max_time_min: int


@dataclass
class IsochronesResult:
    polygons: list[IsochronePolygon]
    departure: str
    cutoffs_min: list[int]


class TransitRoutingBackend(Protocol):
    name: str

    def is_ready(self, *, db: Session | None = None) -> bool: ...

    def travel_time_matrix(
        self,
        origins: Sequence[Point],
        destinations: Sequence[Point],
        *,
        departure: datetime,
        modes: Sequence[str],
        max_time_min: int,
        db: Session | None = None,
    ) -> MatrixResult: ...

    def isochrones(
        self,
        origins: Sequence[Point],
        *,
        cutoffs_min: Sequence[int],
        departure: datetime,
        modes: Sequence[str],
        db: Session | None = None,
    ) -> IsochronesResult: ...


def _parse_default_departure() -> datetime:
    settings = get_settings()
    try:
        return datetime.fromisoformat(settings.r5_default_departure)
    except ValueError:
        logger.warning(
            "R5_DEFAULT_DEPARTURE %r is not ISO 8601; falling back to a fixed default",
            settings.r5_default_departure,
        )
        return datetime(2025, 9, 9, 7, 30, 0)


def default_departure() -> datetime:
    return _parse_default_departure()


def normalize_modes(modes: Iterable[str] | None) -> list[str]:
    if not modes:
        return list(DEFAULT_MODES)
    out: list[str] = []
    seen: set[str] = set()
    for mode in modes:
        token = (mode or "").strip().upper()
        if not token or token in seen:
            continue
        seen.add(token)
        out.append(token)
    return out or list(DEFAULT_MODES)


class _R5PyBackend:
    """``TransitRoutingBackend`` implementation that talks to r5py."""

    name = "r5py"

    def is_ready(self, *, db: Session | None = None) -> bool:
        if r5_network.is_available():
            return True
        if db is None:
            return False
        try:
            r5_network.get_network(db=db)
        except r5_network.R5NetworkError:
            return False
        return True

    def _r5py_modes(self, modes: Sequence[str]) -> list[Any]:
        """Convert string modes into ``r5py.TransportMode`` enum values."""
        import r5py

        out: list[Any] = []
        for mode in modes:
            attr = (mode or "").strip().upper()
            value = getattr(r5py.TransportMode, attr, None)
            if value is None:
                raise ValueError(f"unsupported r5 transport mode: {mode!r}")
            out.append(value)
        return out

    def _points_to_gdf(self, points: Sequence[Point]) -> Any:
        import geopandas as gpd
        from shapely.geometry import Point as ShPoint

        if not points:
            return gpd.GeoDataFrame(
                {"id": [], "geometry": []}, crs="EPSG:4326"
            )
        return gpd.GeoDataFrame(
            {
                "id": [p.point_id for p in points],
                "geometry": [ShPoint(p.lon, p.lat) for p in points],
            },
            crs="EPSG:4326",
        )

    def travel_time_matrix(
        self,
        origins: Sequence[Point],
        destinations: Sequence[Point],
        *,
        departure: datetime,
        modes: Sequence[str],
        max_time_min: int,
        db: Session | None = None,
    ) -> MatrixResult:
        if not origins or not destinations:
            return MatrixResult(
                rows=[],
                requested_origins=len(origins),
                requested_destinations=len(destinations),
                cells_returned=0,
                departure=departure.isoformat(),
                max_time_min=max_time_min,
            )

        import r5py

        network = r5_network.get_network(db=db)
        r5_modes = self._r5py_modes(modes)
        max_time = timedelta(minutes=int(max_time_min))
        settings = get_settings()
        window = timedelta(minutes=int(settings.r5_departure_time_window_minutes))

        ttm = r5py.TravelTimeMatrix(
            transport_network=network,
            origins=self._points_to_gdf(origins),
            destinations=self._points_to_gdf(destinations),
            departure=departure,
            departure_time_window=window,
            transport_modes=r5_modes,
            max_time=max_time,
        )

        rows: list[MatrixRow] = []
        for record in ttm.itertuples():
            from_id = getattr(record, "from_id", None)
            to_id = getattr(record, "to_id", None)
            travel = getattr(record, "travel_time", None)
            value: float | None
            if travel is None:
                value = None
            else:
                if isinstance(travel, timedelta):
                    value = round(travel.total_seconds() / 60.0, 2)
                else:
                    try:
                        value = round(float(travel), 2)
                    except (TypeError, ValueError):
                        value = None
            rows.append(
                MatrixRow(
                    from_id=str(from_id) if from_id is not None else "",
                    to_id=str(to_id) if to_id is not None else "",
                    travel_time_min=value,
                )
            )

        return MatrixResult(
            rows=rows,
            requested_origins=len(origins),
            requested_destinations=len(destinations),
            cells_returned=len(rows),
            departure=departure.isoformat(),
            max_time_min=max_time_min,
        )

    def isochrones(
        self,
        origins: Sequence[Point],
        *,
        cutoffs_min: Sequence[int],
        departure: datetime,
        modes: Sequence[str],
        db: Session | None = None,
    ) -> IsochronesResult:
        """Disabled — use travel_time_matrix + cutoff threshold instead."""
        logger.info(
            "r5py isochrones skipped (disabled); use TravelTimeMatrix + cutoff"
        )
        return IsochronesResult(
            polygons=[],
            departure=departure.isoformat(),
            cutoffs_min=list(cutoffs_min),
        )


_BACKEND: TransitRoutingBackend = _R5PyBackend()


def get_backend() -> TransitRoutingBackend:
    return _BACKEND
