"""Peak intensity determination, background date calculation, and ocean point sampling."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

import numpy as np
from scipy.interpolate import RegularGridInterpolator

from tc_ocean.models import OceanField, PeakInfo, PeakOceanStats, StormTrack, TrackPoint


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_peak_time(value: str | None) -> datetime | None:
    if not value or not value.strip():
        return None
    try:
        return _ensure_utc(datetime.fromisoformat(value.strip()))
    except (ValueError, OverflowError) as exc:
        raise ValueError("Invalid peak time. Use YYYY-MM-DDTHH:MM in UTC or include an offset.") from exc


def _interpolate_track_at_time(points: list[TrackPoint], target_time: datetime) -> TrackPoint:
    """Find exact or linearly interpolated track point at target_time (UTC)."""
    target_time = _ensure_utc(target_time)
    if not points[0].time <= target_time <= points[-1].time:
        raise ValueError(f"Peak time must be between {points[0].time} and {points[-1].time}.")
    if target_time == points[0].time:
        return points[0]
    if target_time == points[-1].time:
        return points[-1]

    for i in range(len(points) - 1):
        p0, p1 = points[i], points[i + 1]
        if p0.time == target_time:
            return p0
        if p0.time < target_time <= p1.time:
            if p1.time == target_time:
                return p1
            frac = (target_time - p0.time).total_seconds() / (p1.time - p0.time).total_seconds()
            lat = p0.lat + frac * (p1.lat - p0.lat)
            # Handle antimeridian interpolation smoothly
            dlon = ((p1.lon - p0.lon + 180.0) % 360.0) - 180.0
            lon = ((p0.lon + frac * dlon + 180.0) % 360.0) - 180.0
            vmax = (
                p0.vmax_kt + frac * (p1.vmax_kt - p0.vmax_kt)
                if (p0.vmax_kt is not None and p1.vmax_kt is not None)
                else (p0.vmax_kt if frac < 0.5 else p1.vmax_kt)
            )
            mslp = (
                p0.mslp_hpa + frac * (p1.mslp_hpa - p0.mslp_hpa)
                if (p0.mslp_hpa is not None and p1.mslp_hpa is not None)
                else (p0.mslp_hpa if frac < 0.5 else p1.mslp_hpa)
            )
            return TrackPoint(time=target_time, lat=lat, lon=lon, vmax_kt=vmax, mslp_hpa=mslp)
    return points[-1]


def determine_peak(
    track: StormTrack,
    lead_days: float = 2.0,
    peak_time_override: datetime | None = None,
    peak_wind_override: float | None = None,
) -> PeakInfo:
    """Determine tropical cyclone peak intensity fix and background ocean sampling date.

    Default tie-breaking rule:
      1. Maximum sustained wind speed (`vmax_kt`)
      2. Minimum sea-level pressure (`mslp_hpa`)
      3. Earliest UTC timestamp
    """
    if not track.points:
        raise ValueError("Cannot determine peak from an empty track.")

    is_overridden = peak_time_override is not None
    if peak_time_override is not None:
        peak_pt = _interpolate_track_at_time(track.points, peak_time_override)
    else:
        with_wind = [p for p in track.points if p.vmax_kt is not None]
        if with_wind:
            peak_pt = min(
                with_wind,
                key=lambda p: (
                    -(p.vmax_kt if p.vmax_kt is not None else -1.0),
                    p.mslp_hpa if p.mslp_hpa is not None else float("inf"),
                    p.time,
                ),
            )
        else:
            with_pres = [p for p in track.points if p.mslp_hpa is not None]
            if with_pres:
                peak_pt = min(with_pres, key=lambda p: (p.mslp_hpa, p.time))
            else:
                peak_pt = track.points[len(track.points) // 2]

    vmax = float(peak_wind_override) if peak_wind_override is not None else peak_pt.vmax_kt
    lead_hours = int(round(lead_days * 24.0))
    target_dt = peak_pt.time - timedelta(hours=lead_hours)

    return PeakInfo(
        time=peak_pt.time,
        lat=peak_pt.lat,
        lon=peak_pt.lon,
        vmax_kt=vmax,
        mslp_hpa=peak_pt.mslp_hpa,
        agency_label=track.candidate.agency_label,
        target_date=target_dt.date(),
        lead_hours=lead_hours,
        is_overridden=is_overridden,
    )


def sample_ocean_at_point(
    field: OceanField,
    lat: float,
    lon: float,
    central_longitude: float = 0.0,
    fallback_radius_deg: float = 0.75,
) -> tuple[float | None, str, str | None]:
    """Sample a 2D OceanField at (lat, lon) using bilinear interpolation with coast-mask guard."""
    if field.data.size == 0 or len(field.lat) < 2 or len(field.lon) < 2:
        return None, "missing", "Empty ocean grid."

    q_lon = (lon % 360.0) if central_longitude == 180.0 else (((lon + 180.0) % 360.0) - 180.0)

    interp = RegularGridInterpolator(
        (field.lat, field.lon),
        field.data,
        method="linear",
        bounds_error=False,
        fill_value=np.nan,
    )
    val = float(interp([[lat, q_lon]])[0])
    if np.isfinite(val):
        return val, "bilinear", None

    # Restrict the near-coast search to the small window that can intersect the radius.
    cos_lat = max(0.2, math.cos(math.radians(lat)))
    dlat = field.lat - lat
    dlon = np.abs(field.lon - q_lon)
    dlon = np.where(dlon > 180.0, 360.0 - dlon, dlon) * cos_lat
    rows = np.where(np.abs(dlat) <= fallback_radius_deg)[0]
    cols = np.where(dlon <= fallback_radius_deg)[0]
    if rows.size and cols.size:
        local = field.data[rows[:, None], cols]
        dist = np.hypot(dlat[rows, None], dlon[cols])
        dist[~np.isfinite(local)] = np.inf
        min_idx = int(np.argmin(dist))
        min_dist = float(dist.flat[min_idx])
        if math.isfinite(min_dist) and min_dist <= fallback_radius_deg:
            return (
                float(local.flat[min_idx]),
                "nearest_ocean",
                f"Peak near land mask; sampled nearest valid ocean cell ({min_dist:.2f}° away).",
            )

    return None, "missing", f"No valid ocean cell within {fallback_radius_deg:.2f}° of peak."


def sample_peak_ocean_stats(
    sst_field: OceanField,
    ohc_field: OceanField,
    peak: PeakInfo,
    central_longitude: float = 0.0,
) -> PeakOceanStats:
    """Compute unified peak SST (°C) and OHC (kJ/cm²) readouts shared by both panels."""
    sst_val, sst_method, sst_note = sample_ocean_at_point(
        sst_field, peak.lat, peak.lon, central_longitude=central_longitude
    )
    ohc_val, ohc_method, ohc_note = sample_ocean_at_point(
        ohc_field, peak.lat, peak.lon, central_longitude=central_longitude
    )
    return PeakOceanStats(
        sst_c=sst_val,
        ohc_kj_cm2=ohc_val,
        sst_method=sst_method,
        ohc_method=ohc_method,
        sst_note=sst_note,
        ohc_note=ohc_note,
    )


def format_lat_lon(lat: float, lon: float) -> str:
    """Format coordinates as e.g. '17.40°N, 131.40°E'."""
    lat_hemi = "N" if lat >= 0 else "S"
    lon_norm = ((lon + 180.0) % 360.0) - 180.0
    if lon_norm == -180.0 and lon > 0:
        lon_norm = 180.0
    lon_hemi = "E" if lon_norm >= 0 else "W"
    return f"{abs(lat):.2f}°{lat_hemi}, {abs(lon_norm):.2f}°{lon_hemi}"
