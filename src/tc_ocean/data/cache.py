"""Disk cache manager with atomic writes, TTL expiry, and bounding-box coverage lookup."""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any

# The web search endpoint and render worker can enter the same native NetCDF
# library concurrently, even when reading different datasets.
NETCDF_LOCK = threading.Lock()


def netcdf_input(path: Path) -> Path | bytes:
    """Bypass native NetCDF filename decoding for non-ASCII Windows paths."""
    if os.name == "nt" and not str(path.resolve()).isascii():
        return path.read_bytes()
    return path


@contextmanager
def temporary_path(destination: Path) -> Iterator[Path]:
    """Keep each writer's scratch file on the destination volume, outside cache lookups."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp = destination.with_name(f".{uuid.uuid4().hex}.tmp{destination.suffix}")
    try:
        yield tmp
    finally:
        tmp.unlink(missing_ok=True)


def sanitize_filename(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_")


def snap_bbox_outward(
    west: float,
    east: float,
    south: float,
    north: float,
    step: float = 2.0,
    margin: float = 2.0,
) -> tuple[float, float, float, float]:
    """Snap a bounding box outward to a coarse grid with buffer so minor pan/zoom reuses cache."""
    w = math.floor((west - margin) / step) * step
    e = math.ceil((east + margin) / step) * step
    s = max(-89.5, math.floor((south - margin) / step) * step)
    n = min(89.5, math.ceil((north + margin) / step) * step)
    return float(w), float(e), float(s), float(n)


class CacheManager:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.tracks_dir = root / "tracks"
        self.sst_dir = root / "sst"
        self.ohc_dir = root / "ohc"
        for d in (self.tracks_dir, self.sst_dir, self.ohc_dir):
            d.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def is_fresh(path: Path, ttl_seconds: int | None = None) -> bool:
        if not path.exists() or path.stat().st_size == 0:
            return False
        if ttl_seconds is None:
            return True
        age = time.time() - path.stat().st_mtime
        return age < ttl_seconds

    @staticmethod
    def atomic_write_bytes(path: Path, data: bytes) -> Path:
        with temporary_path(path) as tmp:
            tmp.write_bytes(data)
            os.replace(tmp, path)
        return path

    @staticmethod
    def atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> Path:
        return CacheManager.atomic_write_bytes(path, text.encode(encoding))

    @staticmethod
    def atomic_write_json(path: Path, payload: Any) -> Path:
        return CacheManager.atomic_write_text(
            path, json.dumps(payload, ensure_ascii=False, indent=2)
        )

    def read_json(self, path: Path, ttl_seconds: int | None = None) -> Any | None:
        if not self.is_fresh(path, ttl_seconds=ttl_seconds):
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def track_path(self, key: str) -> Path:
        return self.tracks_dir / sanitize_filename(key)

    def sst_daily_path(self, target_date: date, suffix: str = "global") -> Path:
        return self.sst_dir / f"oisst_{target_date.strftime('%Y%m%d')}_{sanitize_filename(suffix)}.nc"

    def ohc_slice_path(
        self,
        source_id: str,
        target_date: date,
        west: float,
        east: float,
        south: float,
        north: float,
        central_longitude: float = 0.0,
    ) -> Path:
        tag = (
            f"{sanitize_filename(source_id)}_{target_date.strftime('%Y%m%d')}_"
            f"c{int(round(central_longitude))}_"
            f"w{int(round(west))}_e{int(round(east))}_s{int(round(south))}_n{int(round(north))}.nc"
        )
        return self.ohc_dir / tag

    def find_covering_ohc_slice(
        self,
        source_id: str,
        target_date: date,
        west: float,
        east: float,
        south: float,
        north: float,
        central_longitude: float = 0.0,
    ) -> Path | None:
        """Find any cached OHC NetCDF slice for the same source & date that fully covers the bbox."""
        prefix = f"{sanitize_filename(source_id)}_{target_date.strftime('%Y%m%d')}_c{int(round(central_longitude))}_"
        pattern = re.compile(
            r"w(-?\d+)_e(-?\d+)_s(-?\d+)_n(-?\d+)\.nc$"
        )
        for candidate in self.ohc_dir.glob(f"{prefix}*.nc"):
            if candidate.stat().st_size == 0:
                continue
            m = pattern.search(candidate.name)
            if not m:
                continue
            cw, ce, cs, cn = (float(m.group(i)) for i in range(1, 5))
            if cw <= west + 1e-6 and ce >= east - 1e-6 and cs <= south + 1e-6 and cn >= north - 1e-6:
                return candidate
        return None
