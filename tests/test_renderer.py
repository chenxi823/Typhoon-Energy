"""End-to-end synthetic rendering smoke tests (vertical composite, separate, side-by-side, EN/ZH)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from tc_ocean.core.analysis import determine_peak, sample_peak_ocean_stats
from tc_ocean.core.extent import compute_auto_extent
from tc_ocean.models import (
    OceanField,
    RenderOptions,
    StormCandidate,
    StormTrack,
    TrackPoint,
)
from tc_ocean.plotting import renderer
from tc_ocean.plotting.renderer import render_storm_figures


@pytest.fixture(autouse=True)
def offline_land_feature(monkeypatch) -> None:
    """Keep synthetic renderer tests independent of Cartopy downloads and user caches."""
    monkeypatch.setattr(renderer, "_select_land_feature", lambda cache_root=None: None)


def _synthetic_scene():
    points = [
        TrackPoint(datetime(2026, 10, 15, 0, tzinfo=timezone.utc), 8.5, 164.0, 35.0, 1002.0),
        TrackPoint(datetime(2026, 10, 17, 0, tzinfo=timezone.utc), 11.2, 150.0, 80.0, 975.0),
        TrackPoint(datetime(2026, 10, 18, 12, tzinfo=timezone.utc), 14.0, 138.0, 125.0, 935.0),
        TrackPoint(datetime(2026, 10, 20, 6, tzinfo=timezone.utc), 17.4, 131.4, 160.0, 895.0),
        TrackPoint(datetime(2026, 10, 22, 0, tzinfo=timezone.utc), 24.4, 123.0, 115.0, 945.0),
        TrackPoint(datetime(2026, 10, 24, 0, tzinfo=timezone.utc), 31.8, 130.0, 60.0, 982.0),
    ]
    cand = StormCandidate(
        storm_id="WP232026",
        name="CHAMPI",
        year=2026,
        basin="WP",
        source="atcf",
        source_label="JTWC provisional B-deck",
        agency_label="Official",
    )
    track = StormTrack(candidate=cand, points=points)
    peak = determine_peak(track, lead_days=2.0)
    extent = compute_auto_extent(points, manual_extent=(120.0, 168.0, 5.0, 36.0))

    lats = np.linspace(4.0, 37.0, 67)
    lons = np.linspace(119.0, 169.0, 101)
    lon2d, lat2d = np.meshgrid(lons, lats)

    sst_vals = 31.2 - 0.22 * np.maximum(lat2d - 10.0, 0.0) + 0.5 * np.sin((lon2d - 125.0) / 8.0)
    ohc_vals = np.maximum(
        0.0,
        145.0 - 4.8 * np.maximum(lat2d - 12.0, 0.0) + 25.0 * np.cos((lon2d - 131.4) / 5.0),
    )

    sst = OceanField(
        kind="sst",
        data=sst_vals,
        lat=lats,
        lon=lons,
        target_date=date(2026, 10, 18),
        source_id="oisst_v21",
        source_label="NOAA OISST v2.1",
        dataset_id="oisst-avhrr-v02r01",
        units="°C",
    )
    ohc = OceanField(
        kind="ohc",
        data=ohc_vals,
        lat=lats,
        lon=lons,
        target_date=date(2026, 10, 18),
        source_id="cmems_glo12",
        source_label="Copernicus Marine GLO12",
        dataset_id="cmems_mod_glo_phy-thetao_anfc_0.083deg_P1D-m",
        units="kJ/cm²",
    )
    stats = sample_peak_ocean_stats(sst, ohc, peak)
    return track, peak, sst, ohc, stats, extent


def test_render_vertical_composite_default_en(tmp_path: Path) -> None:
    track, peak, sst, ohc, stats, extent = _synthetic_scene()
    opts = RenderOptions(
        layout="vertical",
        lang="en",
        dpi=120,
        reanalysis="170kt (Unofficial Reanalysis)",
        watermark="@test_handle",
    )
    files = render_storm_figures(track, peak, sst, ohc, stats, extent, opts, output_dir=tmp_path)
    assert len(files) == 1
    assert files[0].name.endswith("_sst_ohc.png")
    assert files[0].stat().st_size > 20_000
    with Image.open(files[0]) as im:
        assert im.height > im.width  # Vertical 2x1 stacked composite


def test_render_separate_and_chinese(tmp_path: Path) -> None:
    track, peak, sst, ohc, stats, extent = _synthetic_scene()
    opts = RenderOptions(layout="separate", lang="zh", dpi=110)
    files = render_storm_figures(track, peak, sst, ohc, stats, extent, opts, output_dir=tmp_path)
    assert len(files) == 2
    assert {f.name.split("_")[-1] for f in files} == {"sst.png", "ohc.png"}
    for f in files:
        with Image.open(f) as im:
            assert im.width > im.height


def test_render_side_by_side(tmp_path: Path) -> None:
    opts = RenderOptions(layout="side-by-side", dpi=100)
    files = render_storm_figures(*_synthetic_scene(), opts, output_dir=tmp_path)
    assert files == [tmp_path / "CHAMPI_2026_20261018_sst_ohc_side_by_side.png"]
    with Image.open(files[0]) as im:
        assert im.width > 2 * im.height


def test_render_all_writes_three_images_with_job_suffix(tmp_path: Path) -> None:
    opts = RenderOptions(layout="all", dpi=100, filename_suffix="job123")
    files = render_storm_figures(*_synthetic_scene(), opts, output_dir=tmp_path)
    prefix = "CHAMPI_2026_20261018_job123"
    expected = {tmp_path / f"{prefix}_{kind}.png" for kind in ("sst_ohc", "sst", "ohc")}
    assert len(files) == 3
    assert set(files) == set(tmp_path.iterdir()) == expected
    with (
        Image.open(tmp_path / f"{prefix}_sst_ohc.png") as combined,
        Image.open(tmp_path / f"{prefix}_sst.png") as sst,
        Image.open(tmp_path / f"{prefix}_ohc.png") as ohc,
    ):
        assert combined.width == sst.width == ohc.width
        assert combined.height > sst.height + ohc.height


def test_render_closes_figure_on_plot_error(tmp_path: Path, monkeypatch) -> None:
    before = renderer.plt.get_fignums()

    def fail_during_plot():
        assert len(renderer.plt.get_fignums()) == len(before) + 1
        raise RuntimeError("synthetic plot failure")

    monkeypatch.setattr(renderer, "build_sst_colormap", fail_during_plot)
    with pytest.raises(RuntimeError, match="synthetic plot failure"):
        render_storm_figures(*_synthetic_scene(), RenderOptions(dpi=100), output_dir=tmp_path)
    assert renderer.plt.get_fignums() == before
    assert not list(tmp_path.iterdir())
