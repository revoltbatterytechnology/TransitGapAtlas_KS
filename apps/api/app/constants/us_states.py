"""US states and DC reference data (USPS code, FIPS, name, approximate bbox).

Bounding boxes are coarse for map auto-fit; not precise state polygons. Kansas is the
default state for the PoC.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class UsStateRef:
    code: str        # USPS 2-letter code
    fips: str        # 2-digit FIPS
    name: str
    bbox: tuple[float, float, float, float]  # (min_lon, min_lat, max_lon, max_lat)


US_STATES: tuple[UsStateRef, ...] = (
    UsStateRef("AL", "01", "Alabama", (-88.47, 30.14, -84.89, 35.01)),
    UsStateRef("AK", "02", "Alaska", (-179.15, 51.21, -129.97, 71.44)),
    UsStateRef("AZ", "04", "Arizona", (-114.82, 31.33, -109.05, 37.00)),
    UsStateRef("AR", "05", "Arkansas", (-94.62, 33.00, -89.64, 36.50)),
    UsStateRef("CA", "06", "California", (-124.48, 32.53, -114.13, 42.01)),
    UsStateRef("CO", "08", "Colorado", (-109.06, 36.99, -102.04, 41.00)),
    UsStateRef("CT", "09", "Connecticut", (-73.73, 40.95, -71.79, 42.05)),
    UsStateRef("DE", "10", "Delaware", (-75.79, 38.45, -75.05, 39.84)),
    UsStateRef("DC", "11", "District of Columbia", (-77.12, 38.79, -76.91, 38.99)),
    UsStateRef("FL", "12", "Florida", (-87.63, 24.40, -79.97, 31.00)),
    UsStateRef("GA", "13", "Georgia", (-85.61, 30.36, -80.84, 35.00)),
    UsStateRef("HI", "15", "Hawaii", (-160.25, 18.91, -154.81, 22.24)),
    UsStateRef("ID", "16", "Idaho", (-117.24, 41.99, -111.04, 49.00)),
    UsStateRef("IL", "17", "Illinois", (-91.51, 36.97, -87.50, 42.51)),
    UsStateRef("IN", "18", "Indiana", (-88.10, 37.77, -84.78, 41.76)),
    UsStateRef("IA", "19", "Iowa", (-96.64, 40.38, -90.14, 43.50)),
    UsStateRef("KS", "20", "Kansas", (-102.05, 36.99, -94.59, 40.00)),
    UsStateRef("KY", "21", "Kentucky", (-89.57, 36.50, -81.96, 39.15)),
    UsStateRef("LA", "22", "Louisiana", (-94.04, 28.93, -88.82, 33.02)),
    UsStateRef("ME", "23", "Maine", (-71.08, 43.06, -66.95, 47.46)),
    UsStateRef("MD", "24", "Maryland", (-79.49, 37.89, -75.05, 39.72)),
    UsStateRef("MA", "25", "Massachusetts", (-73.51, 41.24, -69.93, 42.89)),
    UsStateRef("MI", "26", "Michigan", (-90.42, 41.70, -82.41, 48.31)),
    UsStateRef("MN", "27", "Minnesota", (-97.24, 43.50, -89.49, 49.38)),
    UsStateRef("MS", "28", "Mississippi", (-91.66, 30.17, -88.10, 35.01)),
    UsStateRef("MO", "29", "Missouri", (-95.77, 35.99, -89.10, 40.62)),
    UsStateRef("MT", "30", "Montana", (-116.05, 44.36, -104.04, 49.00)),
    UsStateRef("NE", "31", "Nebraska", (-104.05, 39.99, -95.31, 43.00)),
    UsStateRef("NV", "32", "Nevada", (-120.01, 35.00, -114.04, 42.00)),
    UsStateRef("NH", "33", "New Hampshire", (-72.56, 42.70, -70.61, 45.31)),
    UsStateRef("NJ", "34", "New Jersey", (-75.56, 38.93, -73.89, 41.36)),
    UsStateRef("NM", "35", "New Mexico", (-109.05, 31.33, -103.00, 37.00)),
    UsStateRef("NY", "36", "New York", (-79.76, 40.50, -71.86, 45.02)),
    UsStateRef("NC", "37", "North Carolina", (-84.32, 33.84, -75.46, 36.59)),
    UsStateRef("ND", "38", "North Dakota", (-104.05, 45.94, -96.55, 49.00)),
    UsStateRef("OH", "39", "Ohio", (-84.82, 38.40, -80.52, 42.32)),
    UsStateRef("OK", "40", "Oklahoma", (-103.00, 33.62, -94.43, 37.00)),
    UsStateRef("OR", "41", "Oregon", (-124.57, 41.99, -116.46, 46.27)),
    UsStateRef("PA", "42", "Pennsylvania", (-80.52, 39.72, -74.69, 42.27)),
    UsStateRef("RI", "44", "Rhode Island", (-71.91, 41.15, -71.12, 42.02)),
    UsStateRef("SC", "45", "South Carolina", (-83.35, 32.03, -78.54, 35.22)),
    UsStateRef("SD", "46", "South Dakota", (-104.06, 42.48, -96.44, 45.94)),
    UsStateRef("TN", "47", "Tennessee", (-90.31, 34.98, -81.65, 36.68)),
    UsStateRef("TX", "48", "Texas", (-106.65, 25.84, -93.51, 36.50)),
    UsStateRef("UT", "49", "Utah", (-114.05, 36.99, -109.04, 42.00)),
    UsStateRef("VT", "50", "Vermont", (-73.44, 42.73, -71.46, 45.02)),
    UsStateRef("VA", "51", "Virginia", (-83.68, 36.54, -75.24, 39.47)),
    UsStateRef("WA", "53", "Washington", (-124.85, 45.54, -116.92, 49.00)),
    UsStateRef("WV", "54", "West Virginia", (-82.65, 37.20, -77.72, 40.64)),
    UsStateRef("WI", "55", "Wisconsin", (-92.89, 42.49, -86.81, 47.31)),
    UsStateRef("WY", "56", "Wyoming", (-111.06, 40.99, -104.05, 45.01)),
)


DEFAULT_STATE_FIPS = "20"
DEFAULT_STATE_CODE = "KS"


def find_state_by_fips(fips: str) -> UsStateRef | None:
    fips = fips.strip().zfill(2)
    for s in US_STATES:
        if s.fips == fips:
            return s
    return None


def find_state_by_code(code: str) -> UsStateRef | None:
    code_u = code.strip().upper()
    for s in US_STATES:
        if s.code == code_u:
            return s
    return None
