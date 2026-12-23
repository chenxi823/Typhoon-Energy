"""Offline cache tests using small NetCDF files and simulated HTTP responses."""

from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, Mock

import numpy as np
import pytest
import xarray as xr

from tc_ocean.config import AppSettings
from tc_ocean.data import ocean_ohc, ocean_sst
from tc_ocean.data.cache import CacheManager, temporary_path
from tc_ocean.models import MapExtent


DAY = date(2024, 9, 3)
EXTENT = MapExtent(110, 112, 18, 19)


def _grid(path: Path, variable: str, day: str = "2024-09-03") -> bytes:
    grid = xr.Dataset(
        {variable: (("time", "longitude", "latitude"), np.arange(6).reshape(1, 3, 2) + 25)},
        coords={
            "latitude": [19.0, 18.0],
            "longitude": [110.0, 111.0, 112.0],
            "time": [np.datetime64(day)],
        },
    )
    grid.to_netcdf(path)
    return path.read_bytes()


def _downloads(monkeypatch, module, *responses):
    client = MagicMock()
    client.__enter__.return_value = client
    client.get.side_effect = [Mock(status_code=200, content=b) for b in responses]
    monkeypatch.setattr(module, "_http_client", lambda: client)
    return client


@pytest.mark.parametrize("folder", ["cache", "海洋 数据"])
def test_oisst_rejects_invalid_downloads_and_reuses_mirror(tmp_path, monkeypatch, folder):
    cache = CacheManager(tmp_path / folder)
    wrong_day = _grid(tmp_path / "old.nc", "sst", "2024-09-02")
    valid = _grid(tmp_path / "ok.nc", "sst")
    client = _downloads(monkeypatch, ocean_sst, wrong_day, b"<html>offline</html>", valid)

    result = ocean_sst.fetch_oisst(DAY, EXTENT, cache)
    assert not result.from_cache and "ERDDAP" in result.dataset_id
    assert not cache.sst_daily_path(DAY).exists()
    assert not cache.sst_daily_path(DAY, "prelim").exists()
    assert result.data.tolist() == [[26, 28, 30], [25, 27, 29]]
    assert ocean_sst.fetch_oisst(DAY, EXTENT, cache).from_cache
    assert client.get.call_count == 3


def test_oisst_failed_refresh_preserves_previous_file(tmp_path, monkeypatch):
    cache = CacheManager(tmp_path)
    path = cache.sst_daily_path(DAY)
    valid = _grid(path, "sst")
    wrong_variable = _grid(tmp_path / "other.nc", "ice")
    _downloads(monkeypatch, ocean_sst, wrong_variable, b"error", b"error")
    with pytest.raises(RuntimeError, match="OISST unavailable"):
        ocean_sst.fetch_oisst(DAY, EXTENT, cache, use_cache=False)
    assert path.read_bytes() == valid
    assert list(cache.sst_dir.iterdir()) == [path]


def test_oisst_corrupt_cache_recovers_from_preliminary(tmp_path, monkeypatch):
    cache = CacheManager(tmp_path)
    cache.sst_daily_path(DAY).write_bytes(b"truncated")
    _grid(cache.sst_daily_path(DAY, "prelim"), "sst")
    client = _downloads(monkeypatch, ocean_sst)
    field = ocean_sst.fetch_oisst(DAY, EXTENT, cache)
    assert field.from_cache and "prelim" in field.source_label
    client.get.assert_not_called()


@pytest.mark.parametrize("folder", ["cache", "海洋 数据"])
def test_noaa_ohc_recovers_corrupt_cache_and_preserves_source(tmp_path, monkeypatch, folder):
    cache = CacheManager(tmp_path / folder)
    cfg = AppSettings(tmp_path, cache.root, tmp_path / "out", tmp_path / ".env")
    path = cache.ohc_slice_path("noaa_aoml_tchp", DAY, 108, 114, 16, 22)
    path.write_bytes(b"bad file")
    raw = _grid(tmp_path / "aoml.nc", "Tropical_Cyclone_Heat_Potential")
    client = _downloads(monkeypatch, ocean_ohc, raw)
    field = ocean_ohc.fetch_ohc(DAY, EXTENT, cfg, cache, source_pref="noaa")
    assert not field.from_cache and field.data.tolist() == [[26, 28, 30], [25, 27, 29]]
    cached = ocean_ohc.fetch_ohc(DAY, EXTENT, cfg, cache, source_pref="noaa")
    assert cached.from_cache and cached.source_id == "noaa_aoml_tchp"
    assert cached.data.tolist() == field.data.tolist()
    assert list(cache.ohc_dir.iterdir()) == [path]
    client.get.assert_called_once()


def test_ohc_selects_only_the_requested_day():
    da = xr.DataArray(
        [10, 20], dims="time", coords={"time": [np.datetime64("2024-09-02"), np.datetime64(DAY)]}
    )
    assert ocean_ohc._daily_layer(da, DAY).values == 20
    with pytest.raises(ValueError, match="No OHC observations"):
        ocean_ohc._daily_layer(da, date(2024, 9, 4))


def test_overlapping_writers_do_not_share_temporary_paths(tmp_path):
    dest = tmp_path / "index.json"
    with temporary_path(dest) as first:
        first.write_bytes(b"pending")
        CacheManager.atomic_write_bytes(dest, b"complete")
        assert first.read_bytes() == b"pending"
        assert dest.read_bytes() == b"complete"
    assert list(tmp_path.iterdir()) == [dest]
