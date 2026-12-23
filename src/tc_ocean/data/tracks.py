"""Multi-source tropical cyclone track search & parsing (ATCF B-deck, IBTrACS v04r01 + SQLite index, local)."""

from __future__ import annotations

import concurrent.futures
import gzip
import math
import re
import sqlite3
import threading
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import httpx
import netCDF4 as nc
import numpy as np
import pandas as pd

from tc_ocean.config import DEFAULT_USER_AGENT
from tc_ocean.data.cache import NETCDF_LOCK, CacheManager, netcdf_input, temporary_path
from tc_ocean.models import StormCandidate, StormTrack, TrackPoint, normalize_agency, normalize_basin

ProgressCallback = Callable[[str], None]

NHC_BTK_URL = "https://ftp.nhc.noaa.gov/atcf/btk/"
NHC_ARCHIVE_URL = "https://ftp.nhc.noaa.gov/atcf/archive/{year}/"
UCAR_BDECK_URL = "https://hurricanes.ral.ucar.edu/repository/data/bdecks_open/{year}/"

IBTRACS_BASE_URL = (
    "https://www.ncei.noaa.gov/data/"
    "international-best-track-archive-for-climate-stewardship-ibtracs/"
    "v04r01/access/csv/"
)
IBTRACS_NETCDF_BASE_URL = (
    "https://www.ncei.noaa.gov/data/"
    "international-best-track-archive-for-climate-stewardship-ibtracs/"
    "v04r01/access/netcdf/"
)

IBTRACS_USECOLS = [
    "SID",
    "SEASON",
    "NUMBER",
    "BASIN",
    "NAME",
    "ISO_TIME",
    "NATURE",
    "LAT",
    "LON",
    "WMO_WIND",
    "WMO_PRES",
    "USA_ATCF_ID",
    "USA_LAT",
    "USA_LON",
    "USA_WIND",
    "USA_PRES",
    "USA_STATUS",
    "TOKYO_LAT",
    "TOKYO_LON",
    "TOKYO_WIND",
    "TOKYO_PRES",
    "CMA_LAT",
    "CMA_LON",
    "CMA_WIND",
    "CMA_PRES",
]

GENERIC_STORM_NAMES = {
    "",
    "UNNAMED",
    "NOT_NAMED",
    "NONAME",
    "INVEST",
    "GENESIS",
    "DISTURBANCE",
    "ONE",
    "TWO",
    "THREE",
    "FOUR",
    "FIVE",
    "SIX",
    "SEVEN",
    "EIGHT",
    "NINE",
    "TEN",
    "ELEVEN",
    "TWELVE",
    "THIRTEEN",
    "FOURTEEN",
    "FIFTEEN",
    "SIXTEEN",
    "SEVENTEEN",
    "EIGHTEEN",
    "NINETEEN",
    "TWENTY",
    "TWENTY-ONE",
    "TWENTY-TWO",
    "TWENTY-THREE",
    "TWENTY-FOUR",
    "TWENTY-FIVE",
    "TWENTY-SIX",
    "TWENTY-SEVEN",
    "TWENTY-EIGHT",
    "TWENTY-NINE",
    "THIRTY",
}

ATCF_ID_PATTERN = re.compile(r"^(AL|EP|CP|WP|IO|SH|SL)(\d{2})(\d{4})$", re.IGNORECASE)
BDECK_FILE_PATTERN = re.compile(
    r'href="(b(?:al|ep|cp|wp|io|sh)(\d{2})(\d{4})\.dat(?:\.gz)?)"', re.IGNORECASE
)
YEAR_TOKEN_PATTERN = re.compile(r"^(18\d{2}|19\d{2}|20\d{2})$")

_IBTRACS_LOCKS_GUARD = threading.Lock()
_IBTRACS_LOCKS: dict[str, threading.Lock] = {}


def _ibtracs_lock(filename: str) -> threading.Lock:
    with _IBTRACS_LOCKS_GUARD:
        lock = _IBTRACS_LOCKS.get(filename)
        if lock is None:
            lock = threading.Lock()
            _IBTRACS_LOCKS[filename] = lock
        return lock


def _split_query_and_year(query: str, year: int | None) -> tuple[str, int | None]:
    """Allow mixed-case/fullwidth queries like 'Haiyan 2013' or '2018 mangkhut' when year is omitted."""
    q_clean = unicodedata.normalize("NFKC", query).strip().upper()
    if year is not None:
        return q_clean, year
    tokens = q_clean.split()
    if len(tokens) < 2:
        return q_clean, None
    extracted_year: int | None = None
    remaining: list[str] = []
    for tok in tokens:
        if extracted_year is None and YEAR_TOKEN_PATTERN.match(tok):
            extracted_year = int(tok)
        else:
            remaining.append(tok)
    if extracted_year is not None and remaining:
        return " ".join(remaining), extracted_year
    return q_clean, None


def _http_client(read_timeout: float = 90.0) -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(connect=20.0, read=read_timeout, write=30.0, pool=20.0),
        headers={"User-Agent": DEFAULT_USER_AGENT},
        follow_redirects=True,
        limits=httpx.Limits(max_connections=16, max_keepalive_connections=12),
    )


def _canonical_lon(lon: float) -> float:
    """Wrap longitude to [-180, 180]."""
    val = ((lon + 180.0) % 360.0) - 180.0
    if val == -180.0 and lon > 0:
        return 180.0
    return val


def _parse_atcf_coord(token: str) -> float | None:
    token = token.strip().upper()
    if not token:
        return None
    hemi = token[-1]
    if hemi not in ("N", "S", "E", "W"):
        return _parse_float(token)
    val = _parse_float(token[:-1])
    if val is None:
        return None
    val /= 10.0
    if hemi in ("S", "W"):
        val = -val
    if hemi in ("E", "W"):
        val = _canonical_lon(val)
    return val


def _parse_float(val: object) -> float | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s.lower() in ("nan", "none", "null", ""):
        return None
    try:
        num = float(s)
        if not math.isfinite(num):
            return None
        return num
    except ValueError:
        return None


def _atcf_source_label(atcf_basin: str) -> tuple[str, str]:
    b = atcf_basin.upper()
    if b in ("AL", "EP", "CP"):
        return "NHC provisional B-deck", "Official"
    return "JTWC provisional B-deck", "Official"


def parse_atcf_bdeck_text(
    text: str,
    storm_id_hint: str | None = None,
    source_url: str | None = None,
    local_path: str | None = None,
) -> StormTrack:
    """Parse an ATCF B-deck file text into a deduplicated, chronological StormTrack."""
    by_time: dict[datetime, TrackPoint] = {}
    basin_raw = ""
    cy_num = ""
    best_name = ""
    fallback_name = ""

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 9:
            continue

        b_code = parts[0].upper()
        cy = parts[1].zfill(2)
        dt_str = parts[2]
        tau_str = parts[5] if len(parts) > 5 else "0"
        if tau_str and tau_str not in ("0", "00", "000"):
            continue

        try:
            if len(dt_str) == 10:
                dt = datetime.strptime(dt_str, "%Y%m%d%H").replace(tzinfo=timezone.utc)
            elif len(dt_str) == 12:
                dt = datetime.strptime(dt_str, "%Y%m%d%H%M").replace(tzinfo=timezone.utc)
            else:
                continue
        except ValueError:
            continue

        lat = _parse_atcf_coord(parts[6])
        lon = _parse_atcf_coord(parts[7])
        if lat is None or lon is None or abs(lat) > 90.0:
            continue

        vmax = _parse_float(parts[8])
        if vmax is not None and (vmax <= 0 or vmax >= 900):
            vmax = None

        mslp = _parse_float(parts[9]) if len(parts) > 9 else None
        if mslp is not None and (mslp <= 700 or mslp >= 1060):
            mslp = None

        status = parts[10].upper() if len(parts) > 10 and parts[10] else None

        if len(parts) > 27 and parts[27]:
            cand_name = parts[27].strip().upper()
            if cand_name:
                fallback_name = cand_name
                if cand_name not in GENERIC_STORM_NAMES and not cand_name.isdigit():
                    best_name = cand_name

        if not basin_raw:
            basin_raw = b_code
        if not cy_num:
            cy_num = cy

        existing = by_time.get(dt)
        if existing is None:
            by_time[dt] = TrackPoint(
                time=dt, lat=lat, lon=lon, vmax_kt=vmax, mslp_hpa=mslp, status=status
            )
        else:
            if vmax is not None and (existing.vmax_kt is None or vmax > existing.vmax_kt):
                existing.vmax_kt = vmax
            if mslp is not None and (existing.mslp_hpa is None or mslp < existing.mslp_hpa):
                existing.mslp_hpa = mslp
            if status and not existing.status:
                existing.status = status

    points = sorted(by_time.values(), key=lambda p: p.time)
    if not points:
        raise ValueError("No valid track points found in ATCF B-deck content.")

    storm_id = (storm_id_hint or f"{basin_raw}{cy_num}{points[0].time.year}").upper()
    # ATCF IDs carry the season, which can differ from the first observation year.
    year = int(storm_id[-4:]) if ATCF_ID_PATTERN.match(storm_id) else points[0].time.year
    name = best_name or fallback_name or storm_id
    source_label, agency_label = _atcf_source_label(basin_raw or storm_id[:2])
    if local_path:
        source_label = f"Local B-deck ({Path(local_path).name})"

    valid_winds = [p.vmax_kt for p in points if p.vmax_kt is not None]
    valid_pres = [p.mslp_hpa for p in points if p.mslp_hpa is not None]

    candidate = StormCandidate(
        storm_id=storm_id,
        name=name,
        year=year,
        basin=normalize_basin(basin_raw or storm_id[:2]),
        source="local" if local_path else "atcf",
        source_label=source_label,
        agency_label=agency_label,
        max_wind_kt=max(valid_winds) if valid_winds else None,
        min_pressure_hpa=min(valid_pres) if valid_pres else None,
        start_time=points[0].time,
        end_time=points[-1].time,
        atcf_url=source_url,
        local_path=local_path,
    )
    return StormTrack(candidate=candidate, points=points)


def parse_local_csv_track(path: Path, storm_name: str | None = None) -> StormTrack:
    """Load a generic local CSV track file (columns: time/iso_time, lat, lon, vmax_kt/wind, mslp)."""
    # Numeric-looking timestamps would otherwise be parsed as nanoseconds since 1970.
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    cols = {c.lower().strip(): c for c in df.columns}

    time_col = next(
        (cols[k] for k in ("time", "iso_time", "datetime", "timestamp", "utc_time") if k in cols),
        None,
    )
    lat_col = next((cols[k] for k in ("lat", "latitude", "usa_lat") if k in cols), None)
    lon_col = next((cols[k] for k in ("lon", "longitude", "usa_lon") if k in cols), None)
    wind_col = next(
        (cols[k] for k in ("vmax_kt", "vmax", "wind_kt", "wind", "usa_wind", "wmo_wind") if k in cols),
        None,
    )
    pres_col = next(
        (cols[k] for k in ("mslp_hpa", "mslp", "pres", "pressure", "usa_pres", "wmo_pres") if k in cols),
        None,
    )
    if not (time_col and lat_col and lon_col):
        raise ValueError(
            f"CSV track {path} must contain time, lat, and lon columns. Found: {list(df.columns)}"
        )

    compact_formats = {8: "%Y%m%d", 10: "%Y%m%d%H", 12: "%Y%m%d%H%M", 14: "%Y%m%d%H%M%S"}
    points: list[TrackPoint] = []
    for _, row in df.iterrows():
        raw_time = row[time_col].strip()
        fmt = compact_formats.get(len(raw_time)) if raw_time.isdigit() else None
        dt_val = pd.to_datetime(raw_time, format=fmt, utc=True, errors="coerce")
        lat = _parse_float(row[lat_col])
        lon = _parse_float(row[lon_col])
        if pd.isna(dt_val) or lat is None or lon is None or abs(lat) > 90 or abs(lon) > 360:
            continue
        vmax = _parse_float(row[wind_col]) if wind_col else None
        mslp = _parse_float(row[pres_col]) if pres_col else None
        points.append(
            TrackPoint(
                time=dt_val.to_pydatetime(),
                lat=lat,
                lon=_canonical_lon(lon),
                vmax_kt=vmax,
                mslp_hpa=mslp,
            )
        )

    points.sort(key=lambda p: p.time)
    if not points:
        raise ValueError(f"No valid track rows found in {path}")

    inferred_name = (storm_name or path.stem).upper()
    year = points[0].time.year
    valid_winds = [p.vmax_kt for p in points if p.vmax_kt is not None]
    valid_pres = [p.mslp_hpa for p in points if p.mslp_hpa is not None]

    candidate = StormCandidate(
        storm_id=f"LOCAL_{inferred_name}_{year}",
        name=inferred_name,
        year=year,
        basin="CUSTOM",
        source="local",
        source_label=f"Local CSV ({path.name})",
        agency_label="Official",
        max_wind_kt=max(valid_winds) if valid_winds else None,
        min_pressure_hpa=min(valid_pres) if valid_pres else None,
        start_time=points[0].time,
        end_time=points[-1].time,
        local_path=str(path),
    )
    return StormTrack(candidate=candidate, points=points)


def load_local_track(path: Path, storm_name: str | None = None) -> StormTrack:
    """Auto-detect local ATCF B-deck (.dat/.txt/.gz) vs CSV file."""
    if not path.exists():
        raise FileNotFoundError(f"Track file not found: {path}")

    if path.suffix.lower() == ".gz":
        text = gzip.decompress(path.read_bytes()).decode("utf-8-sig", errors="ignore")
    else:
        text = path.read_text(encoding="utf-8-sig", errors="ignore")
    first_nonempty = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    if re.match(r"^(AL|EP|CP|WP|IO|SH|SL)\s*,", first_nonempty, re.IGNORECASE):
        track = parse_atcf_bdeck_text(text, local_path=str(path))
        if storm_name:
            track.candidate.name = storm_name.upper()
        return track
    return parse_local_csv_track(path, storm_name=storm_name)


def _download_text_cached(
    url: str,
    cache_path: Path,
    cache: CacheManager,
    ttl_seconds: int | None,
    use_cache: bool = True,
    client: httpx.Client | None = None,
) -> str | None:
    if use_cache and cache.is_fresh(cache_path, ttl_seconds=ttl_seconds):
        raw = cache_path.read_bytes()
        if url.endswith(".gz"):
            return gzip.decompress(raw).decode("utf-8", errors="ignore")
        return raw.decode("utf-8", errors="ignore")

    if client is not None:
        resp = client.get(url)
        if resp.status_code != 200:
            return None
        raw = resp.content
    else:
        with _http_client() as local_client:
            resp = local_client.get(url)
            if resp.status_code != 200:
                return None
            raw = resp.content

    cache.atomic_write_bytes(cache_path, raw)
    if url.endswith(".gz"):
        return gzip.decompress(raw).decode("utf-8", errors="ignore")
    return raw.decode("utf-8", errors="ignore")


def _atcf_candidate_urls(atcf_id: str) -> list[str]:
    m = ATCF_ID_PATTERN.match(atcf_id.strip())
    if not m:
        return []
    basin, num, year = m.group(1).lower(), m.group(2), m.group(3)
    fname = f"b{basin}{num}{year}.dat"
    urls = [f"{UCAR_BDECK_URL.format(year=year)}{fname}"]
    if basin in ("al", "ep", "cp"):
        urls.insert(0, f"{NHC_BTK_URL}{fname}")
        urls.append(f"{NHC_ARCHIVE_URL.format(year=year)}{fname}.gz")
    return urls


def fetch_atcf_track_by_id(
    atcf_id: str,
    cache: CacheManager,
    use_cache: bool = True,
    progress_cb: ProgressCallback | None = None,
) -> StormTrack | None:
    """Try fetching an ATCF B-deck file by ID (e.g. WP232026 or AL092024)."""
    atcf_id = atcf_id.strip().upper()
    m = ATCF_ID_PATTERN.match(atcf_id)
    if not m:
        return None
    year = int(m.group(3))
    now_year = datetime.now(timezone.utc).year
    ttl = 6 * 3600 if year >= now_year else None

    for url in _atcf_candidate_urls(atcf_id):
        if progress_cb:
            progress_cb(f"Checking ATCF B-deck {atcf_id}...")
        ext = ".dat.gz" if url.endswith(".gz") else ".dat"
        cache_path = cache.track_path(f"atcf_{atcf_id.lower()}{ext}")
        try:
            text = _download_text_cached(url, cache_path, cache, ttl_seconds=ttl, use_cache=use_cache)
        except httpx.HTTPError:
            text = None
        if text:
            try:
                return parse_atcf_bdeck_text(text, storm_id_hint=atcf_id, source_url=url)
            except ValueError:
                continue
    return None


def _list_atcf_year_index(
    year: int,
    cache: CacheManager,
    use_cache: bool = True,
    progress_cb: ProgressCallback | None = None,
) -> list[dict]:
    """Concurrently scan UCAR / NHC open B-deck directory for a given year and cache storm summaries."""
    now_year = datetime.now(timezone.utc).year
    ttl = 6 * 3600 if year >= now_year else 30 * 86400
    index_path = cache.track_path(f"atcf_index_{year}.json")

    if use_cache:
        cached = cache.read_json(index_path, ttl_seconds=ttl)
        if cached is not None:
            return cached

    urls_by_id: dict[str, str] = {}
    dir_sources = [UCAR_BDECK_URL.format(year=year)]
    if year >= now_year - 1:
        dir_sources.append(NHC_BTK_URL)

    with _http_client(read_timeout=30.0) as client:
        for base_url in dir_sources:
            try:
                resp = client.get(base_url)
                if resp.status_code != 200:
                    continue
                for match in BDECK_FILE_PATTERN.finditer(resp.text):
                    fname = match.group(1)
                    num = int(match.group(2))
                    fyear = int(match.group(3))
                    if fyear != year or num >= 80:
                        continue
                    sid = fname[1:9].upper()
                    urls_by_id.setdefault(sid, f"{base_url}{fname}")
            except httpx.HTTPError:
                continue

        if not urls_by_id:
            return []

        if progress_cb:
            progress_cb(f"Indexing {len(urls_by_id)} ATCF B-deck files for {year} (parallel)...")

        def _fetch_one(item: tuple[str, str]) -> dict | None:
            sid, url = item
            ext = ".dat.gz" if url.endswith(".gz") else ".dat"
            cpath = cache.track_path(f"atcf_{sid.lower()}{ext}")
            try:
                text = _download_text_cached(
                    url, cpath, cache, ttl_seconds=ttl, use_cache=use_cache, client=client
                )
                if not text:
                    return None
                track = parse_atcf_bdeck_text(text, storm_id_hint=sid, source_url=url)
                c = track.candidate
                return {
                    "storm_id": c.storm_id,
                    "name": c.name,
                    "year": c.year,
                    "basin": c.basin,
                    "source_label": c.source_label,
                    "agency_label": c.agency_label,
                    "max_wind_kt": c.max_wind_kt,
                    "min_pressure_hpa": c.min_pressure_hpa,
                    "start_time": c.start_time.isoformat() if c.start_time else None,
                    "end_time": c.end_time.isoformat() if c.end_time else None,
                    "atcf_url": url,
                }
            except Exception:
                return None

        entries: list[dict] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            for item in pool.map(_fetch_one, sorted(urls_by_id.items())):
                if item is not None:
                    entries.append(item)

    if entries:
        cache.atomic_write_json(index_path, entries)
    return entries


# ---------------------------------------------------------------------------
# IBTrACS v04r01 Streaming Download (NetCDF4 primary, CSV fallback) + SQLite Index
# ---------------------------------------------------------------------------

_NC_TO_LEGACY_CSV: dict[str, str] = {
    "IBTrACS.last3years.v04r01.nc": "ibtracs.last3years.list.v04r01.csv",
    "IBTrACS.since1980.v04r01.nc": "ibtracs.since1980.list.v04r01.csv",
    "IBTrACS.ALL.v04r01.nc": "ibtracs.ALL.list.v04r01.csv",
}


def _ibtracs_catalog_spec(year: int | None, basin: str | None) -> tuple[str, int]:
    """Choose the best IBTrACS v04r01 NetCDF4 catalog & TTL for a requested year/basin.

    NetCDF4 files are 8x-15x smaller than uncompressed CSVs (last3years: 1.4 MB,
    since1980: 10.4 MB, ALL 1842-present: 22.4 MB) with identical official fields.
    """
    now_year = datetime.now(timezone.utc).year
    _ = normalize_basin(basin)

    # The rolling file can omit the start of the season three years ago.
    if year is not None and year > now_year - 3:
        return "IBTrACS.last3years.v04r01.nc", 24 * 3600
    if year is not None and year < 1980:
        return "IBTrACS.ALL.v04r01.nc", 30 * 86400
    # Default for 1980-present or open-year searches: since1980 (10.4 MB) covers the full satellite era
    return "IBTrACS.since1980.v04r01.nc", 14 * 86400


def _open_ibtracs_netcdf(path: Path) -> nc.Dataset:
    source = netcdf_input(path)
    if isinstance(source, bytes):
        return nc.Dataset("IBTrACS.nc", mode="r", memory=source)
    return nc.Dataset(str(source), mode="r")


def _ensure_ibtracs_source_file(
    filename: str,
    ttl_seconds: int,
    cache: CacheManager,
    use_cache: bool = True,
    progress_cb: ProgressCallback | None = None,
) -> Path:
    cache_path = cache.track_path(filename)
    if use_cache and cache.is_fresh(cache_path, ttl_seconds=ttl_seconds):
        return cache_path

    # Reuse an already-cached legacy CSV if present and fresh (avoids redundant downloads)
    legacy_csv = _NC_TO_LEGACY_CSV.get(filename)
    if use_cache and legacy_csv:
        legacy_path = cache.track_path(legacy_csv)
        if cache.is_fresh(legacy_path, ttl_seconds=ttl_seconds):
            return legacy_path

    base_url = IBTRACS_NETCDF_BASE_URL if filename.lower().endswith(".nc") else IBTRACS_BASE_URL
    url = f"{base_url}{filename}"
    if progress_cb:
        progress_cb(f"Downloading IBTrACS catalog ({filename})...")

    with temporary_path(cache_path) as tmp_path:
        with _http_client(read_timeout=240.0) as client:
            with client.stream("GET", url) as resp:
                resp.raise_for_status()
                with tmp_path.open("wb") as fh:
                    for chunk in resp.iter_bytes(chunk_size=1 << 17):
                        fh.write(chunk)
        if cache_path.suffix.lower() == ".nc":
            with NETCDF_LOCK, _open_ibtracs_netcdf(tmp_path) as ds:
                if not {"sid", "season", "numobs", "iso_time"}.issubset(ds.variables):
                    raise ValueError(f"Invalid IBTrACS catalog: {filename}")
        tmp_path.replace(cache_path)
    return cache_path


def _create_ibtracs_sqlite_schema(cur: sqlite3.Cursor) -> None:
    cur.execute("PRAGMA journal_mode=OFF")
    cur.execute("PRAGMA synchronous=OFF")
    cur.execute(
        """
        CREATE TABLE tracks (
            sid TEXT NOT NULL,
            season INTEGER,
            basin TEXT,
            name TEXT,
            iso_time TEXT,
            nature TEXT,
            lat REAL,
            lon REAL,
            wmo_wind REAL,
            wmo_pres REAL,
            usa_atcf_id TEXT,
            usa_lat REAL,
            usa_lon REAL,
            usa_wind REAL,
            usa_pres REAL,
            usa_status TEXT,
            tokyo_lat REAL,
            tokyo_lon REAL,
            tokyo_wind REAL,
            tokyo_pres REAL,
            cma_lat REAL,
            cma_lon REAL,
            cma_wind REAL,
            cma_pres REAL
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE storms (
            sid TEXT PRIMARY KEY,
            season INTEGER,
            basin TEXT,
            name TEXT,
            atcf_id TEXT,
            start_time TEXT,
            end_time TEXT,
            usa_max_wind REAL,
            usa_min_pres REAL,
            wmo_max_wind REAL,
            wmo_min_pres REAL,
            tokyo_max_wind REAL,
            tokyo_min_pres REAL,
            cma_max_wind REAL,
            cma_min_pres REAL
        )
        """
    )


def _finalize_ibtracs_sqlite_indexes(cur: sqlite3.Cursor) -> None:
    cur.execute(
        """
        INSERT INTO storms
        SELECT
            sid,
            MIN(season) AS season,
            MAX(basin) AS basin,
            MAX(name) AS name,
            MAX(CASE WHEN length(usa_atcf_id) = 8 THEN usa_atcf_id ELSE '' END) AS atcf_id,
            MIN(iso_time) AS start_time,
            MAX(iso_time) AS end_time,
            MAX(CASE WHEN usa_wind > 0 THEN usa_wind END) AS usa_max_wind,
            MIN(CASE WHEN usa_pres > 700 AND usa_pres < 1060 THEN usa_pres END) AS usa_min_pres,
            MAX(CASE WHEN wmo_wind > 0 THEN wmo_wind END) AS wmo_max_wind,
            MIN(CASE WHEN wmo_pres > 700 AND wmo_pres < 1060 THEN wmo_pres END) AS wmo_min_pres,
            MAX(CASE WHEN tokyo_wind > 0 THEN tokyo_wind END) AS tokyo_max_wind,
            MIN(CASE WHEN tokyo_pres > 700 AND tokyo_pres < 1060 THEN tokyo_pres END) AS tokyo_min_pres,
            MAX(CASE WHEN cma_wind > 0 THEN cma_wind END) AS cma_max_wind,
            MIN(CASE WHEN cma_pres > 700 AND cma_pres < 1060 THEN cma_pres END) AS cma_min_pres
        FROM tracks
        GROUP BY sid
        """
    )
    cur.execute("CREATE INDEX idx_tracks_sid ON tracks(sid)")
    cur.execute("CREATE INDEX idx_storms_name ON storms(name)")
    cur.execute("CREATE INDEX idx_storms_season ON storms(season)")
    cur.execute("CREATE INDEX idx_storms_atcf ON storms(atcf_id)")


def _ingest_ibtracs_netcdf(nc_path: Path, cur: sqlite3.Cursor) -> None:
    insert_sql = (
        "INSERT INTO tracks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
    )

    def _read_num_batch(ds: nc.Dataset, var_name: str, s0: int, s1: int, max_obs: int) -> list[list[float | None]]:
        if var_name not in ds.variables:
            return [[None] * max_obs for _ in range(s1 - s0)]
        raw = ds.variables[var_name][s0:s1, :max_obs]
        arr = np.ma.filled(raw.astype(np.float64), np.nan)
        return [[(v if v == v else None) for v in row] for row in arr.tolist()]

    def _read_str_batch(ds: nc.Dataset, var_name: str, s0: int, s1: int, max_obs: int) -> list[list[str]]:
        if var_name not in ds.variables:
            return [[""] * max_obs for _ in range(s1 - s0)]
        decoded = nc.chartostring(ds.variables[var_name][s0:s1, :max_obs, :])
        return [[str(v).strip() for v in row] for row in decoded.tolist()]

    with NETCDF_LOCK, _open_ibtracs_netcdf(nc_path) as ds:
        n_storms = len(ds.dimensions["storm"])
        numobs = np.ma.filled(ds.variables["numobs"][:], 0).astype(int)
        sids = [str(v).strip().upper() for v in nc.chartostring(ds.variables["sid"][:]).tolist()]
        seasons_arr = np.ma.filled(ds.variables["season"][:], -1).astype(int).tolist()
        names = [str(v).strip().upper() for v in nc.chartostring(ds.variables["name"][:]).tolist()]

        batch_size = 1000
        for s0 in range(0, n_storms, batch_size):
            s1 = min(n_storms, s0 + batch_size)
            batch_nobs = numobs[s0:s1]
            max_obs = int(batch_nobs.max()) if len(batch_nobs) else 0
            if max_obs <= 0:
                continue

            basins = _read_str_batch(ds, "basin", s0, s1, max_obs)
            iso_times = _read_str_batch(ds, "iso_time", s0, s1, max_obs)
            natures = _read_str_batch(ds, "nature", s0, s1, max_obs)
            atcf_ids = _read_str_batch(ds, "usa_atcf_id", s0, s1, max_obs)
            usa_statuses = _read_str_batch(ds, "usa_status", s0, s1, max_obs)

            lats = _read_num_batch(ds, "lat", s0, s1, max_obs)
            lons = _read_num_batch(ds, "lon", s0, s1, max_obs)
            wmo_w = _read_num_batch(ds, "wmo_wind", s0, s1, max_obs)
            wmo_p = _read_num_batch(ds, "wmo_pres", s0, s1, max_obs)
            usa_lat = _read_num_batch(ds, "usa_lat", s0, s1, max_obs)
            usa_lon = _read_num_batch(ds, "usa_lon", s0, s1, max_obs)
            usa_w = _read_num_batch(ds, "usa_wind", s0, s1, max_obs)
            usa_p = _read_num_batch(ds, "usa_pres", s0, s1, max_obs)
            tok_lat = _read_num_batch(ds, "tokyo_lat", s0, s1, max_obs)
            tok_lon = _read_num_batch(ds, "tokyo_lon", s0, s1, max_obs)
            tok_w = _read_num_batch(ds, "tokyo_wind", s0, s1, max_obs)
            tok_p = _read_num_batch(ds, "tokyo_pres", s0, s1, max_obs)
            cma_lat = _read_num_batch(ds, "cma_lat", s0, s1, max_obs)
            cma_lon = _read_num_batch(ds, "cma_lon", s0, s1, max_obs)
            cma_w = _read_num_batch(ds, "cma_wind", s0, s1, max_obs)
            cma_p = _read_num_batch(ds, "cma_pres", s0, s1, max_obs)

            rows: list[tuple] = []
            for local_i in range(s1 - s0):
                g_idx = s0 + local_i
                sid = sids[g_idx]
                nobs = int(batch_nobs[local_i])
                if not sid or nobs <= 0:
                    continue
                season_val = seasons_arr[g_idx]
                season_i = season_val if season_val > 0 else None
                name = names[g_idx]

                for j in range(nobs):
                    rows.append(
                        (
                            sid,
                            season_i,
                            normalize_basin(basins[local_i][j]),
                            name,
                            iso_times[local_i][j],
                            natures[local_i][j],
                            lats[local_i][j],
                            lons[local_i][j],
                            wmo_w[local_i][j],
                            wmo_p[local_i][j],
                            atcf_ids[local_i][j].upper(),
                            usa_lat[local_i][j],
                            usa_lon[local_i][j],
                            usa_w[local_i][j],
                            usa_p[local_i][j],
                            usa_statuses[local_i][j],
                            tok_lat[local_i][j],
                            tok_lon[local_i][j],
                            tok_w[local_i][j],
                            tok_p[local_i][j],
                            cma_lat[local_i][j],
                            cma_lon[local_i][j],
                            cma_w[local_i][j],
                            cma_p[local_i][j],
                        )
                    )
            if rows:
                cur.executemany(insert_sql, rows)


def _ingest_ibtracs_csv(csv_path: Path, cur: sqlite3.Cursor) -> None:
    # Read in chunks to keep RAM tiny even for ibtracs.ALL
    reader = pd.read_csv(
        csv_path,
        usecols=lambda c: c in IBTRACS_USECOLS,
        skiprows=[1],
        chunksize=60_000,
        low_memory=False,
        dtype=str,
        keep_default_na=False,  # "NA" is the North Atlantic basin.
    )
    insert_sql = (
        "INSERT INTO tracks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
    )

    def _s(v: object) -> str:
        if v is None:
            return ""
        s = str(v).strip()
        return "" if s.lower() == "nan" else s

    for chunk in reader:
        for col in IBTRACS_USECOLS:
            if col not in chunk.columns:
                chunk[col] = ""
        rows = []
        for row in chunk.itertuples(index=False):
            sid = _s(row.SID).upper()
            if not sid:
                continue
            season_f = _parse_float(row.SEASON)
            season_i = int(season_f) if season_f is not None else None
            basin = normalize_basin(_s(row.BASIN))
            name = _s(row.NAME).upper()
            atcf_raw = _s(row.USA_ATCF_ID).upper()
            rows.append(
                (
                    sid,
                    season_i,
                    basin,
                    name,
                    _s(row.ISO_TIME),
                    _s(row.NATURE),
                    _parse_float(row.LAT),
                    _parse_float(row.LON),
                    _parse_float(row.WMO_WIND),
                    _parse_float(row.WMO_PRES),
                    atcf_raw,
                    _parse_float(row.USA_LAT),
                    _parse_float(row.USA_LON),
                    _parse_float(row.USA_WIND),
                    _parse_float(row.USA_PRES),
                    _s(row.USA_STATUS),
                    _parse_float(row.TOKYO_LAT),
                    _parse_float(row.TOKYO_LON),
                    _parse_float(row.TOKYO_WIND),
                    _parse_float(row.TOKYO_PRES),
                    _parse_float(row.CMA_LAT),
                    _parse_float(row.CMA_LON),
                    _parse_float(row.CMA_WIND),
                    _parse_float(row.CMA_PRES),
                )
            )
        cur.executemany(insert_sql, rows)


def build_ibtracs_sqlite_index(source_path: Path, db_path: Path) -> Path:
    """Compile an IBTrACS NetCDF (.nc) or CSV (.csv) into an indexed SQLite DB."""
    with temporary_path(db_path) as tmp_db:
        conn = sqlite3.connect(tmp_db)
        try:
            cur = conn.cursor()
            _create_ibtracs_sqlite_schema(cur)
            if source_path.suffix.lower() == ".nc":
                _ingest_ibtracs_netcdf(source_path, cur)
            else:
                _ingest_ibtracs_csv(source_path, cur)
            _finalize_ibtracs_sqlite_indexes(cur)
            conn.commit()
        finally:
            conn.close()
        tmp_db.replace(db_path)
    return db_path


def _ensure_ibtracs_sqlite(
    filename: str,
    ttl_seconds: int,
    cache: CacheManager,
    use_cache: bool = True,
    progress_cb: ProgressCallback | None = None,
) -> Path:
    with _ibtracs_lock(filename):
        source_path = _ensure_ibtracs_source_file(
            filename,
            ttl_seconds=ttl_seconds,
            cache=cache,
            use_cache=use_cache,
            progress_cb=progress_cb,
        )
        # Old CSV indexes silently lost the North Atlantic basin. Invalidate only
        # those indexes, leaving potentially large NetCDF indexes reusable.
        suffix = ".v2.sqlite" if source_path.suffix.lower() == ".csv" else ".sqlite"
        db_path = source_path.with_suffix(suffix)
        if (
            use_cache
            and db_path.exists()
            and db_path.stat().st_size > 0
            and db_path.stat().st_mtime >= source_path.stat().st_mtime
        ):
            return db_path

        if progress_cb:
            progress_cb(f"Building fast local SQLite index for {source_path.name}...")
        return build_ibtracs_sqlite_index(source_path, db_path)


def _agency_columns(agency: str) -> tuple[str, str, str, str, str]:
    key = normalize_agency(agency)
    if key == "jma":
        return "TOKYO_LAT", "TOKYO_LON", "TOKYO_WIND", "TOKYO_PRES", "JMA"
    if key == "cma":
        return "CMA_LAT", "CMA_LON", "CMA_WIND", "CMA_PRES", "CMA"
    if key == "wmo":
        return "LAT", "LON", "WMO_WIND", "WMO_PRES", "WMO"
    return "USA_LAT", "USA_LON", "USA_WIND", "USA_PRES", "Official"


def _ibtracs_source_label(requested: str, actual: str, basin: str) -> str:
    tag = actual.upper()
    if actual == "usa":
        tag = "NHC" if basin in ("NA", "EP", "CP") else "JTWC"
    if requested != actual:
        tag += f", {requested.upper()} wind unavailable"
    return f"IBTrACS v04r01 ({tag})"


def _ibtracs_group_to_track(group: pd.DataFrame, agency: str = "usa") -> StormTrack:
    agency = normalize_agency(agency)

    # Select one intensity series for the entire storm. Combining winds from
    # different agencies per fix can shift the peak by days in crossing storms.
    def has_wind(column: str) -> bool:
        return any((_parse_float(v) or 0.0) > 0 for v in group.get(column, ()))

    actual = agency
    lat_col, lon_col, wind_col, pres_col, agency_label = _agency_columns(agency)
    if agency != "wmo" and not has_wind(wind_col) and has_wind("WMO_WIND"):
        actual = "wmo"
        lat_col, lon_col, wind_col, pres_col, agency_label = _agency_columns(actual)
    points: list[TrackPoint] = []
    for _, row in group.iterrows():
        dt_val = pd.to_datetime(row.get("ISO_TIME"), utc=True, errors="coerce")
        if pd.isna(dt_val):
            continue
        lat = _parse_float(row.get(lat_col))
        if lat is None:
            lat = _parse_float(row.get("LAT"))
        lon = _parse_float(row.get(lon_col))
        if lon is None:
            lon = _parse_float(row.get("LON"))
        if lat is None or lon is None:
            continue

        vmax = _parse_float(row.get(wind_col))
        if vmax is not None and vmax <= 0:
            vmax = None

        mslp = _parse_float(row.get(pres_col))
        if mslp is not None and (mslp <= 700 or mslp >= 1060):
            mslp = None

        status = str(row.get("USA_STATUS") or row.get("NATURE") or "").strip() or None
        points.append(
            TrackPoint(
                time=dt_val.to_pydatetime(),
                lat=lat,
                lon=_canonical_lon(lon),
                vmax_kt=vmax,
                mslp_hpa=mslp,
                status=status,
            )
        )

    points.sort(key=lambda p: p.time)
    if not points:
        raise ValueError("IBTrACS storm contains no valid coordinate points.")

    first = group.iloc[0]
    sid = str(first.get("SID", "")).strip()
    name = str(first.get("NAME", "")).strip().upper() or sid
    season = int(float(first.get("SEASON", points[0].time.year)))
    basin = normalize_basin(str(first.get("BASIN", "")))
    atcf_id = ""
    if "USA_ATCF_ID" in group.columns:
        non_empty = [
            v.strip().upper()
            for v in group["USA_ATCF_ID"].tolist()
            if isinstance(v, str) and v.strip() and ATCF_ID_PATTERN.match(v.strip())
        ]
        if non_empty:
            atcf_id = non_empty[-1]

    source_label = _ibtracs_source_label(agency, actual, basin)
    valid_winds = [p.vmax_kt for p in points if p.vmax_kt is not None]
    valid_pres = [p.mslp_hpa for p in points if p.mslp_hpa is not None]

    candidate = StormCandidate(
        storm_id=atcf_id or sid,
        name=name,
        year=season,
        basin=basin,
        source="ibtracs",
        source_label=source_label,
        agency_label=agency_label,
        max_wind_kt=max(valid_winds) if valid_winds else None,
        min_pressure_hpa=min(valid_pres) if valid_pres else None,
        start_time=points[0].time,
        end_time=points[-1].time,
        ibtracs_sid=sid,
    )
    return StormTrack(candidate=candidate, points=points)


def _search_ibtracs_sqlite(
    db_path: Path,
    query: str,
    year: int | None,
    norm_basin: str,
    agency: str,
) -> list[StormCandidate]:
    q_clean = unicodedata.normalize("NFKC", query).strip().upper()
    q_spaced = q_clean.replace("-", " ")
    agency = normalize_agency(agency)
    prefix = {"jma": "tokyo", "cma": "cma", "wmo": "wmo", "usa": "usa"}[agency]

    # MAX(basin) in existing indexes is arbitrary for storms that cross basins.
    # Display the first fix consistently with the full track.
    sql = f"""
        SELECT sid, season,
               (SELECT t.basin FROM tracks t WHERE t.sid = storms.sid ORDER BY t.iso_time LIMIT 1),
               name, atcf_id, start_time, end_time,
               {prefix}_max_wind, {prefix}_min_pres, wmo_max_wind, wmo_min_pres
        FROM storms
        WHERE (
            instr(name, ?) > 0
            OR instr(REPLACE(name, '-', ' '), ?) > 0
            OR sid = ?
            OR atcf_id = ?
        )
    """
    params: list[object] = [q_clean, q_spaced, q_clean, q_clean]
    if year is not None:
        sql += " AND season = ?"
        params.append(year)
    if norm_basin:
        sql += " AND EXISTS (SELECT 1 FROM tracks t WHERE t.sid = storms.sid AND t.basin = ?)"
        params.append(norm_basin)

    candidates: list[StormCandidate] = []
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()

    for sid, season, basin, name, atcf_id, st_s, et_s, vmax, mslp, wmo_wind, wmo_pres in rows:
        if season is None:
            continue
        basin_norm = normalize_basin(basin)
        actual = agency
        if vmax is None and wmo_wind is not None:
            actual, vmax, mslp = "wmo", wmo_wind, wmo_pres
        start_dt = pd.to_datetime(st_s, utc=True, errors="coerce")
        end_dt = pd.to_datetime(et_s, utc=True, errors="coerce")
        candidates.append(
            StormCandidate(
                storm_id=atcf_id or sid,
                name=(name or sid).upper(),
                year=int(season),
                basin=basin_norm,
                source="ibtracs",
                source_label=_ibtracs_source_label(agency, actual, basin_norm),
                agency_label=_agency_columns(actual)[4],
                max_wind_kt=float(vmax) if vmax is not None else None,
                min_pressure_hpa=float(mslp) if mslp is not None else None,
                start_time=None if pd.isna(start_dt) else start_dt.to_pydatetime(),
                end_time=None if pd.isna(end_dt) else end_dt.to_pydatetime(),
                ibtracs_sid=sid,
            )
        )
    return candidates


def _load_track_from_sqlite(db_path: Path, sid: str, agency: str) -> StormTrack | None:
    conn = sqlite3.connect(db_path)
    try:
        df = pd.read_sql_query(
            """
            SELECT
                sid AS SID, season AS SEASON, basin AS BASIN, name AS NAME,
                iso_time AS ISO_TIME, nature AS NATURE,
                lat AS LAT, lon AS LON, wmo_wind AS WMO_WIND, wmo_pres AS WMO_PRES,
                usa_atcf_id AS USA_ATCF_ID, usa_lat AS USA_LAT, usa_lon AS USA_LON,
                usa_wind AS USA_WIND, usa_pres AS USA_PRES, usa_status AS USA_STATUS,
                tokyo_lat AS TOKYO_LAT, tokyo_lon AS TOKYO_LON,
                tokyo_wind AS TOKYO_WIND, tokyo_pres AS TOKYO_PRES,
                cma_lat AS CMA_LAT, cma_lon AS CMA_LON,
                cma_wind AS CMA_WIND, cma_pres AS CMA_PRES
            FROM tracks
            WHERE sid = ?
            ORDER BY iso_time ASC
            """,
            conn,
            params=(sid.strip().upper(),),
        )
    finally:
        conn.close()

    if df.empty:
        return None
    return _ibtracs_group_to_track(df, agency=agency)


def search_storms(
    query: str,
    cache: CacheManager,
    year: int | None = None,
    basin: str | None = None,
    agency: str = "usa",
    use_cache: bool = True,
    progress_cb: ProgressCallback | None = None,
) -> list[StormCandidate]:
    """Search matching cyclones across 1980-present IBTrACS (SQLite indexed) & live ATCF B-decks."""
    q_clean, year = _split_query_and_year(query, year)
    if not q_clean:
        raise ValueError("Provide a non-empty storm name or ID.")
    agency = normalize_agency(agency)
    norm_basin = normalize_basin(basin)
    now_year = datetime.now(timezone.utc).year
    results: list[StormCandidate] = []
    seen_sids: set[str] = set()
    ibtracs_errors: list[str] = []

    # An exact ID already identifies the season. A B-deck only provides
    # JTWC/NHC intensities, so other agencies always use the IBTrACS record.
    atcf_id = ATCF_ID_PATTERN.match(q_clean)
    if atcf_id:
        season = int(atcf_id.group(3))
        if year is not None and year != season:
            return []
        year = season
        if agency == "usa":
            track = fetch_atcf_track_by_id(q_clean, cache, use_cache=use_cache, progress_cb=progress_cb)
            if track is not None:
                c = track.candidate
                if c.year == year and (not norm_basin or c.basin == norm_basin):
                    return [c]

    # Merge the fresher rolling catalog for open-year searches.
    catalog_specs = [_ibtracs_catalog_spec(year=year, basin=norm_basin or None)]
    if year is None:
        catalog_specs.insert(0, ("IBTrACS.last3years.v04r01.nc", 24 * 3600))

    for fname, ttl in catalog_specs:
        try:
            db_path = _ensure_ibtracs_sqlite(
                fname, ttl_seconds=ttl, cache=cache, use_cache=use_cache, progress_cb=progress_cb
            )
            hits = _search_ibtracs_sqlite(
                db_path, query=q_clean, year=year, norm_basin=norm_basin, agency=agency
            )
            for c in hits:
                if c.ibtracs_sid and c.ibtracs_sid in seen_sids:
                    continue
                if atcf_id and c.storm_id.upper() != q_clean:
                    continue
                if c.ibtracs_sid:
                    seen_sids.add(c.ibtracs_sid)
                results.append(c)
        except Exception as exc:
            ibtracs_errors.append(f"{fname}: {exc}")

    # Live current-year ATCF open B-decks (for storms not yet in IBTrACS).
    scan_year = year if year is not None else now_year
    if agency == "usa" and not atcf_id and scan_year >= now_year:
        atcf_entries = _list_atcf_year_index(
            scan_year, cache, use_cache=use_cache, progress_cb=progress_cb
        )
        q_spaced = q_clean.replace("-", " ")
        for entry in atcf_entries:
            ename = str(entry.get("name", "")).upper()
            esid = str(entry.get("storm_id", "")).upper()
            ebasin = normalize_basin(entry.get("basin"))
            if norm_basin and ebasin != norm_basin:
                continue
            if q_clean not in ename and q_spaced not in ename.replace("-", " ") and q_clean != esid:
                continue
            cand = StormCandidate(
                storm_id=esid,
                name=ename,
                year=int(esid[-4:]) if ATCF_ID_PATTERN.match(esid) else int(entry["year"]),
                basin=ebasin,
                source="atcf",
                source_label=str(entry.get("source_label", "JTWC provisional B-deck")),
                agency_label=str(entry.get("agency_label", "Official")),
                max_wind_kt=entry.get("max_wind_kt"),
                min_pressure_hpa=entry.get("min_pressure_hpa"),
                start_time=(
                    datetime.fromisoformat(entry["start_time"]) if entry.get("start_time") else None
                ),
                end_time=(
                    datetime.fromisoformat(entry["end_time"]) if entry.get("end_time") else None
                ),
                atcf_url=entry.get("atcf_url"),
            )
            is_named = cand.name not in GENERIC_STORM_NAMES
            results = [
                r
                for r in results
                if r.storm_id.upper() != cand.storm_id.upper()
                and not (is_named and (r.name, r.year, r.basin) == (cand.name, cand.year, cand.basin))
            ]
            results.insert(0, cand)

    if not results and ibtracs_errors:
        raise RuntimeError(
            "Unable to load IBTrACS catalog (" + "; ".join(ibtracs_errors) + ")"
        )

    def sort_key(c: StormCandidate) -> tuple:
        exact = 0 if (c.name == q_clean or c.storm_id == q_clean) else 1
        src_rank = 0 if c.source == "atcf" else 1
        wind = -(c.max_wind_kt or 0.0)
        return (exact, -c.year, src_rank, wind)

    results.sort(key=sort_key)
    return results


def load_storm_track(
    candidate: StormCandidate,
    cache: CacheManager,
    agency: str = "usa",
    use_cache: bool = True,
    progress_cb: ProgressCallback | None = None,
) -> StormTrack:
    """Load full StormTrack for a selected StormCandidate."""
    if candidate.source == "local" and candidate.local_path:
        return load_local_track(Path(candidate.local_path), storm_name=candidate.name)

    agency = normalize_agency(agency)
    now_year = datetime.now(timezone.utc).year
    prefer_atcf = candidate.source == "atcf" or candidate.year >= now_year
    if agency == "usa" and prefer_atcf:
        if candidate.atcf_url:
            ext = ".dat.gz" if candidate.atcf_url.endswith(".gz") else ".dat"
            cpath = cache.track_path(f"atcf_{candidate.storm_id.lower()}{ext}")
            ttl = 6 * 3600 if candidate.year >= now_year else None
            try:
                text = _download_text_cached(
                    candidate.atcf_url, cpath, cache, ttl_seconds=ttl, use_cache=use_cache
                )
                if text:
                    return parse_atcf_bdeck_text(
                        text, storm_id_hint=candidate.storm_id, source_url=candidate.atcf_url
                    )
            except Exception:
                pass

        if ATCF_ID_PATTERN.match(candidate.storm_id):
            atcf_track = fetch_atcf_track_by_id(
                candidate.storm_id, cache, use_cache=use_cache, progress_cb=progress_cb
            )
            if atcf_track is not None:
                if (
                    atcf_track.candidate.name in GENERIC_STORM_NAMES
                    and candidate.name not in GENERIC_STORM_NAMES
                ):
                    atcf_track.candidate.name = candidate.name
                return atcf_track

    # Load from SQLite-indexed IBTrACS (tries appropriate catalog first, then since1980 fallback)
    primary_file, primary_ttl = _ibtracs_catalog_spec(
        year=candidate.year, basin=candidate.basin or None
    )
    try_specs = [(primary_file, primary_ttl)]
    if primary_file != "IBTrACS.since1980.v04r01.nc":
        try_specs.append(("IBTrACS.since1980.v04r01.nc", 14 * 86400))

    for fname, ttl in try_specs:
        db_path = _ensure_ibtracs_sqlite(
            fname, ttl_seconds=ttl, cache=cache, use_cache=use_cache, progress_cb=progress_cb
        )
        sid = candidate.ibtracs_sid
        if not sid and ATCF_ID_PATTERN.match(candidate.storm_id):
            # An ID is more specific than a name and survives basin changes.
            matches = _search_ibtracs_sqlite(
                db_path, query=candidate.storm_id, year=candidate.year, norm_basin="", agency=agency
            )
            exact = [m for m in matches if m.storm_id == candidate.storm_id.upper()]
            if len(exact) == 1:
                sid = exact[0].ibtracs_sid
        if not sid and candidate.name.upper() not in GENERIC_STORM_NAMES:
            matches = _search_ibtracs_sqlite(
                db_path,
                query=candidate.name,
                year=candidate.year,
                norm_basin=normalize_basin(candidate.basin),
                agency=agency,
            )
            exact = [
                m for m in matches
                if m.name == candidate.name.upper()
                and (not ATCF_ID_PATTERN.match(m.storm_id) or m.storm_id == candidate.storm_id.upper())
            ]
            if len(exact) == 1:
                sid = exact[0].ibtracs_sid
        if sid:
            trk = _load_track_from_sqlite(db_path, sid=sid, agency=agency)
            if trk is not None:
                return trk

    raise ValueError(f"Could not load track points for {candidate.name} ({candidate.year}).")
