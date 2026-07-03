"""FASTSim vehicle YAML resolution (no DB imports)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.config import Settings, get_settings


def _resolved_path(settings: Settings, configured: str) -> Path:
    p = Path(configured.strip())
    if p.is_absolute():
        return p
    return Path(settings.data_dir) / p


def resolved_vehicle_specs(cfg: dict, settings: Settings) -> list[dict[str, str]]:
    raw = cfg.get("fastsim_vehicle_specs")
    if isinstance(raw, list) and len(raw) > 0:
        out: list[dict[str, str]] = []
        for x in raw:
            if not isinstance(x, dict):
                continue
            k, v = x.get("key"), x.get("vehicle_ref")
            if k is None or v is None:
                continue
            ks, vs = str(k).strip(), str(v).strip()
            if ks and vs:
                out.append({"key": ks, "vehicle_ref": vs})
        if out:
            return out

    diesel_p = _resolved_path(settings, settings.fastsim_diesel_vehicle)
    bev_p = _resolved_path(settings, settings.fastsim_bev_vehicle)
    specs: list[dict[str, str]] = []
    if diesel_p.is_file():
        specs.append({"key": "diesel", "vehicle_ref": str(diesel_p.resolve())})
    if bev_p.is_file():
        specs.append({"key": "bev", "vehicle_ref": str(bev_p.resolve())})
    if specs:
        return specs

    fallback_ref = str(
        cfg.get("fastsim_vehicle_resource", settings.fastsim_vehicle_resource)
    )
    return [{"key": "default", "vehicle_ref": fallback_ref}]


def _vehicle_ref_exists(settings: Settings, vehicle_ref: str) -> bool:
    ref = vehicle_ref.strip()
    if not ref:
        return False
    p = Path(ref)
    if p.is_absolute():
        return p.is_file()
    return (Path(settings.data_dir) / ref).is_file()


def describe_fastsim_resources(cfg: dict | None = None) -> dict[str, Any]:
    """Resolved FASTSim file paths and vehicle spec keys (for settings / run logs)."""

    settings = get_settings()
    cfg = cfg or {}
    data_dir = Path(settings.data_dir).resolve()

    diesel_cfg = str(settings.fastsim_diesel_vehicle)
    bev_cfg = str(settings.fastsim_bev_vehicle)
    cycle_cfg = str(cfg.get("fastsim_cycle_resource", settings.fastsim_cycle_resource))

    diesel_p = _resolved_path(settings, diesel_cfg)
    bev_p = _resolved_path(settings, bev_cfg)
    cycle_p = _resolved_path(settings, cycle_cfg)

    files: list[dict[str, Any]] = [
        {
            "role": "diesel_bus",
            "configured": diesel_cfg,
            "path": str(diesel_p),
            "exists": diesel_p.is_file(),
        },
        {
            "role": "bev_bus",
            "configured": bev_cfg,
            "path": str(bev_p),
            "exists": bev_p.is_file(),
        },
        {
            "role": "drive_cycle",
            "configured": cycle_cfg,
            "path": str(cycle_p),
            "exists": cycle_p.is_file(),
        },
    ]

    specs = resolved_vehicle_specs(cfg, settings)
    vehicle_specs: list[dict[str, Any]] = []
    for s in specs:
        vref = str(s["vehicle_ref"])
        vehicle_specs.append(
            {
                "key": s["key"],
                "vehicle_ref": vref,
                "vehicle_ref_exists": _vehicle_ref_exists(settings, vref),
            }
        )

    keys = {s["key"] for s in specs}
    has_diesel = "diesel" in keys
    has_bev = "bev" in keys
    if has_diesel and has_bev:
        simulation_mode = "dual_diesel_bev"
    elif "default" in keys:
        simulation_mode = "default_single"
    elif len(specs) == 1:
        simulation_mode = "single_custom"
    else:
        simulation_mode = "partial"

    notes: list[str] = []
    if simulation_mode == "default_single":
        notes.append(
            "Transit bus YAML files were not found; FASTSim uses the fallback "
            "vehicle only (BEV column will be empty in the UI)."
        )
    elif simulation_mode == "partial":
        missing = [s["key"] for s in vehicle_specs if not s["vehicle_ref_exists"]]
        if missing:
            notes.append(f"Missing vehicle file(s) for: {', '.join(missing)}.")
    if not cycle_p.is_file():
        notes.append("Drive cycle file is missing; FASTSim runs may fail.")

    return {
        "data_dir": str(data_dir),
        "simulation_mode": simulation_mode,
        "dual_spec_ready": has_diesel and has_bev,
        "files": files,
        "vehicle_specs": vehicle_specs,
        "cycle_resource": cycle_cfg,
        "cycle_path": str(cycle_p),
        "cycle_exists": cycle_p.is_file(),
        "notes": notes,
    }
