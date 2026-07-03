"""Routing backend abstraction for GTFS shape synthesis.

The PoC defaults to the public OSRM demo server. Production deployments
should set ``ROUTING_BACKEND=osrm_self_hosted`` and point ``OSRM_BASE_URL``
at an internal OSRM instance. Future backends (Valhalla, GraphHopper) can
implement the same :class:`RoutingBackend` protocol.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Protocol, Sequence

import httpx
from shapely.geometry import LineString

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)


Coord = tuple[float, float]  # (lon, lat)


class RoutingError(Exception):
    """Raised when a routing backend cannot produce a route for the given coords."""


class RoutingBackend(Protocol):
    name: str

    def route(self, coords: Sequence[Coord]) -> LineString:
        """Return a snapped LineString through ``coords`` (lon, lat)."""


@dataclass
class _OsrmBackend:
    base_url: str
    timeout_s: float = 30.0
    retries: int = 2
    name: str = "osrm"

    def route(self, coords: Sequence[Coord]) -> LineString:
        if len(coords) < 2:
            raise RoutingError("OSRM requires at least 2 coordinates")
        coord_str = ";".join(f"{lon:.6f},{lat:.6f}" for lon, lat in coords)
        url = (
            f"{self.base_url.rstrip('/')}/route/v1/driving/{coord_str}"
            "?geometries=geojson&overview=full&continue_straight=true"
        )
        for attempt in range(self.retries + 1):
            try:
                with httpx.Client(timeout=self.timeout_s, follow_redirects=True) as client:
                    resp = client.get(url)
                    resp.raise_for_status()
                    payload = resp.json()
            except httpx.HTTPError as exc:
                if attempt < self.retries:
                    time.sleep(0.6 * (attempt + 1))
                    continue
                raise RoutingError(f"OSRM HTTP error: {exc}") from exc
            if payload.get("code") != "Ok":
                raise RoutingError(
                    f"OSRM returned code={payload.get('code')!r}: {payload.get('message')}"
                )
            routes = payload.get("routes") or []
            if not routes:
                raise RoutingError("OSRM returned no routes")
            geom = routes[0].get("geometry") or {}
            line_coords = geom.get("coordinates") or []
            if len(line_coords) < 2:
                raise RoutingError("OSRM route geometry too short")
            return LineString([(float(c[0]), float(c[1])) for c in line_coords])
        raise RoutingError("OSRM exhausted retries")


def get_routing_backend(settings: Settings | None = None) -> RoutingBackend:
    settings = settings or get_settings()
    if settings.routing_backend in ("osrm_public", "osrm_self_hosted"):
        base = settings.osrm_base_url
        name = settings.routing_backend
        return _OsrmBackend(base_url=base, name=name)
    raise ValueError(f"unsupported routing backend: {settings.routing_backend!r}")
