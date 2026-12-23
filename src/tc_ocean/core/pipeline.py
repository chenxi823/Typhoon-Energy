"""End-to-end orchestration pipeline shared by the CLI and the local Web UI."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from tc_ocean.config import AppSettings
from tc_ocean.core.analysis import determine_peak, sample_peak_ocean_stats
from tc_ocean.core.extent import compute_auto_extent
from tc_ocean.data.cache import CacheManager
from tc_ocean.data.ocean_ohc import fetch_ohc
from tc_ocean.data.ocean_sst import fetch_oisst
from tc_ocean.data.tracks import load_local_track, load_storm_track, search_storms
from tc_ocean.models import RenderOptions, RenderResult, StormCandidate, StormTrack
from tc_ocean.plotting.renderer import render_storm_figures

StageCallback = Callable[[str, int, str], None]  # (stage_key, percent, message)


def run_pipeline_for_track(
    track: StormTrack,
    options: RenderOptions,
    settings: AppSettings | None = None,
    stage_cb: StageCallback | None = None,
) -> RenderResult:
    """Execute peak analysis, ocean fetching, unified sampling, and figure rendering."""
    cfg = settings or AppSettings.load()
    cache = CacheManager(cfg.cache_dir)
    out_dir = options.output_dir or cfg.output_dir

    def emit(stage: str, pct: int, msg: str) -> None:
        if stage_cb:
            stage_cb(stage, pct, msg)

    warnings_list: list[str] = []

    emit("analysis", 18, f"Determining peak intensity & background date for {track.candidate.name}...")
    peak = determine_peak(
        track,
        lead_days=options.lead_days,
        peak_time_override=options.peak_time,
        peak_wind_override=options.peak_wind_kt,
    )
    extent = compute_auto_extent(track.points, manual_extent=options.extent)

    emit("sst", 35, f"Fetching NOAA OISST v2.1 for {peak.target_date.isoformat()} UTC...")
    sst_field = fetch_oisst(
        target_date=peak.target_date,
        extent=extent,
        cache=cache,
        use_cache=options.use_cache,
        progress_cb=lambda m: emit("sst", 45, m),
    )

    emit("ohc", 58, f"Fetching OHC for {peak.target_date.isoformat()} UTC...")
    ohc_field = fetch_ohc(
        target_date=peak.target_date,
        extent=extent,
        settings=cfg,
        cache=cache,
        source_pref=options.ohc_source,
        use_cache=options.use_cache,
        progress_cb=lambda m: emit("ohc", 68, m),
    )
    if ohc_field.fallback_reason:
        warnings_list.append(
            f"OHC fell back to {ohc_field.source_label}: {ohc_field.fallback_reason}"
        )

    emit("sample", 78, "Sampling unified SST & OHC values at peak location...")
    stats = sample_peak_ocean_stats(
        sst_field=sst_field,
        ohc_field=ohc_field,
        peak=peak,
        central_longitude=extent.central_longitude,
    )
    if stats.sst_note:
        warnings_list.append(f"SST sampling note: {stats.sst_note}")
    if stats.ohc_note:
        warnings_list.append(f"OHC sampling note: {stats.ohc_note}")

    emit("render", 86, f"Rendering {options.layout} figure(s) at {options.dpi} DPI...")
    output_files = render_storm_figures(
        track=track,
        peak=peak,
        sst_field=sst_field,
        ohc_field=ohc_field,
        stats=stats,
        extent=extent,
        options=options,
        output_dir=out_dir,
        cache_root=cfg.cache_dir,
    )

    emit("done", 100, f"Completed! Generated {len(output_files)} image(s).")
    return RenderResult(
        storm=track.candidate,
        peak=peak,
        stats=stats,
        extent=extent,
        sst_source_label=sst_field.source_label,
        ohc_source_label=ohc_field.source_label,
        ohc_fallback_reason=ohc_field.fallback_reason,
        sst_from_cache=sst_field.from_cache,
        ohc_from_cache=ohc_field.from_cache,
        output_files=output_files,
        warnings=warnings_list,
    )


def run_pipeline_for_candidate(
    candidate: StormCandidate,
    options: RenderOptions,
    settings: AppSettings | None = None,
    stage_cb: StageCallback | None = None,
) -> RenderResult:
    cfg = settings or AppSettings.load()
    cache = CacheManager(cfg.cache_dir)
    if stage_cb:
        stage_cb("track", 8, f"Loading best-track data for {candidate.name} ({candidate.year})...")
    track = load_storm_track(
        candidate=candidate,
        cache=cache,
        agency=options.agency,
        use_cache=options.use_cache,
        progress_cb=lambda m: stage_cb("track", 12, m) if stage_cb else None,
    )
    return run_pipeline_for_track(track=track, options=options, settings=cfg, stage_cb=stage_cb)


def run_pipeline_by_query(
    query: str,
    year: int | None,
    basin: str | None,
    options: RenderOptions,
    track_file: Path | None = None,
    settings: AppSettings | None = None,
    stage_cb: StageCallback | None = None,
) -> RenderResult:
    cfg = settings or AppSettings.load()
    if track_file is not None:
        if stage_cb:
            stage_cb("track", 10, f"Loading local track file {track_file.name}...")
        track = load_local_track(track_file, storm_name=query or None)
        return run_pipeline_for_track(track=track, options=options, settings=cfg, stage_cb=stage_cb)

    cache = CacheManager(cfg.cache_dir)
    if stage_cb:
        stage_cb("track", 5, f"Searching tracks for '{query}'...")
    candidates = search_storms(
        query=query,
        cache=cache,
        year=year,
        basin=basin,
        agency=options.agency,
        use_cache=options.use_cache,
        progress_cb=lambda m: stage_cb("track", 10, m) if stage_cb else None,
    )
    if not candidates:
        raise LookupError(
            f"No matching tropical cyclone found for query='{query}'"
            + (f", year={year}" if year else "")
            + (f", basin={basin}" if basin else "")
            + "."
        )
    return run_pipeline_for_candidate(
        candidate=candidates[0], options=options, settings=cfg, stage_cb=stage_cb
    )
