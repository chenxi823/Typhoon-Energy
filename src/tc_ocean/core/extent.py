"""Automatic map extent calculation, antimeridian handling, tick spacing, and legend avoidance."""

from __future__ import annotations

import math

import numpy as np

from tc_ocean.models import MapExtent, TrackPoint


def _snap_down(val: float, step: float) -> float:
    return math.floor(val / step) * step


def _snap_up(val: float, step: float) -> float:
    return math.ceil(val / step) * step


def track_lons_in_frame(points: list[TrackPoint], central_longitude: float) -> np.ndarray:
    raw = np.array([p.lon for p in points], dtype=np.float64)
    if central_longitude == 180.0:
        return np.mod(raw, 360.0)
    return ((raw + 180.0) % 360.0) - 180.0


def validate_manual_extent(manual_extent: tuple[float, float, float, float]) -> MapExtent:
    """Validate W/E/S/N and return one continuous interval in a supported longitude frame."""
    w, e, s, n = (float(x) for x in manual_extent)
    if not all(math.isfinite(value) for value in (w, e, s, n)):
        raise ValueError("Map extent coordinates must be finite.")
    if not (-90.0 <= s < n <= 90.0):
        raise ValueError("Invalid latitude extent: expected -90 <= south < north <= 90.")
    s, n = max(-85.0, s), min(85.0, n)
    if s >= n:
        raise ValueError("Latitude extent must overlap the supported range [-85, 85].")
    if not (-180.0 <= w <= 360.0 and -180.0 <= e <= 360.0):
        raise ValueError("Longitude bounds must be in [-180, 180] or [0, 360].")

    # Unwrap eastward across the dateline (150 to -140) or Greenwich (350 to 15).
    if e < w:
        e += 360.0
    if w >= 180.0 and e >= 360.0:
        w -= 360.0
        e -= 360.0
    if -180.0 <= w < e <= 180.0:
        return MapExtent(west=w, east=e, south=s, north=n, central_longitude=0.0)
    if 0.0 <= w < e <= 360.0:
        return MapExtent(west=w, east=e, south=s, north=n, central_longitude=180.0)
    raise ValueError("Longitude extent must have positive width and fit in [-180, 180] or [0, 360].")


def compute_auto_extent(
    points: list[TrackPoint],
    manual_extent: tuple[float, float, float, float] | None = None,
) -> MapExtent:
    """Compute a clean landscape MapExtent around a storm track, handling 180° dateline crossings."""
    if manual_extent is not None:
        return validate_manual_extent(manual_extent)

    if not points:
        raise ValueError("Cannot compute map extent from an empty track.")

    lons_180 = np.array([((p.lon + 180.0) % 360.0) - 180.0 for p in points], dtype=np.float64)
    lons_360 = np.mod(lons_180, 360.0)
    lats = np.array([p.lat for p in points], dtype=np.float64)
    if np.any(~np.isfinite(lons_180)) or np.any(~np.isfinite(lats)) or np.any(np.abs(lats) > 90):
        raise ValueError("Track coordinates must be finite with latitude in [-90, 90].")

    span_180 = float(np.max(lons_180) - np.min(lons_180))
    span_360 = float(np.max(lons_360) - np.min(lons_360))

    if span_360 + 1e-6 < span_180:
        central_lon = 180.0
        lons = lons_360
    else:
        central_lon = 0.0
        lons = lons_180

    raw_w, raw_e = float(np.min(lons)), float(np.max(lons))
    raw_s, raw_n = float(np.min(lats)), float(np.max(lats))
    raw_lon_span = max(1.0, raw_e - raw_w)
    raw_lat_span = max(1.0, raw_n - raw_s)

    lon_pad = max(4.0, 0.10 * raw_lon_span)
    lat_pad = max(3.0, 0.12 * raw_lat_span)

    w = _snap_down(raw_w - lon_pad, 2.0)
    e = _snap_up(raw_e + lon_pad, 2.0)
    s = _snap_down(raw_s - lat_pad, 1.0)
    n = _snap_up(raw_n + lat_pad, 1.0)

    # Enforce comfortable minimum visual frame
    min_lon_span = 24.0
    min_lat_span = 16.0
    if (e - w) < min_lon_span:
        extra = (min_lon_span - (e - w)) / 2.0
        w = _snap_down(w - extra, 2.0)
        e = _snap_up(e + extra, 2.0)
    if (n - s) < min_lat_span:
        extra = (min_lat_span - (n - s)) / 2.0
        s = _snap_down(s - extra, 1.0)
        n = _snap_up(n + extra, 1.0)

    # Gently balance aspect ratio toward ~1.45-1.65 (matching reference ~48°x31° look)
    lon_span = e - w
    lat_span = n - s
    aspect = lon_span / max(1.0, lat_span)
    if aspect < 1.32:
        target_lon = lat_span * 1.45
        delta = (target_lon - lon_span) / 2.0
        w = _snap_down(w - delta, 2.0)
        e = _snap_up(e + delta, 2.0)
    elif aspect > 1.90:
        target_lat = lon_span / 1.65
        delta = (target_lat - lat_span) / 2.0
        s = _snap_down(s - delta, 1.0)
        n = _snap_up(n + delta, 1.0)

    s = max(-75.0, s)
    n = min(75.0, n)
    if s >= n:
        raise ValueError("Track lies outside the automatic latitude range [-75, 75].")

    # Padding alone can cross the dateline. Move both bounds together to preserve width.
    if central_lon == 0.0 and w < -180.0 and e <= 0.0:
        w += 360.0
        e += 360.0
        central_lon = 180.0
    elif central_lon == 0.0 and e > 180.0 and w >= 0.0:
        central_lon = 180.0
    w = max(central_lon - 180.0, w)
    e = min(central_lon + 180.0, e)

    return MapExtent(west=w, east=e, south=s, north=n, central_longitude=central_lon)


def pick_tick_step(span: float) -> float:
    """Choose neat meteorological degree tick spacing matching reference aesthetics."""
    if span <= 16.0:
        return 4.0
    if span <= 26.0:
        return 5.0
    if span <= 54.0:
        return 8.0
    if span <= 85.0:
        return 10.0
    return 15.0


def build_grid_ticks(low: float, high: float, step: float) -> np.ndarray:
    """Return neatly spaced grid ticks strictly inside [low, high]."""
    first = math.ceil(low / step) * step
    ticks = np.arange(first, high + 1e-6, step, dtype=np.float64)
    return ticks[(ticks >= low - 1e-6) & (ticks <= high + 1e-6)]


def choose_legend_location(
    points: list[TrackPoint],
    extent: MapExtent,
    pref: str = "auto",
) -> str:
    """Choose the clearest corner for the legend box, strongly preferring 'upper right'."""
    valid_locs = ("upper right", "upper left", "lower right", "lower left")
    pref_clean = (pref or "auto").strip().lower()
    if pref_clean in valid_locs:
        return pref_clean

    lons = track_lons_in_frame(points, extent.central_longitude)
    lats = np.array([p.lat for p in points], dtype=np.float64)

    # Densify track segments for accurate collision testing
    if len(lons) > 1:
        xs: list[float] = []
        ys: list[float] = []
        for i in range(len(lons) - 1):
            t = np.linspace(0.0, 1.0, 6)
            xs.extend((lons[i] + t * (lons[i + 1] - lons[i])).tolist())
            ys.extend((lats[i] + t * (lats[i + 1] - lats[i])).tolist())
        nx = (np.array(xs) - extent.west) / max(1e-6, extent.lon_span)
        ny = (np.array(ys) - extent.south) / max(1e-6, extent.lat_span)
    else:
        nx = (lons - extent.west) / max(1e-6, extent.lon_span)
        ny = (lats - extent.south) / max(1e-6, extent.lat_span)

    # Approximate normalized bounding box of the legend card in each corner
    boxes: dict[str, tuple[float, float, float, float]] = {
        "upper right": (0.58, 0.99, 0.74, 0.99),
        "upper left": (0.01, 0.42, 0.74, 0.99),
        "lower right": (0.58, 0.99, 0.03, 0.28),
        "lower left": (0.01, 0.42, 0.03, 0.28),
    }
    # Slight priority bias preserving 'upper right' (reference image default) whenever clear
    priority_bias = {
        "upper right": 0.0,
        "upper left": 0.5,
        "lower right": 1.0,
        "lower left": 1.5,
    }

    best_loc = "upper right"
    best_score = float("inf")
    for loc, (x0, x1, y0, y1) in boxes.items():
        inside = np.sum((nx >= x0) & (nx <= x1) & (ny >= y0) & (ny <= y1))
        score = float(inside) * 10.0 + priority_bias[loc]
        if score < best_score:
            best_score = score
            best_loc = loc
    return best_loc
