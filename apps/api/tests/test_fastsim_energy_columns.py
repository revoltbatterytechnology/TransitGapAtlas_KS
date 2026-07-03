"""Column resolution for FASTSim SimDrive dataframes (no fastsim import)."""

import pandas as pd
import pytest

from app.services.fastsim_energy import (
    BEV_ENERGY_COL,
    CONV_ENERGY_COL,
    _first_df_column,
    _series_to_float_list,
    _terminal_energy_joules,
)


def test_time_column_prefers_legacy_name() -> None:
    df = pd.DataFrame({"cyc.time_seconds": [0.0, 1.0], "cyc.time": [9.0, 10.0]})
    name, _ = _first_df_column(
        df,
        (
            "cyc.time_seconds",
            "cyc.time",
        ),
    )
    assert name == "cyc.time_seconds"


def test_time_column_falls_back_to_cyc_time() -> None:
    df = pd.DataFrame({"cyc.time": [0.0, 1.0, 2.0]})
    name, col = _first_df_column(
        df,
        (
            "cyc.time_seconds",
            "cyc.time",
        ),
    )
    assert name == "cyc.time"
    assert _series_to_float_list(col) == [0.0, 1.0, 2.0]


def test_missing_column_raises_with_hint() -> None:
    df = pd.DataFrame({"other": [1]})
    with pytest.raises(KeyError, match="cyc.time"):
        _first_df_column(df, ("cyc.time_seconds", "cyc.time"))


def test_coerce_dict_value() -> None:
    df = pd.DataFrame({"cyc.time": [{"value": 0.5}, {"value": 1.5}]})
    _, col = _first_df_column(df, ("cyc.time",))
    assert _series_to_float_list(col) == [0.5, 1.5]


def test_terminal_energy_empty_series_raises() -> None:
    df = pd.DataFrame({CONV_ENERGY_COL: pd.Series(dtype=float)})
    with pytest.raises(RuntimeError, match="missing conventional"):
        _terminal_energy_joules(df)


def test_terminal_energy_fuzzy_conv_column() -> None:
    col = "x.veh.pt_type.Conv.fc.history.energy_fuel_joules"
    df = pd.DataFrame(
        {
            "cyc.time_seconds": [0.0, 1.0],
            col: [0.0, 1.0e6],
        }
    )
    j, kind = _terminal_energy_joules(df)
    assert kind == "diesel"
    assert j == 1.0e6


def test_terminal_energy_bev_primary_name() -> None:
    df = pd.DataFrame(
        {
            "cyc.time_seconds": [0.0, 1.0],
            BEV_ENERGY_COL: [0.0, 2.0e6],
        }
    )
    j, kind = _terminal_energy_joules(df)
    assert kind == "bev"
    assert j == 2.0e6
