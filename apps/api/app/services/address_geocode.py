"""Best-effort US address geocoding via the Census Bureau geocoder."""

from __future__ import annotations

import logging
import time

import httpx

logger = logging.getLogger(__name__)

CENSUS_ADDRESS_URL = "https://geocoding.geo.census.gov/geocoder/locations/address"
CENSUS_ONELINE_URL = "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"
GEocode_SLEEP_S = 0.03


def geocode_us_address(
    *,
    street: str | None,
    city: str | None,
    state: str,
    zip_code: str | None,
    client: httpx.Client | None = None,
) -> tuple[float, float] | None:
    """Return ``(lon, lat)`` for a US mailing address, or ``None`` when unresolved."""

    state = (state or "").strip().upper()
    if len(state) != 2:
        return None

    street = (street or "").strip()
    city = (city or "").strip()
    zip_code = str(zip_code or "").strip()

    owns_client = client is None
    if owns_client:
        client = httpx.Client(timeout=30)

    try:
        if street:
            coords = _structured(client, street=street, city=city, state=state, zip_code=zip_code)
            if coords is not None:
                return coords

        if city or zip_code:
            line = ", ".join(part for part in (city, f"{state} {zip_code}".strip()) if part)
            coords = _oneline(client, line)
            if coords is not None:
                return coords
    finally:
        if owns_client:
            client.close()
        time.sleep(GEocode_SLEEP_S)

    return None


def _structured(
    client: httpx.Client,
    *,
    street: str,
    city: str,
    state: str,
    zip_code: str,
) -> tuple[float, float] | None:
    try:
        resp = client.get(
            CENSUS_ADDRESS_URL,
            params={
                "benchmark": "Public_AR_Current",
                "format": "json",
                "street": street,
                "city": city,
                "state": state,
                "zip": zip_code,
            },
        )
        if resp.status_code != 200:
            return None
        matches = resp.json().get("result", {}).get("addressMatches") or []
        if not matches:
            return None
        coords = matches[0].get("coordinates") or {}
        x, y = coords.get("x"), coords.get("y")
        if x is None or y is None:
            return None
        return float(x), float(y)
    except Exception:
        logger.debug("census structured geocode failed", exc_info=True)
        return None


def _oneline(client: httpx.Client, address: str) -> tuple[float, float] | None:
    try:
        resp = client.get(
            CENSUS_ONELINE_URL,
            params={
                "benchmark": "Public_AR_Current",
                "format": "json",
                "address": address,
            },
        )
        if resp.status_code != 200:
            return None
        matches = resp.json().get("result", {}).get("addressMatches") or []
        if not matches:
            return None
        coords = matches[0].get("coordinates") or {}
        x, y = coords.get("x"), coords.get("y")
        if x is None or y is None:
            return None
        return float(x), float(y)
    except Exception:
        logger.debug("census oneline geocode failed", exc_info=True)
        return None
