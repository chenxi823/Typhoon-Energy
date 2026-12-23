"""Unit tests for peak tie-breaking, bilinear sampling, antimeridian extent, and legend placement."""

from __future__ import annotations

from datetime import date, datetime, timezone

import numpy as np
import pytest

from tc_ocean.core.analysis import determine_peak, format_lat_lon, sample_ocean_at_point
from tc_ocean.core.extent import (
    choose_legend_location,
    compute_auto_extent,
    pick_tick_step,
    track_lons_in_frame,
    validate_manual_extent,
)
from tc_ocean.models import OceanField, StormCandidate, StormTrack, TrackPoint


def _make_track(points: list[TrackPoint]) -> StormTrack:
    cand = StormCandidate(
        storm_id="WP012026",
        name="TEST",
        year=2026,
        basin="WP",
        source="atcf",
        source_label="JTWC provisional B-deck",
        agency_label="Official",
    )
    return StormTrack(candidate=cand, points=points)


def test_determine_peak_tie_breaks_by_pressure_then_earliest() -> None:
    pts = [
        TrackPoint(datetime(2026, 10, 19, 18, tzinfo=timezone.utc), 16.0, 134.0, 150.0, 910.0),
        TrackPoint(datetime(2026, 10, 20, 0, tzinfo=timezone.utc), 17.0, 132.5, 160.0, 900.0),
        TrackPoint(datetime(2026, 10, 20, 6, tzinfo=timezone.utc), 17.4, 131.4, 160.0, 895.0),
        TrackPoint(datetime(2026, 10, 20, 12, tzinfo=timezone.utc), 18.0, 130.5, 160.0, 895.0),
    ]
    peak = determine_peak(_make_track(pts), lead_days=2.0)
    # 160 kt tied across 3 points -> 895 hPa beats 900 hPa -> 06Z beats 12Z
    assert peak.time == datetime(2026, 10, 20, 6, tzinfo=timezone.utc)
    assert peak.lat == pytest.approx(17.4)
    assert peak.lon == pytest.approx(131.4)
    assert peak.target_date == date(2026, 10, 18)
    assert peak.lead_hours == 48


def test_missing_wind_and_explicit_peak_time_across_dateline() -> None:
    track = _make_track([
        TrackPoint(datetime(2024, 9, 4, 0, tzinfo=timezone.utc), 14.0, 179.0, None, 984.0),
        TrackPoint(datetime(2024, 9, 4, 6, tzinfo=timezone.utc), 16.0, -179.0, None, 960.0),
    ])
    peak = determine_peak(track)
    assert peak.vmax_kt is None and peak.mslp_hpa == 960
    peak = determine_peak(
        track, peak_time_override=datetime.fromisoformat("2024-09-04T11:00+08:00"), peak_wind_override=75
    )
    assert peak.vmax_kt == 75 and peak.time.hour == 3 and abs(peak.lon) == 180
    with pytest.raises(ValueError, match="Peak time"):
        determine_peak(track, peak_time_override=datetime(2024, 9, 5))


def test_sample_ocean_bilinear_and_coast_fallback() -> None:
    lats = np.array([16.0, 17.0, 18.0])
    lons = np.array([130.0, 131.0, 132.0])
    data = np.array(
        [
            [28.0, 29.0, 30.0],
            [29.0, 30.0, 31.0],
            [30.0, 31.0, np.nan],
        ]
    )
    field = OceanField(
        kind="sst",
        data=data,
        lat=lats,
        lon=lons,
        target_date=date(2026, 10, 18),
        source_id="oisst_v21",
        source_label="NOAA OISST v2.1",
        dataset_id="test",
        units="°C",
    )

    val, method, note = sample_ocean_at_point(field, 16.5, 130.5)
    assert method == "bilinear"
    assert note is None
    assert val == pytest.approx(29.0)

    # Near NaN corner (17.9, 131.9): bilinear hits NaN -> nearest valid cell fallback
    val2, method2, note2 = sample_ocean_at_point(field, 17.9, 131.9, fallback_radius_deg=1.5)
    assert method2 == "nearest_ocean"
    assert note2 is not None
    assert val2 == pytest.approx(31.0)


def test_auto_extent_antimeridian_and_legend_avoidance() -> None:
    pts_dateline = [
        TrackPoint(datetime(2025, 2, 10, 0, tzinfo=timezone.utc), -14.0, 172.0, 60.0),
        TrackPoint(datetime(2025, 2, 12, 0, tzinfo=timezone.utc), -17.0, -176.0, 110.0),
        TrackPoint(datetime(2025, 2, 14, 0, tzinfo=timezone.utc), -22.0, -168.0, 90.0),
    ]
    ext = compute_auto_extent(pts_dateline)
    assert ext.central_longitude == 180.0
    assert ext.west < 172.0
    assert ext.east > 192.0  # -168°E == 192°E in [0, 360]

    # Put a track directly through upper-right corner -> legend should move away from upper right
    pts_ur = [
        TrackPoint(datetime(2026, 10, 1, 0, tzinfo=timezone.utc), 10.0, 125.0, 40.0),
        TrackPoint(datetime(2026, 10, 5, 0, tzinfo=timezone.utc), 30.0, 155.0, 120.0),
    ]
    ext_wp = compute_auto_extent(pts_ur, manual_extent=(120.0, 160.0, 5.0, 35.0))
    loc = choose_legend_location(pts_ur, ext_wp, pref="auto")
    assert loc != "upper right"
    assert pick_tick_step(48.0) == 8.0
    assert format_lat_lon(17.4, 131.4) == "17.40°N, 131.40°E"
    assert format_lat_lon(-16.5, -175.2) == "16.50°S, 175.20°W"


@pytest.mark.parametrize("lons", [(-179.0, -176.0), (172.0, 178.0), (172.0, -176.0)])
def test_auto_extent_keeps_both_bounds_in_dateline_frame(lons) -> None:
    points = [TrackPoint(datetime(2025, 1, 1, tzinfo=timezone.utc), 10, lon) for lon in lons]
    extent = compute_auto_extent(points)
    assert extent.central_longitude == 180.0
    assert 0.0 <= extent.west < 180.0 < extent.east <= 360.0
    assert 24 <= extent.lon_span <= 30
    for lon in track_lons_in_frame(points, extent.central_longitude):
        assert extent.west < lon < extent.east


@pytest.mark.parametrize(
    "bounds, expected",
    [
        ((150, -140), (150, 220, 180)),
        ((150, 220), (150, 220, 180)),
        ((350, 15), (-10, 15, 0)),
        ((350, 0), (-10, 0, 0)),
        ((-10, 15), (-10, 15, 0)),
        ((-180, 180), (-180, 180, 0)),
        ((0, 360), (0, 360, 180)),
    ],
)
def test_manual_extent_normalizes_crossings(bounds, expected) -> None:
    manual = (*bounds, -10, 30)
    extent = validate_manual_extent(manual)
    assert (extent.west, extent.east, extent.central_longitude) == expected
    assert compute_auto_extent([], manual_extent=manual) == extent


@pytest.mark.parametrize(
    "manual",
    [
        (120, 120, -10, 30),
        (-180, 200, -10, 30),
        (120, 170, 30, 30),
        (120, 170, -95, 30),
        (120, 170, 86, 89),
        (120, float("inf"), -10, 30),
        (120, 170, float("nan"), 30),
    ],
)
def test_invalid_manual_extent_is_rejected(manual) -> None:
    with pytest.raises(ValueError):
        compute_auto_extent([], manual_extent=manual)


def test_near_coast_search_respects_radius_and_periodic_longitudes() -> None:
    field = OceanField(
        kind="sst",
        data=np.array([[np.nan, 28.0], [np.nan, np.nan]]),
        lat=np.array([60.0, 61.0]),
        lon=np.array([178.0, 179.0]),
        target_date=date(2026, 10, 18),
        source_id="test",
        source_label="test",
        dataset_id="test",
        units="°C",
    )
    # At 60°N the nearest cell is 1.2° in longitude but only 0.6° in angular distance.
    assert sample_ocean_at_point(field, 60.0, -179.8)[:2] == (28.0, "nearest_ocean")
    assert sample_ocean_at_point(field, 60.0, -179.8, fallback_radius_deg=0.5)[:2] == (None, "missing")
    assert sample_ocean_at_point(field, 61.0, 178.0, fallback_radius_deg=1.0)[:2] == (None, "missing")
    field.data[:] = np.nan
    assert sample_ocean_at_point(field, 60.0, 179.0)[:2] == (None, "missing")
