"""OSM destination fetcher for KPI computations.

Queries the public Overpass API for four destination categories used by the
Connectivity / Accessibility / Travel-Time scores:

* regional cities  (place=city|town with population >= configurable threshold)
* hospitals        (amenity=hospital)
* universities     (amenity=university OR building=university)
* government       (amenity=townhall OR office=government)

Results are cached on disk per bbox + vintage so repeated KPI runs in the same
study area don't hammer Overpass. The fetcher is best-effort: if Overpass is
unreachable or returns junk we degrade to an empty list and let the KPI engine
report zero destinations rather than failing the run.

This module is part of the AI Insights track. It must not be imported from the
Gap Analysis pipeline.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)

OVERPASS_ENDPOINTS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)
OVERPASS_HEADERS = {"User-Agent": "kansis-poc/1.0 (transit-planning)"}

CATEGORIES = ("regional_city", "hospital", "university", "government")

DEFAULT_TIMEOUT_S = 45
CACHE_TTL_S = 60 * 60 * 24 * 7


@dataclass(frozen=True)
class Destination:
    category: str
    osm_id: str
    name: str | None
    lon: float
    lat: float
    population: int | None = None
    tags: dict[str, str] = field(default_factory=dict)


@dataclass
class DestinationFetchResult:
    bbox: tuple[float, float, float, float]
    population_min: int
    counts: dict[str, int]
    items: list[Destination]
    from_cache: bool = False
    error: str | None = None
    endpoint: str | None = None


def _cache_dir() -> Path:
    base = Path(get_settings().data_dir) / "osm_cache"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _cache_key(bbox: tuple[float, float, float, float], population_min: int) -> str:
    payload = json.dumps({"bbox": list(bbox), "pop": population_min}, sort_keys=True)
    return hashlib.sha1(payload.encode()).hexdigest()


def _read_cache(key: str) -> dict | None:
    path = _cache_dir() / f"{key}.json"
    if not path.exists():
        return None
    try:
        if (time.time() - path.stat().st_mtime) > CACHE_TTL_S:
            return None
        with path.open() as fh:
            return json.load(fh)
    except Exception:
        return None


def _write_cache(key: str, payload: dict) -> None:
    path = _cache_dir() / f"{key}.json"
    try:
        with path.open("w") as fh:
            json.dump(payload, fh)
    except Exception:
        logger.debug("failed to write OSM cache", exc_info=True)


def _overpass_query(bbox: tuple[float, float, float, float], population_min: int) -> str:
    minx, miny, maxx, maxy = bbox
    # Overpass uses (south, west, north, east).
    bb = f"{miny},{minx},{maxy},{maxx}"
    return f"""
[out:json][timeout:{DEFAULT_TIMEOUT_S}];
(
  node["amenity"="hospital"]({bb});
  way["amenity"="hospital"]({bb});
  relation["amenity"="hospital"]({bb});
  node["amenity"="university"]({bb});
  way["amenity"="university"]({bb});
  node["building"="university"]({bb});
  way["building"="university"]({bb});
  node["amenity"="townhall"]({bb});
  way["amenity"="townhall"]({bb});
  node["office"="government"]({bb});
  way["office"="government"]({bb});
  node["place"~"^(city|town)$"]["population"]({bb});
);
out center tags;
""".strip()


def _classify(tags: dict[str, str], population_min: int) -> tuple[str, int | None] | None:
    place = tags.get("place")
    amenity = tags.get("amenity")
    office = tags.get("office")
    building = tags.get("building")
    pop_raw = tags.get("population")
    pop_int: int | None = None
    if pop_raw:
        try:
            pop_int = int(str(pop_raw).split(".")[0].replace(",", "").strip())
        except ValueError:
            pop_int = None

    if amenity == "hospital":
        return "hospital", pop_int
    if amenity == "university" or building == "university":
        return "university", pop_int
    if amenity == "townhall" or office == "government":
        return "government", pop_int
    if place in ("city", "town") and pop_int is not None and pop_int >= population_min:
        return "regional_city", pop_int
    return None


def _parse_overpass(payload: dict, population_min: int) -> list[Destination]:
    out: list[Destination] = []
    for el in payload.get("elements", []):
        tags = el.get("tags") or {}
        if not tags:
            continue
        classified = _classify(tags, population_min)
        if classified is None:
            continue
        category, pop = classified

        if "lon" in el and "lat" in el:
            lon, lat = el["lon"], el["lat"]
        else:
            center = el.get("center") or {}
            lon = center.get("lon")
            lat = center.get("lat")
        if lon is None or lat is None:
            continue

        osm_id = f"{el.get('type', 'n')}/{el.get('id')}"
        name = tags.get("name")
        out.append(
            Destination(
                category=category,
                osm_id=osm_id,
                name=name,
                lon=float(lon),
                lat=float(lat),
                population=pop,
                tags={k: v for k, v in tags.items() if k in {"name", "place", "amenity", "office", "building", "population"}},
            )
        )
    return out


def fetch_destinations(
    bbox: tuple[float, float, float, float],
    *,
    population_min: int = 25_000,
    use_cache: bool = True,
) -> DestinationFetchResult:
    """Best-effort fetch of OSM destinations inside ``bbox``."""

    key = _cache_key(bbox, population_min)
    if use_cache:
        cached = _read_cache(key)
        if cached is not None:
            items = [Destination(**d) for d in cached.get("items", [])]
            return DestinationFetchResult(
                bbox=bbox,
                population_min=population_min,
                counts={c: sum(1 for i in items if i.category == c) for c in CATEGORIES},
                items=items,
                from_cache=True,
            )

    query = _overpass_query(bbox, population_min)
    last_error: str | None = None
    last_endpoint: str | None = None
    for url in OVERPASS_ENDPOINTS:
        last_endpoint = url
        try:
            with httpx.Client(
                timeout=DEFAULT_TIMEOUT_S + 5,
                headers=OVERPASS_HEADERS,
            ) as client:
                resp = client.post(url, data={"data": query})
            if resp.status_code != 200:
                body_len = len(resp.content or b"")
                last_error = f"HTTP {resp.status_code} from {url} (body_bytes={body_len})"
                logger.warning(
                    "Overpass HTTP %s from %s (body_bytes=%d)",
                    resp.status_code,
                    url,
                    body_len,
                )
                continue
            payload = resp.json()
            items = _parse_overpass(payload, population_min)
            counts = {c: sum(1 for i in items if i.category == c) for c in CATEGORIES}
            _write_cache(
                key,
                {
                    "items": [
                        {
                            "category": i.category,
                            "osm_id": i.osm_id,
                            "name": i.name,
                            "lon": i.lon,
                            "lat": i.lat,
                            "population": i.population,
                            "tags": i.tags,
                        }
                        for i in items
                    ]
                },
            )
            return DestinationFetchResult(
                bbox=bbox,
                population_min=population_min,
                counts=counts,
                items=items,
                from_cache=False,
                endpoint=url,
            )
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            logger.warning("Overpass call failed via %s: %s", url, exc)
            continue

    return DestinationFetchResult(
        bbox=bbox,
        population_min=population_min,
        counts={c: 0 for c in CATEGORIES},
        items=[],
        from_cache=False,
        error=last_error,
        endpoint=last_endpoint,
    )


def sample_destinations(
    result: DestinationFetchResult,
    *,
    per_category: int = 3,
) -> dict[str, list[dict[str, object]]]:
    """Return up to ``per_category`` lightweight samples per category for logging."""

    samples: dict[str, list[dict[str, object]]] = {c: [] for c in CATEGORIES}
    for item in result.items:
        bucket = samples.setdefault(item.category, [])
        if len(bucket) >= per_category:
            continue
        bucket.append(
            {
                "osm_id": item.osm_id,
                "name": item.name,
                "lon": round(item.lon, 5),
                "lat": round(item.lat, 5),
                "population": item.population,
            }
        )
    return samples
