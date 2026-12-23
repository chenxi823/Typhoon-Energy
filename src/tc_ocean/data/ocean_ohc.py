"""Ocean Heat Content (OHC / TCHP) fetcher & integrator.

Primary source: Copernicus Marine GLO12 (1/12° daily 3D potential temperature `thetao`)
with automatic dataset routing across ANFC (2022+), MYINT (interim), and MY (GLORYS12V1 1993+).
Automatic no-login fallback: NOAA AOML CoastWatch ERDDAP `aomlTCHP` (0.25° daily TCHP).
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Callable

import httpx
import numpy as np
import xarray as xr

from tc_ocean.config import AppSettings, DEFAULT_USER_AGENT
from tc_ocean.data.cache import NETCDF_LOCK, CacheManager, netcdf_input, snap_bbox_outward, temporary_path
from tc_ocean.models import MapExtent, OceanField, OhcSourcePref

ProgressCallback = Callable[[str], None]

# Standard oceanographic constants for tropical cyclone OHC (Leipper & Volgenau 1972)
RHO0_KG_M3 = 1026.0
CP_J_KG_K = 4178.0
T_REF_C = 26.0
J_PER_M2_TO_KJ_PER_CM2 = 1e-7
MAX_INTEGRATION_DEPTH_M = 400.0

CMEMS_ANFC_DATASET = "cmems_mod_glo_phy-thetao_anfc_0.083deg_P1D-m"
CMEMS_MYINT_DATASET = "cmems_mod_glo_phy_myint_0.083deg_P1D-m"
CMEMS_MY_DATASET = "cmems_mod_glo_phy_my_0.083deg_P1D-m"
CMEMS_ANFC_START = date(2022, 6, 18)

NOAA_AOML_ERDDAP_BASE = "https://cwcgom.aoml.noaa.gov/erddap/griddap/aomlTCHP.nc"


def _http_client() -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(connect=20.0, read=120.0, write=30.0, pool=15.0),
        headers={"User-Agent": DEFAULT_USER_AGENT},
        follow_redirects=True,
    )


def compute_ohc_from_thetao(
    thetao: np.ndarray,
    depths_m: np.ndarray,
    t_ref: float = T_REF_C,
    rho0: float = RHO0_KG_M3,
    cp: float = CP_J_KG_K,
) -> np.ndarray:
    """Compute Ocean Heat Content (kJ/cm²) above `t_ref` from 3D temperature `thetao(z, lat, lon)`.

    Uses exact piecewise-linear vertical integration with sub-layer interpolation of the
    first downward 26 °C isotherm (D26), extending the shallowest level to z = 0 m.

    Returns a 2D float64 array (lat, lon):
      - NaN where surface water is NaN (land / missing)
      - 0.0 where ocean surface temperature <= t_ref
      - Positive kJ/cm² where ocean surface temperature > t_ref
    """
    temp = np.asarray(thetao)
    z = np.asarray(depths_m, dtype=np.float64)
    if temp.ndim != 3:
        raise ValueError(f"Expected 3D array (depth, lat, lon), got shape {temp.shape}")
    if z.ndim != 1 or z.size == 0 or z.size != temp.shape[0]:
        raise ValueError(f"Expected a nonempty depth vector matching thetao depth axis {temp.shape[0]}")
    if np.any(~np.isfinite(z)) or np.any(z < 0.0):
        raise ValueError("Depths must be finite and nonnegative.")

    if z[0] > z[-1]:
        z = z[::-1]
        temp = temp[::-1]
    if np.any(z[1:] <= z[:-1]):
        raise ValueError("Depths must be strictly increasing or strictly decreasing.")

    # Convert only the current layer to float64. Account for the constant-temperature
    # skin above the shallowest level without copying the entire 3D temperature field.
    a = np.asarray(temp[0], dtype=np.float64) - t_ref
    land_mask = ~np.isfinite(a)
    active = (~land_mask) & (a > 0.0)
    integral = np.zeros(a.shape, dtype=np.float64)
    if z[0] > 0.0:
        integral[active] = a[active] * z[0]

    for k in range(1, z.size):
        if not np.any(active):
            break
        dz = z[k] - z[k - 1]
        b = np.asarray(temp[k], dtype=np.float64) - t_ref
        valid = active & np.isfinite(b)
        both_warm = valid & (b > 0.0)
        integral += np.where(both_warm, 0.5 * (a + b) * dz, 0.0)

        # Integrate the triangle above D26 only for cells that cross in this layer.
        crossing = valid & (b <= 0.0)
        if np.any(crossing):
            top = a[crossing]
            frac = top / (top - b[crossing])
            integral[crossing] += 0.5 * top * (frac * dz)

        # Stop integrating once seafloor (NaN) or D26 crossing is reached
        active = both_warm
        a = b

    integral *= rho0 * cp * J_PER_M2_TO_KJ_PER_CM2
    integral[land_mask] = np.nan
    return integral


def _cmems_candidate_datasets(target_date: date) -> list[str]:
    if target_date >= CMEMS_ANFC_START:
        return [CMEMS_ANFC_DATASET, CMEMS_MYINT_DATASET, CMEMS_MY_DATASET]
    return [CMEMS_MY_DATASET, CMEMS_MYINT_DATASET]


def _lon_segments_for_180(west: float, east: float, central_longitude: float) -> list[tuple[float, float]]:
    """Convert extent longitude range into one or two [-180, 180] segments for CMEMS / ERDDAP."""
    if central_longitude == 0.0:
        return [(max(-180.0, west), min(180.0, east))]

    # central_longitude == 180.0 => west, east in [0, 360]
    if east <= 180.0:
        return [(west, east)]
    if west >= 180.0:
        return [(west - 360.0, east - 360.0)]
    # Spans antimeridian: split into [west, 180] and [-180, east - 360]
    return [(west, 180.0), (-180.0, east - 360.0)]


def _save_ohc_cache(
    path: Path,
    ohc: np.ndarray,
    lat: np.ndarray,
    lon: np.ndarray,
    attrs: dict[str, str],
) -> None:
    ds = xr.Dataset(
        data_vars={"ohc": (("lat", "lon"), ohc.astype(np.float32))},
        coords={"lat": lat.astype(np.float64), "lon": lon.astype(np.float64)},
        attrs=attrs,
    )
    with temporary_path(path) as tmp, NETCDF_LOCK:
        # h5netcdf accepts Unicode Windows filenames, including the cache root.
        ds.to_netcdf(tmp, engine="h5netcdf")
        tmp.replace(path)


def _load_ohc_cache(
    path: Path,
    extent: MapExtent,
    target_date: date,
    source_id: str,
    default_label: str,
    is_fallback: bool = False,
    fallback_reason: str | None = None,
) -> OceanField:
    with NETCDF_LOCK, xr.open_dataset(netcdf_input(path)) as ds:
        if ds.attrs.get("target_date", target_date.isoformat()) != target_date.isoformat():
            raise ValueError(f"Wrong OHC date in {path.name}")
        da = ds["ohc"].transpose("lat", "lon").sortby(["lat", "lon"])
        pad = 2.0
        sub = da.sel(
            lat=slice(extent.south - pad, extent.north + pad),
            lon=slice(extent.west - pad, extent.east + pad),
        )
        if sub.lat.size < 2 or sub.lon.size < 2:
            raise ValueError(f"Empty OHC subset in {path.name}")
        data = sub.values.astype(np.float64)
        lat = sub["lat"].values.astype(np.float64)
        lon = sub["lon"].values.astype(np.float64)
        label = str(ds.attrs.get("source_label", default_label))
        dataset_id = str(ds.attrs.get("dataset_id", source_id))

    return OceanField(
        kind="ohc",
        data=data,
        lat=lat,
        lon=lon,
        target_date=target_date,
        source_id=source_id,
        source_label=label,
        dataset_id=dataset_id,
        units="kJ/cm²",
        is_fallback=is_fallback,
        fallback_reason=fallback_reason,
        from_cache=True,
    )


def _cached_ohc(
    cache: CacheManager,
    source_id: str,
    label: str,
    target_date: date,
    extent: MapExtent,
    progress_cb: ProgressCallback | None,
    fallback_reason: str | None = None,
) -> OceanField | None:
    path = cache.find_covering_ohc_slice(
        source_id, target_date, extent.west, extent.east, extent.south, extent.north,
        central_longitude=extent.central_longitude,
    )
    if path is None:
        return None
    try:
        return _load_ohc_cache(
            path, extent, target_date, source_id, label,
            is_fallback=fallback_reason is not None,
            fallback_reason=fallback_reason,
        )
    except (OSError, ValueError, KeyError, IndexError, RuntimeError) as exc:
        if progress_cb:
            progress_cb(f"Skipping unreadable cache {path.name}: {exc}")
        return None


def _daily_layer(da: xr.DataArray, target_date: date) -> xr.DataArray:
    """An ERDDAP time interval may include the next day's nearest observation."""
    if "time" not in da.dims:
        return da
    if "time" in da.coords:
        for index, time in enumerate(da["time"].values):
            if str(time)[:10] == target_date.isoformat():
                return da.isel(time=index)
        raise ValueError(f"No OHC observations for {target_date}.")
    return da.isel(time=0)


def _fetch_cmems_glo12_ohc(
    target_date: date,
    extent: MapExtent,
    settings: AppSettings,
    cache: CacheManager,
    use_cache: bool = True,
    progress_cb: ProgressCallback | None = None,
) -> OceanField:
    """Fetch 3D thetao from Copernicus Marine GLO12 and integrate OHC above 26 °C."""
    if use_cache:
        existing = _cached_ohc(
            cache, "cmems_glo12", "Copernicus Marine GLO12", target_date, extent, progress_cb
        )
        if existing is not None:
            return existing

    username, password, cred_source = settings.get_cmems_credentials()
    if cred_source == "none":
        raise PermissionError(
            "Copernicus Marine credentials not configured "
            "(run `tc-ocean setup-cmems` or set COPERNICUSMARINE_SERVICE_USERNAME / PASSWORD)."
        )

    import copernicusmarine

    sw, se, ss, sn = snap_bbox_outward(extent.west, extent.east, extent.south, extent.north)
    lon_segments = _lon_segments_for_180(sw, se, extent.central_longitude)
    iso_day = target_date.isoformat()

    last_err: Exception | None = None
    for dataset_id in _cmems_candidate_datasets(target_date):
        if progress_cb:
            progress_cb(f"Fetching Copernicus Marine GLO12 ({dataset_id}, {iso_day})...")
        try:
            ohc_parts: list[xr.DataArray] = []
            for seg_w, seg_e in lon_segments:
                kwargs: dict = {
                    "dataset_id": dataset_id,
                    "variables": ["thetao"],
                    "minimum_longitude": float(seg_w),
                    "maximum_longitude": float(seg_e),
                    "minimum_latitude": float(ss),
                    "maximum_latitude": float(sn),
                    "minimum_depth": 0.0,
                    "maximum_depth": MAX_INTEGRATION_DEPTH_M,
                    "start_datetime": f"{iso_day}T00:00:00",
                    "end_datetime": f"{iso_day}T23:59:59",
                }
                if username and password:
                    kwargs["username"] = username
                    kwargs["password"] = password

                ds = copernicusmarine.open_dataset(**kwargs)
                try:
                    da = _daily_layer(ds["thetao"], target_date).load()
                finally:
                    ds.close()

                depth_dim = "depth" if "depth" in da.dims else "elevation"
                lat_dim = "latitude" if "latitude" in da.dims else "lat"
                lon_dim = "longitude" if "longitude" in da.dims else "lon"
                da = da.transpose(depth_dim, lat_dim, lon_dim)

                depths = np.abs(da[depth_dim].values.astype(np.float64))
                ohc_2d = compute_ohc_from_thetao(da.values, depths)

                seg_lons = da[lon_dim].values.astype(np.float64)
                if extent.central_longitude == 180.0:
                    seg_lons = np.mod(seg_lons, 360.0)
                seg_lats = da[lat_dim].values.astype(np.float64)

                part = xr.DataArray(
                    ohc_2d,
                    dims=("lat", "lon"),
                    coords={"lat": seg_lats, "lon": seg_lons},
                )
                ohc_parts.append(part)

            combined = (
                xr.concat(ohc_parts, dim="lon") if len(ohc_parts) > 1 else ohc_parts[0]
            ).sortby(["lat", "lon"])
            # Deduplicate any shared 180° meridian point after concatenation
            _, unique_idx = np.unique(combined["lon"].values, return_index=True)
            combined = combined.isel(lon=unique_idx)

            cache_path = cache.ohc_slice_path(
                "cmems_glo12",
                target_date,
                sw,
                se,
                ss,
                sn,
                central_longitude=extent.central_longitude,
            )
            _save_ohc_cache(
                cache_path,
                combined.values,
                combined["lat"].values,
                combined["lon"].values,
                attrs={
                    "source_label": "Copernicus Marine GLO12",
                    "dataset_id": dataset_id,
                    "target_date": iso_day,
                },
            )

            pad = 2.0
            sub = combined.sel(
                lat=slice(extent.south - pad, extent.north + pad),
                lon=slice(extent.west - pad, extent.east + pad),
            )
            return OceanField(
                kind="ohc",
                data=sub.values.astype(np.float64),
                lat=sub["lat"].values.astype(np.float64),
                lon=sub["lon"].values.astype(np.float64),
                target_date=target_date,
                source_id="cmems_glo12",
                source_label="Copernicus Marine GLO12",
                dataset_id=dataset_id,
                units="kJ/cm²",
                is_fallback=False,
                from_cache=False,
            )
        except Exception as exc:
            last_err = exc
            continue

    raise RuntimeError(f"Copernicus Marine GLO12 fetch failed for {iso_day}: {last_err}")


def _fetch_noaa_aoml_ohc(
    target_date: date,
    extent: MapExtent,
    cache: CacheManager,
    use_cache: bool = True,
    fallback_reason: str | None = None,
    progress_cb: ProgressCallback | None = None,
) -> OceanField:
    """No-login OHC fallback via NOAA AOML CoastWatch ERDDAP `aomlTCHP` (0.25° daily)."""
    if use_cache:
        existing = _cached_ohc(
            cache, "noaa_aoml_tchp", "NOAA AOML TCHP", target_date, extent, progress_cb, fallback_reason
        )
        if existing is not None:
            return existing

    sw, se, ss, sn = snap_bbox_outward(extent.west, extent.east, extent.south, extent.north)
    lon_segments = _lon_segments_for_180(sw, se, extent.central_longitude)
    iso_day = target_date.isoformat()

    if progress_cb:
        progress_cb(f"Fetching NOAA AOML TCHP via ERDDAP ({iso_day})...")

    parts: list[xr.DataArray] = []
    with _http_client() as client:
        for seg_w, seg_e in lon_segments:
            url = (
                f"{NOAA_AOML_ERDDAP_BASE}?Tropical_Cyclone_Heat_Potential"
                f"[({iso_day}T00:00:00Z):1:({iso_day}T23:59:59Z)]"
                f"[({ss}):1:({sn})]"
                f"[({seg_w}):1:({seg_e})]"
            )
            resp = client.get(url)
            if resp.status_code != 200:
                raise RuntimeError(
                    f"NOAA AOML ERDDAP `aomlTCHP` returned HTTP {resp.status_code} for {iso_day} "
                    f"(note: `aomlTCHP` covers 2022-present; older dates require Copernicus Marine GLO12)."
                )

            with temporary_path(cache.ohc_dir / "aoml.nc") as tmp_nc:
                tmp_nc.write_bytes(resp.content)
                with NETCDF_LOCK, xr.open_dataset(netcdf_input(tmp_nc)) as ds:
                    da = _daily_layer(ds["Tropical_Cyclone_Heat_Potential"], target_date).load()

            lat_dim = "latitude" if "latitude" in da.dims else "lat"
            lon_dim = "longitude" if "longitude" in da.dims else "lon"
            da = da.rename({lat_dim: "lat", lon_dim: "lon"}).transpose("lat", "lon")
            vals = da.values.astype(np.float64)
            vals = np.where((vals < -1.0) | (vals > 500.0), np.nan, vals)
            vals = np.where(vals < 0.0, 0.0, vals)

            seg_lons = da["lon"].values.astype(np.float64)
            if extent.central_longitude == 180.0:
                seg_lons = np.mod(seg_lons, 360.0)
            parts.append(
                xr.DataArray(
                    vals,
                    dims=("lat", "lon"),
                    coords={"lat": da["lat"].values.astype(np.float64), "lon": seg_lons},
                )
            )

    combined = (xr.concat(parts, dim="lon") if len(parts) > 1 else parts[0]).sortby(["lat", "lon"])
    _, unique_idx = np.unique(combined["lon"].values, return_index=True)
    combined = combined.isel(lon=unique_idx)

    cache_path = cache.ohc_slice_path(
        "noaa_aoml_tchp",
        target_date,
        sw,
        se,
        ss,
        sn,
        central_longitude=extent.central_longitude,
    )
    _save_ohc_cache(
        cache_path,
        combined.values,
        combined["lat"].values,
        combined["lon"].values,
        attrs={
            "source_label": "NOAA AOML TCHP",
            "dataset_id": "aomlTCHP",
            "target_date": iso_day,
        },
    )

    pad = 2.0
    sub = combined.sel(
        lat=slice(extent.south - pad, extent.north + pad),
        lon=slice(extent.west - pad, extent.east + pad),
    )
    return OceanField(
        kind="ohc",
        data=sub.values.astype(np.float64),
        lat=sub["lat"].values.astype(np.float64),
        lon=sub["lon"].values.astype(np.float64),
        target_date=target_date,
        source_id="noaa_aoml_tchp",
        source_label="NOAA AOML TCHP",
        dataset_id="aomlTCHP",
        units="kJ/cm²",
        is_fallback=fallback_reason is not None,
        fallback_reason=fallback_reason,
        from_cache=False,
    )


def fetch_ohc(
    target_date: date,
    extent: MapExtent,
    settings: AppSettings,
    cache: CacheManager,
    source_pref: OhcSourcePref = "auto",
    use_cache: bool = True,
    progress_cb: ProgressCallback | None = None,
) -> OceanField:
    """Fetch Ocean Heat Content (kJ/cm²) with GLO12 primary and NOAA AOML TCHP fallback."""
    if source_pref == "noaa":
        return _fetch_noaa_aoml_ohc(
            target_date, extent, cache, use_cache=use_cache, progress_cb=progress_cb
        )

    if source_pref == "glo12":
        return _fetch_cmems_glo12_ohc(
            target_date, extent, settings, cache, use_cache=use_cache, progress_cb=progress_cb
        )

    # source_pref == "auto": try CMEMS GLO12 first, fall back cleanly to NOAA AOML TCHP
    try:
        return _fetch_cmems_glo12_ohc(
            target_date, extent, settings, cache, use_cache=use_cache, progress_cb=progress_cb
        )
    except Exception as exc:
        reason = str(exc)
        if progress_cb:
            progress_cb(f"CMEMS GLO12 unavailable ({reason}); falling back to NOAA AOML TCHP...")
        return _fetch_noaa_aoml_ohc(
            target_date,
            extent,
            cache,
            use_cache=use_cache,
            fallback_reason=reason,
            progress_cb=progress_cb,
        )
