"""Build synthetic 1 Hz OCTA-like transit CSV for FASTSim (see ``udds.csv`` columns).

Usage: ``cd apps/api && python -m app.scripts.build_octa_like_cycle``
"""

from __future__ import annotations

import csv
from pathlib import Path

_DURATION_S = 1910
_AMBIENT_K = 295.15


def _speed_mps(t: int) -> float:
    dwell = 14
    accel_s = 35
    cruise_s = 30
    decel_s = 14
    period = dwell + accel_s + cruise_s + decel_s
    phase = t % period
    if phase < dwell:
        return 0.0
    if phase < dwell + accel_s:
        return 12.0 * (phase - dwell) / float(accel_s)
    if phase < dwell + accel_s + cruise_s:
        return 12.0
    return max(
        0.0,
        12.0 * (1.0 - (phase - (dwell + accel_s + cruise_s)) / float(decel_s)),
    )


def main() -> None:
    root = Path(__file__).resolve().parents[2]
    out = root / "data" / "fastsim_cycles" / "octa_like_transit_bus.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    headers = (
        "time_seconds",
        "speed_meters_per_second",
        "grade",
        "pwr_max_charge_watts",
        "temp_amb_air_kelvin",
        "pwr_solar_load_watts",
    )
    with out.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(headers)
        for s in range(_DURATION_S + 1):
            w.writerow([float(s), _speed_mps(s), 0.0, 0.0, _AMBIENT_K, 0.0])
    print(f"wrote {out} ({_DURATION_S + 1} rows)")


if __name__ == "__main__":
    main()
