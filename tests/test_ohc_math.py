"""Analytical verification tests for 3D temperature -> OHC vertical integration."""

from __future__ import annotations

import numpy as np
import pytest

from tc_ocean.data.ocean_ohc import (
    CP_J_KG_K,
    J_PER_M2_TO_KJ_PER_CM2,
    RHO0_KG_M3,
    compute_ohc_from_thetao,
)

SCALE = RHO0_KG_M3 * CP_J_KG_K * J_PER_M2_TO_KJ_PER_CM2


def test_ohc_linear_thermocline_exact_d26_interpolation() -> None:
    """Linear profile T(z) = 30 - 0.1*z crosses 26°C at z = 40 m (midpoint between 30 m & 50 m)."""
    depths = np.array([0.0, 10.0, 30.0, 50.0, 100.0])
    profile = 30.0 - 0.1 * depths  # [30, 29, 27, 25, 20]
    thetao = profile[:, None, None]

    ohc = compute_ohc_from_thetao(thetao, depths)
    # Exact analytical integral of (4 - 0.1z) from 0 to 40 is 0.5 * 4 * 40 = 80 °C·m
    expected = 80.0 * SCALE
    assert ohc[0, 0] == pytest.approx(expected, rel=1e-6)


def test_ohc_nonzero_surface_depth_extension() -> None:
    """When shallowest depth level is 0.5 m (like GLO12), skin layer [0, 0.5] uses T(0.5)."""
    depths = np.array([0.5, 20.5, 40.5])
    # Constant 28°C above 20.5 m, then linear drop to 24°C at 40.5 m (crosses 26°C at 30.5 m)
    profile = np.array([28.0, 28.0, 24.0])
    ohc = compute_ohc_from_thetao(profile[:, None, None], depths)
    # Integral = (28-26)*20.5 + 0.5*(28-26)*(10.0) = 41 + 10 = 51 °C·m
    assert ohc[0, 0] == pytest.approx(51.0 * SCALE, rel=1e-6)


def test_ohc_cold_water_land_and_shallow_shelf() -> None:
    depths = np.array([0.0, 20.0, 40.0, 80.0])
    # 4 test cells: (0,0) cold ocean, (0,1) land, (1,0) shallow warm shelf, (1,1) deep warm
    thetao = np.zeros((4, 2, 2), dtype=np.float64)
    # (0,0) Cold ocean <= 26°C -> 0.0
    thetao[:, 0, 0] = [25.5, 24.0, 22.0, 18.0]
    # (0,1) Land -> NaN
    thetao[:, 0, 1] = [np.nan, np.nan, np.nan, np.nan]
    # (1,0) Shallow warm shelf: 29°C at 0m & 20m, seafloor (NaN) below 20m -> integral = 3 * 20 = 60
    thetao[:, 1, 0] = [29.0, 29.0, np.nan, np.nan]
    # (1,1) Subsurface inversion below cold surface: surface 25°C -> still 0.0
    thetao[:, 1, 1] = [25.0, 27.5, 25.0, 20.0]

    ohc = compute_ohc_from_thetao(thetao, depths)
    assert ohc[0, 0] == pytest.approx(0.0)
    assert np.isnan(ohc[0, 1])
    assert ohc[1, 0] == pytest.approx(60.0 * SCALE, rel=1e-6)
    assert ohc[1, 1] == pytest.approx(0.0)


def test_ohc_descending_float32_profile_stops_at_first_crossing() -> None:
    depths = np.array([50, 30, 20, 10, 0.5])
    # The deep inversion does not contribute after the first crossing at 15 m.
    thetao = np.array([30, 26, 24, 28, 28], dtype=np.float32)[:, None, None]
    thetao.flags.writeable = False
    ohc = compute_ohc_from_thetao(thetao, depths)
    assert ohc.dtype == np.float64
    assert ohc[0, 0] == pytest.approx((2 * 10 + 0.5 * 2 * 5) * SCALE)


def test_ohc_single_layer_integrates_surface_skin() -> None:
    thetao = np.array([[[29.0, 25.0, np.nan]]], dtype=np.float32)
    ohc = compute_ohc_from_thetao(thetao, np.array([0.5]))
    assert ohc[0, 0] == pytest.approx(1.5 * SCALE)
    assert ohc[0, 1] == 0.0
    assert np.isnan(ohc[0, 2])


@pytest.mark.parametrize(
    "depths", [[], [-1, 10], [0, 10, 5], [20, 0, 10], [0, 10, 10], [0, np.nan], [0, np.inf]]
)
def test_ohc_rejects_invalid_depth_axis(depths) -> None:
    with pytest.raises(ValueError, match="[Dd]epth"):
        compute_ohc_from_thetao(np.zeros((len(depths), 1, 1)), np.array(depths))
