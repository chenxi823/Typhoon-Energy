"""Core strongly-typed data structures for tc-ocean."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Literal

import numpy as np


LayoutMode = Literal["vertical", "side-by-side", "separate", "all"]
Language = Literal["en", "zh"]
OhcSourcePref = Literal["auto", "glo12", "noaa"]
TrackSourceKind = Literal["atcf", "ibtracs", "local"]


BASIN_ALIASES: dict[str, str] = {
    "WP": "WP",
    "WNP": "WP",
    "NW": "WP",
    "AL": "NA",
    "NA": "NA",
    "NATL": "NA",
    "EP": "EP",
    "ENP": "EP",
    "CP": "CP",
    "NI": "NI",
    "IO": "NI",
    "NIO": "NI",
    "SI": "SI",
    "SIO": "SI",
    "SP": "SP",
    "SWP": "SP",
    "SH": "SH",
    "SA": "SA",
}


def normalize_basin(code: str | None) -> str:
    if not code:
        return ""
    cleaned = code.strip().upper()
    return BASIN_ALIASES.get(cleaned, cleaned)


def normalize_agency(agency: str) -> str:
    """Use the same intensity provider for search, track loading and labels."""
    key = agency.strip().lower()
    if key in ("usa", "official", "jtwc", "nhc"):
        return "usa"
    if key in ("jma", "tokyo"):
        return "jma"
    if key in ("cma", "sti"):
        return "cma"
    if key == "wmo":
        return key
    raise ValueError(f"Unknown agency '{agency}'. Choose usa, jma, cma, or wmo.")


@dataclass
class TrackPoint:
    time: datetime  # Always UTC-aware
    lat: float
    lon: float  # Canonical [-180, 180]
    vmax_kt: float | None = None
    mslp_hpa: float | None = None
    status: str | None = None


@dataclass
class StormCandidate:
    storm_id: str  # e.g. WP232026 or IBTrACS SID 2024245N14123
    name: str
    year: int
    basin: str
    source: TrackSourceKind
    source_label: str  # e.g. "JTWC provisional B-deck" or "IBTrACS v04r01 (JTWC)"
    agency_label: str  # e.g. "Official" or "JTWC" or "JMA"
    max_wind_kt: float | None = None
    min_pressure_hpa: float | None = None
    start_time: datetime | None = None
    end_time: datetime | None = None
    atcf_url: str | None = None
    ibtracs_sid: str | None = None
    local_path: str | None = None


@dataclass
class StormTrack:
    candidate: StormCandidate
    points: list[TrackPoint]


@dataclass
class PeakInfo:
    time: datetime  # UTC-aware
    lat: float
    lon: float  # Canonical [-180, 180]
    vmax_kt: float | None
    mslp_hpa: float | None
    agency_label: str
    target_date: date
    lead_hours: int
    is_overridden: bool = False


@dataclass
class MapExtent:
    """Map bounding box in continuous coordinates compatible with central_longitude.

    When central_longitude == 0.0: west/east are in [-180, 180] (west < east).
    When central_longitude == 180.0: west/east are in [0, 360] (west < east),
    cleanly representing regions crossing the antimeridian (e.g. 150 to 210).
    """

    west: float
    east: float
    south: float
    north: float
    central_longitude: float = 0.0

    @property
    def lon_span(self) -> float:
        return self.east - self.west

    @property
    def lat_span(self) -> float:
        return self.north - self.south


@dataclass
class OceanField:
    kind: Literal["sst", "ohc"]
    data: np.ndarray  # 2D float64 (n_lat, n_lon), NaN for land/missing
    lat: np.ndarray  # 1D ascending
    lon: np.ndarray  # 1D ascending in [-180, 180] or [0, 360] matching extent
    target_date: date
    source_id: str  # e.g. "oisst_v21", "cmems_glo12", "noaa_aoml_tchp"
    source_label: str  # e.g. "NOAA OISST v2.1", "Copernicus Marine GLO12", "NOAA AOML TCHP"
    dataset_id: str
    units: str
    is_fallback: bool = False
    fallback_reason: str | None = None
    from_cache: bool = False


@dataclass
class PeakOceanStats:
    sst_c: float | None
    ohc_kj_cm2: float | None
    sst_method: str = "bilinear"
    ohc_method: str = "bilinear"
    sst_note: str | None = None
    ohc_note: str | None = None


@dataclass
class RenderOptions:
    layout: LayoutMode = "vertical"
    lang: Language = "en"
    lead_days: float = 2.0
    ohc_source: OhcSourcePref = "auto"
    agency: str = "usa"
    extent: tuple[float, float, float, float] | None = None  # (W, E, S, N)
    legend_loc: str = "auto"
    watermark: str | None = None
    reanalysis: str | None = None
    peak_time: datetime | None = None
    peak_wind_kt: float | None = None
    dpi: int = 300
    use_cache: bool = True
    output_dir: Path | None = None
    filename_prefix: str | None = None
    filename_suffix: str | None = None

    def __post_init__(self) -> None:
        self.agency = normalize_agency(self.agency)
        for part in (self.filename_prefix, self.filename_suffix):
            if part and any(char in part for char in ("/", "\\", ":", "\0")):
                raise ValueError("Use a filename without directories. Set the output directory separately.")
        if not math.isfinite(self.lead_days) or self.lead_days < 0:
            raise ValueError("lead_days must be a finite non-negative number.")
        if self.peak_wind_kt is not None and (not math.isfinite(self.peak_wind_kt) or self.peak_wind_kt < 0):
            raise ValueError("peak_wind_kt must be a finite non-negative number.")


@dataclass
class RenderResult:
    storm: StormCandidate
    peak: PeakInfo
    stats: PeakOceanStats
    extent: MapExtent
    sst_source_label: str
    ohc_source_label: str
    ohc_fallback_reason: str | None
    sst_from_cache: bool
    ohc_from_cache: bool
    output_files: list[Path] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
