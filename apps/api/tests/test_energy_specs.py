"""FASTSim vehicle spec resolution (no fastsim import required)."""

from __future__ import annotations

from pathlib import Path

from app.config import Settings
from app.services.fastsim_specs import describe_fastsim_resources, resolved_vehicle_specs


def test_resolved_specs_custom_list():
    cfg = {
        "fastsim_vehicle_specs": [
            {"key": "diesel", "vehicle_ref": "/tmp/a.yaml"},
            {"key": "bev", "vehicle_ref": "/tmp/b.yaml"},
        ]
    }
    s = Settings(data_dir="/unused")
    assert resolved_vehicle_specs(cfg, s) == [
        {"key": "diesel", "vehicle_ref": "/tmp/a.yaml"},
        {"key": "bev", "vehicle_ref": "/tmp/b.yaml"},
    ]


def test_resolved_specs_dual_defaults_under_data_dir(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    vdir = tmp_path / "fastsim_vehicles"
    vdir.mkdir()
    (vdir / "example_40ft_diesel_transit_bus.yaml").write_text("---\n")
    (vdir / "example_40ft_battery_electric_transit_bus.yaml").write_text("---\n")
    s = Settings()
    specs = resolved_vehicle_specs({}, s)
    assert len(specs) == 2
    assert specs[0]["key"] == "diesel"
    assert specs[1]["key"] == "bev"
    assert specs[0]["vehicle_ref"].endswith("example_40ft_diesel_transit_bus.yaml")
    assert specs[1]["vehicle_ref"].endswith("example_40ft_battery_electric_transit_bus.yaml")


def test_resolved_specs_fallback_single_resource(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("FASTSIM_VEHICLE_RESOURCE", "2012_Ford_Fusion.yaml")
    s = Settings()
    specs = resolved_vehicle_specs({}, s)
    assert specs == [{"key": "default", "vehicle_ref": "2012_Ford_Fusion.yaml"}]


def test_describe_fastsim_resources_dual_mode(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    vdir = tmp_path / "fastsim_vehicles"
    vdir.mkdir()
    (vdir / "example_40ft_diesel_transit_bus.yaml").write_text("---\n")
    (vdir / "example_40ft_battery_electric_transit_bus.yaml").write_text("---\n")
    cycles = tmp_path / "fastsim_cycles"
    cycles.mkdir()
    (cycles / "octa_like_transit_bus.csv").write_text("time,speed\n")
    desc = describe_fastsim_resources({})
    assert desc["simulation_mode"] == "dual_diesel_bev"
    assert desc["dual_spec_ready"] is True
    assert len(desc["files"]) == 4
    assert any(f["role"] == "diesel_bus" and f["exists"] for f in desc["files"])


def test_resolved_specs_absolute_paths_from_env(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    d = tmp_path / "my_diesel.yaml"
    b = tmp_path / "my_bev.yaml"
    d.write_text("---\n")
    b.write_text("---\n")
    monkeypatch.setenv("FASTSIM_DIESEL_VEHICLE", str(d))
    monkeypatch.setenv("FASTSIM_BEV_VEHICLE", str(b))
    s = Settings()
    specs = resolved_vehicle_specs({}, s)
    assert specs == [
        {"key": "diesel", "vehicle_ref": str(d.resolve())},
        {"key": "bev", "vehicle_ref": str(b.resolve())},
    ]
