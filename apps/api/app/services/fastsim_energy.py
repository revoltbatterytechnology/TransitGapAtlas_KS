"""FASTSim baseline energy scaled by route distance (Conv fuel or BEV electrical)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

logger = logging.getLogger(__name__)

CONV_ENERGY_COL = "veh.pt_type.Conv.fc.history.energy_fuel_joules"
BEV_ENERGY_COL = "veh.pt_type.BEV.res.history.energy_out_electrical_joules"


@dataclass(frozen=True)
class _FastsimBaseline:
    cycle_distance_m: float
    baseline_energy_joules: float
    drivetrain: str


def _trapz_meters(times_s: list[float], speeds_mps: list[float]) -> float:
    if len(times_s) < 2 or len(speeds_mps) < 2:
        return 0.0
    total = 0.0
    for i in range(1, len(times_s)):
        dt = float(times_s[i]) - float(times_s[i - 1])
        v = 0.5 * (float(speeds_mps[i]) + float(speeds_mps[i - 1]))
        total += v * dt
    return total


def _simdrive_df_to_pandas(df: Any) -> pd.DataFrame:
    if isinstance(df, pd.DataFrame):
        return df
    to_pd = getattr(df, "to_pandas", None)
    if callable(to_pd):
        out = to_pd()
        if not isinstance(out, pd.DataFrame):
            raise RuntimeError(
                f"FASTSim dataframe to_pandas() returned {type(out)!r}, expected pandas.DataFrame"
            )
        return out
    raise RuntimeError(
        f"FASTSim dataframe type {type(df)!r} is neither pandas.DataFrame nor Polars (no to_pandas)"
    )


def _coerce_history_float(v: Any) -> float:
    if v is None:
        return float("nan")
    if isinstance(v, bool):
        raise TypeError(f"unexpected bool in history series: {v!r}")
    if isinstance(v, (int, float)):
        return float(v)
    if hasattr(v, "item"):
        try:
            return float(v.item())
        except Exception:
            pass
    if isinstance(v, dict):
        for k in ("value", "Value", "val", "magnitude"):
            if k in v:
                return float(v[k])
    raise TypeError(f"cannot coerce history value to float: {type(v)!r}")


def _series_to_float_list(series: pd.Series) -> list[float]:
    return [_coerce_history_float(x) for x in series.tolist()]


def _first_df_column(df: pd.DataFrame, candidates: Iterable[str]) -> tuple[str, pd.Series]:
    for name in candidates:
        if name in df.columns:
            return name, df[name]
    hint = [c for c in df.columns if "time" in c or "speed" in c][:30]
    raise KeyError(
        "FASTSim result DataFrame has no time/speed column matching "
        f"{list(candidates)!r}. Sample columns: {hint}"
    )


def _vehicle_from_ref(fsim: Any, vehicle_ref: str) -> Any:
    p = Path(vehicle_ref).expanduser()
    if p.is_file():
        return fsim.Vehicle.from_file(p)
    return fsim.Vehicle.from_resource(vehicle_ref)


def _cycle_from_ref(fsim: Any, cycle_ref: str) -> Any:
    p = Path(cycle_ref).expanduser()
    if p.is_file():
        return fsim.Cycle.from_file(p)
    return fsim.Cycle.from_resource(cycle_ref)


def _last_series_value(series: pd.Series, *, label: str) -> float:
    if series is None or len(series) == 0:
        raise RuntimeError(f"FASTSim result has empty series for {label!r}")
    return float(series.iloc[-1])


def _column_names_matching(df: pd.DataFrame, must_include: tuple[str, ...]) -> list[str]:
    return [c for c in df.columns if all(fragment in str(c) for fragment in must_include)]


def _terminal_energy_joules(df: pd.DataFrame) -> tuple[float, str]:
    if CONV_ENERGY_COL in df.columns and len(df[CONV_ENERGY_COL]) > 0:
        return _last_series_value(df[CONV_ENERGY_COL], label=CONV_ENERGY_COL), "diesel"
    if BEV_ENERGY_COL in df.columns and len(df[BEV_ENERGY_COL]) > 0:
        return _last_series_value(df[BEV_ENERGY_COL], label=BEV_ENERGY_COL), "bev"
    for name in _column_names_matching(df, ("Conv", "energy_fuel_joules")):
        col = df[name]
        if len(col) > 0:
            return _last_series_value(col, label=name), "diesel"
    for name in _column_names_matching(df, ("BEV", "energy_out_electrical_joules")):
        col = df[name]
        if len(col) > 0:
            return _last_series_value(col, label=name), "bev"
    hint = [c for c in df.columns if "energy" in c and "history" in c][:25]
    raise RuntimeError(
        "FASTSim result missing conventional fuel or BEV RES electrical energy history; "
        f"tried {CONV_ENERGY_COL!r} and {BEV_ENERGY_COL!r}. Sample columns: {hint}"
    )


@lru_cache
def _baseline(vehicle_ref: str, cycle_resource: str) -> _FastsimBaseline:
    import fastsim as fsim

    veh = _vehicle_from_ref(fsim, vehicle_ref)
    veh.set_save_interval(1)
    cyc = _cycle_from_ref(fsim, cycle_resource)
    sd = fsim.SimDrive(veh, cyc)
    sd.walk()
    to_df = sd.to_dataframe
    try:
        raw = to_df(pandas=True, allow_partial=False)
    except TypeError:
        raw = to_df(allow_partial=False)
    df = _simdrive_df_to_pandas(raw)
    _, tcol = _first_df_column(
        df,
        (
            "cyc.time_seconds",
            "cyc.time",
            "veh.history.time_seconds",
            "veh.history.time",
        ),
    )
    _, scol = _first_df_column(
        df,
        (
            "veh.history.speed_ach_meters_per_second",
            "veh.history.speed_ach",
        ),
    )
    times = _series_to_float_list(tcol)
    speeds = _series_to_float_list(scol)
    dist_m = _trapz_meters(times, speeds)
    ej, kind = _terminal_energy_joules(df)
    return _FastsimBaseline(cycle_distance_m=dist_m, baseline_energy_joules=ej, drivetrain=kind)


def estimate_scaled_energy_joules(
    route_distance_km: float,
    *,
    vehicle_ref: str,
    cycle_resource: str,
) -> tuple[float, dict[str, Any]]:
    """Simulate baseline cycle for ``vehicle_ref``, scale terminal energy to ``route_distance_km``."""
    if route_distance_km <= 0:
        logger.debug(
            "FASTSim scale: skip zero_distance vehicle_ref=%r cycle=%r",
            vehicle_ref,
            cycle_resource,
        )
        return 0.0, {
            "fastsim": True,
            "note": "zero_distance",
            "vehicle_ref": vehicle_ref,
            "cycle_resource": cycle_resource,
        }
    base = _baseline(vehicle_ref, cycle_resource)
    if base.cycle_distance_m <= 0:
        raise RuntimeError("FASTSim baseline produced non-positive cycle distance")
    scale = (route_distance_km * 1000.0) / base.cycle_distance_m
    energy_j = base.baseline_energy_joules * scale
    logger.debug(
        "FASTSim scale: route_distance_km=%.6f scale=%.6f energy_J=%.3f drivetrain=%s",
        route_distance_km,
        scale,
        energy_j,
        base.drivetrain,
    )
    meta = {
        "fastsim": True,
        "vehicle_ref": vehicle_ref,
        "cycle_resource": cycle_resource,
        "drivetrain": base.drivetrain,
        "baseline_cycle_distance_m": base.cycle_distance_m,
        "baseline_energy_joules": base.baseline_energy_joules,
        "scale_vs_baseline": scale,
    }
    return energy_j, meta


def estimate_scaled_specs_for_route(
    route_distance_km: float,
    *,
    vehicle_specs: list[dict[str, str]],
    cycle_resource: str,
    co2_kg_per_kwh: float,
) -> tuple[float, dict[str, Any]]:
    """Run FASTSim once per spec entry; return primary diesel kWh (for DB column) and combined payload."""
    by_key: dict[str, Any] = {}
    for entry in vehicle_specs:
        key = str(entry["key"]).strip()
        vref = str(entry["vehicle_ref"]).strip()
        if not key or not vref:
            continue
        ej, meta = estimate_scaled_energy_joules(
            route_distance_km,
            vehicle_ref=vref,
            cycle_resource=cycle_resource,
        )
        kwh = ej / 3.6e6
        row = {
            **meta,
            "key": key,
            "energy_joules": ej,
            "energy_kwh": kwh,
            "energy_per_km_kwh": kwh / route_distance_km if route_distance_km > 0 else 0.0,
            "co2_kg": kwh * co2_kg_per_kwh,
        }
        by_key[key] = row

    if not by_key:
        raise RuntimeError("fastsim_vehicle_specs resolved empty; nothing to simulate")

    diesel_row = by_key.get("diesel") or next(iter(by_key.values()))
    primary_kwh = float(diesel_row.get("energy_kwh") or 0.0)

    payload = {
        "fastsim": True,
        "cycle_resource": cycle_resource,
        "co2_kg_per_kwh": co2_kg_per_kwh,
        "specs": by_key,
        "primary_spec_key": diesel_row["key"],
    }
    return primary_kwh, payload


def clear_baseline_cache() -> None:
    """Clear LRU caches (e.g. after tests mutate vehicle files)."""
    _baseline.cache_clear()
