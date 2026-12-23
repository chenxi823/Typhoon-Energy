"""Reference-matched meteorological colormaps for SST (20-32 °C) and OHC (0-200 kJ/cm²)."""

from __future__ import annotations

import numpy as np
from matplotlib.colors import BoundaryNorm, LinearSegmentedColormap

SST_MIN = 20.0
SST_MAX = 32.0
SST_FILL_LEVELS = np.arange(SST_MIN, SST_MAX + 0.01, 0.25)
SST_LINE_LEVELS = np.arange(SST_MIN, SST_MAX + 0.01, 0.5)
SST_CBAR_TICKS = np.arange(SST_MIN, SST_MAX + 0.01, 1.0)

OHC_MIN = 0.0
OHC_MAX = 200.0
OHC_FILL_LEVELS = np.arange(OHC_MIN, OHC_MAX + 0.01, 5.0)
OHC_LINE_LEVELS = np.arange(10.0, OHC_MAX + 0.01, 10.0)
OHC_CBAR_TICKS = np.arange(OHC_MIN, OHC_MAX + 0.01, 20.0)


def build_sst_colormap() -> tuple[LinearSegmentedColormap, BoundaryNorm]:
    """Build custom cyan -> green -> yellow -> orange -> red -> magenta -> lavender SST palette."""
    stops = [
        (20.0, "#7ee5de"),
        (21.0, "#54d79b"),
        (22.0, "#38c668"),
        (23.0, "#24ad48"),
        (24.0, "#128d32"),
        (24.6, "#168227"),
        (25.2, "#6cbf22"),
        (25.7, "#d7dc1d"),
        (26.1, "#fbe315"),
        (26.7, "#f7ae15"),
        (27.3, "#f17f13"),
        (27.8, "#e54c12"),
        (28.3, "#d31f14"),
        (28.8, "#b70c1e"),
        (29.3, "#c81d4a"),
        (29.8, "#db3b7d"),
        (30.3, "#e765b4"),
        (30.8, "#f093dd"),
        (31.4, "#f6bef0"),
        (32.0, "#fae2f8"),
    ]
    normalized = [((val - SST_MIN) / (SST_MAX - SST_MIN), color) for val, color in stops]
    cmap = LinearSegmentedColormap.from_list("tc_ocean_sst", normalized, N=256)
    cmap = cmap.with_extremes(under="#93ecec", over="#fceafa", bad=(1.0, 1.0, 1.0, 0.0))
    norm = BoundaryNorm(SST_FILL_LEVELS, ncolors=cmap.N, clip=False)
    return cmap, norm


def build_ohc_colormap() -> tuple[LinearSegmentedColormap, BoundaryNorm]:
    """Build custom cyan -> teal -> green -> yellow -> orange -> red -> magenta OHC palette."""
    stops = [
        (0.0, "#05b5d4"),
        (15.0, "#10c0b5"),
        (30.0, "#23c97d"),
        (45.0, "#51d44d"),
        (60.0, "#97de34"),
        (75.0, "#dfdd2d"),
        (90.0, "#f8c92b"),
        (105.0, "#f8a527"),
        (120.0, "#f47c24"),
        (135.0, "#ee5428"),
        (150.0, "#e93039"),
        (165.0, "#e41d58"),
        (180.0, "#e6248e"),
        (200.0, "#ec5ab6"),
    ]
    normalized = [((val - OHC_MIN) / (OHC_MAX - OHC_MIN), color) for val, color in stops]
    cmap = LinearSegmentedColormap.from_list("tc_ocean_ohc", normalized, N=256)
    cmap = cmap.with_extremes(under="#ffffff", over="#f8d9ec", bad=(1.0, 1.0, 1.0, 0.0))
    norm = BoundaryNorm(OHC_FILL_LEVELS, ncolors=cmap.N, clip=False)
    return cmap, norm
