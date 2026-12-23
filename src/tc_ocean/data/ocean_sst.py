"""NOAA OISST v2.1 daily sea surface temperature fetcher with NCEI HTTPS and ERDDAP fallback."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Callable

import httpx
import numpy as np
import xarray as xr

from tc_ocean.config import DEFAULT_USER_AGENT
from tc_ocean.data.cache import NETCDF_LOCK, CacheManager, netcdf_input, snap_bbox_outward, temporary_path
from tc_ocean.models import MapExtent, OceanField

ProgressCallback = Callable[[str], None]

OISST_NCEI_BASE = (
    "https://www.ncei.noaa.gov/data/"
    "sea-surface-temperature-optimum-interpolation/v2.1/access/avhrr"
)
OISST_ERDDAP_BASE = "https://upwell.pfeg.noaa.gov/erddap/griddap/ncdcOisst21Agg.nc"


def _http_client() -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(connect=15.0, read=90.0, write=30.0, pool=15.0),
        headers={"User-Agent": DEFAULT_USER_AGENT},
        follow_redirects=True,
    )


def _extract_oisst_subset(ds: xr.Dataset, extent: MapExtent) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Extract 2D SST array aligned to extent's longitude convention with generous edge padding."""
    da = ds["sst"]

    # Squeeze singleton time / zlev dimensions
    for dim in list(da.dims):
        if dim not in ("lat", "latitude", "lon", "longitude"):
            da = da.isel({dim: 0})

    lat_name = "lat" if "lat" in da.coords else "latitude"
    lon_name = "lon" if "lon" in da.coords else "longitude"
    da = da.rename({lat_name: "lat", lon_name: "lon"}).transpose("lat", "lon")

    # Convert longitudes to the convention matching extent.central_longitude
    lons = da["lon"].values.astype(np.float64)
    if extent.central_longitude == 0.0:
        lons_norm = ((lons + 180.0) % 360.0) - 180.0
    else:
        lons_norm = np.mod(lons, 360.0)

    da = da.assign_coords(lon=lons_norm).sortby(["lat", "lon"])

    pad = 2.5
    s = max(-89.875, extent.south - pad)
    n = min(89.875, extent.north + pad)
    w = extent.west - pad
    e = extent.east + pad

    sub = da.sel(lat=slice(s, n), lon=slice(w, e))
    if sub.lat.size < 2 or sub.lon.size < 2:
        raise ValueError("OISST grid does not cover the requested map extent.")
    data = sub.values.astype(np.float64)
    # Clean sentinel fill values
    data = np.where((data < -5.0) | (data > 45.0), np.nan, data)
    return data, sub["lat"].values.astype(np.float64), sub["lon"].values.astype(np.float64)


@dataclass(frozen=True)
class _Source:
    url: str
    path: Path
    label: str
    dataset: str = "oisst-avhrr-v02r01"
    ttl: int | None = None


def _sources(target_date: date, extent: MapExtent, cache: CacheManager) -> list[_Source]:
    """Prefer final NCEI data, then the preliminary file, then a regional ERDDAP slice."""
    base = f"{OISST_NCEI_BASE}/{target_date:%Y%m}/oisst-avhrr-v02r01.{target_date:%Y%m%d}"
    w, e, s, n = snap_bbox_outward(extent.west, extent.east, extent.south, extent.north)
    w360, e360 = w % 360.0, e % 360.0
    if w360 >= e360 or e - w >= 360.0:
        w360, e360 = 0.125, 359.875

    region = f"erddap_w{int(w360)}_e{int(e360)}_s{int(s)}_n{int(n)}"
    url = (
        f"{OISST_ERDDAP_BASE}?sst"
        f"[({target_date}T12:00:00Z):1:({target_date}T12:00:00Z)]"
        f"[(0.0):1:(0.0)][({s}):1:({n})][({w360}):1:({e360})]"
    )
    return [
        _Source(f"{base}.nc", cache.sst_daily_path(target_date), "NOAA OISST v2.1"),
        _Source(
            f"{base}_preliminary.nc", cache.sst_daily_path(target_date, "prelim"),
            "NOAA OISST v2.1 (prelim)", ttl=24 * 3600,
        ),
        _Source(url, cache.sst_daily_path(target_date, region), "NOAA OISST v2.1", "ncdcOisst21Agg (ERDDAP)"),
    ]


def fetch_oisst(
    target_date: date,
    extent: MapExtent,
    cache: CacheManager,
    use_cache: bool = True,
    progress_cb: ProgressCallback | None = None,
) -> OceanField:
    """Read a usable cached subset first. Validate downloads before replacing any cache entry."""
    sources = _sources(target_date, extent, cache)

    def read(source: _Source, path: Path, from_cache: bool) -> OceanField:
        with NETCDF_LOCK, xr.open_dataset(netcdf_input(path)) as ds:
            if "time" in ds.coords:
                times = ds["time"].values.reshape(-1)
                if len(times) != 1 or str(times[0])[:10] != target_date.isoformat():
                    raise ValueError(f"Unexpected OISST date for {target_date}.")
            data, lat, lon = _extract_oisst_subset(ds, extent)
        return OceanField(
            kind="sst", data=data, lat=lat, lon=lon, target_date=target_date,
            source_id="oisst_v21", source_label=source.label, dataset_id=source.dataset,
            units="°C", from_cache=from_cache,
        )

    data_errors = (OSError, ValueError, KeyError, IndexError, RuntimeError)
    if use_cache:
        for source in sources:
            if cache.is_fresh(source.path, source.ttl):
                try:
                    return read(source, source.path, from_cache=True)
                except data_errors as exc:
                    if progress_cb:
                        progress_cb(f"Skipping unreadable cache {source.path.name}: {exc}")

    errors = []
    with _http_client() as client:
        for source in sources:
            if progress_cb:
                progress_cb(f"Downloading {source.label} ({source.dataset}, {target_date})...")
            try:
                resp = client.get(source.url)
                resp.raise_for_status()
                with temporary_path(source.path) as tmp:
                    tmp.write_bytes(resp.content)
                    field = read(source, tmp, from_cache=False)
                    tmp.replace(source.path)
                    return field
            except (httpx.HTTPError, *data_errors) as exc:
                errors.append(f"{source.path.name}: {exc}")
    raise RuntimeError(f"NOAA OISST unavailable for {target_date}: " + " | ".join(errors))
