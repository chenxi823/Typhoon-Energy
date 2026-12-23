"""FastAPI backend server for the tc-ocean local interactive studio."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from tc_ocean import __version__
from tc_ocean.config import AppSettings
from tc_ocean.core.analysis import format_lat_lon, parse_peak_time
from tc_ocean.core.extent import validate_manual_extent
from tc_ocean.core.pipeline import run_pipeline_by_query, run_pipeline_for_candidate
from tc_ocean.data.cache import CacheManager
from tc_ocean.data.tracks import search_storms
from tc_ocean.models import (
    Language, LayoutMode, OhcSourcePref, RenderOptions, StormCandidate, TrackSourceKind,
    normalize_agency,
)

STATIC_DIR = Path(__file__).parent / "static"
MAX_PENDING_JOBS = 8
MAX_FINISHED_JOBS = 64


class CmemsCredRequest(BaseModel):
    username: str = Field(..., min_length=1)
    password: str = Field(..., min_length=1)


class CandidatePayload(BaseModel):
    storm_id: str
    name: str
    year: int
    basin: str
    source: TrackSourceKind
    source_label: str
    agency_label: str = "Official"
    max_wind_kt: float | None = None
    min_pressure_hpa: float | None = None
    start_time: str | None = None
    end_time: str | None = None
    atcf_url: str | None = None
    ibtracs_sid: str | None = None
    local_path: str | None = None


class RenderRequest(BaseModel):
    candidate: CandidatePayload | None = None
    query: str | None = None
    year: int | None = None
    basin: str | None = None
    track_file: str | None = None
    layout: LayoutMode = "vertical"
    lang: Language = "en"
    lead_days: float = 2.0
    ohc_source: OhcSourcePref = "auto"
    agency: str = "usa"
    extent: list[float] | None = None
    legend_loc: str = "auto"
    watermark: str | None = None
    reanalysis: str | None = None
    peak_time: str | None = None
    peak_wind_kt: float | None = None
    dpi: int = Field(default=300, ge=100, le=600)
    use_cache: bool = True


def _serialize_candidate(c: StormCandidate) -> dict[str, Any]:
    return {
        "storm_id": c.storm_id,
        "name": c.name,
        "year": c.year,
        "basin": c.basin,
        "source": c.source,
        "source_label": c.source_label,
        "agency_label": c.agency_label,
        "max_wind_kt": c.max_wind_kt,
        "min_pressure_hpa": c.min_pressure_hpa,
        "start_time": c.start_time.isoformat() if c.start_time else None,
        "end_time": c.end_time.isoformat() if c.end_time else None,
        "atcf_url": c.atcf_url,
        "ibtracs_sid": c.ibtracs_sid,
        "local_path": c.local_path,
    }


def _deserialize_candidate(p: CandidatePayload) -> StormCandidate:
    return StormCandidate(
        storm_id=p.storm_id,
        name=p.name,
        year=p.year,
        basin=p.basin,
        source=p.source,
        source_label=p.source_label,
        agency_label=p.agency_label,
        max_wind_kt=p.max_wind_kt,
        min_pressure_hpa=p.min_pressure_hpa,
        start_time=datetime.fromisoformat(p.start_time) if p.start_time else None,
        end_time=datetime.fromisoformat(p.end_time) if p.end_time else None,
        # Resolve the public B-deck from its ID. A client-supplied URL is not a data source.
        ibtracs_sid=p.ibtracs_sid,
    )


def _render_options(req: RenderRequest, output_dir: Path) -> RenderOptions:
    extent = None
    if req.extent is not None:
        if len(req.extent) != 4:
            raise ValueError("extent must have exactly 4 numbers [W, E, S, N].")
        w, e, s, n = req.extent
        extent = (w, e, s, n)
        validate_manual_extent(extent)
    return RenderOptions(
        layout=req.layout,
        lang=req.lang,
        lead_days=req.lead_days,
        ohc_source=req.ohc_source,
        agency=req.agency,
        extent=extent,
        legend_loc=req.legend_loc,
        watermark=(req.watermark or "").strip() or None,
        reanalysis=(req.reanalysis or "").strip() or None,
        peak_time=parse_peak_time(req.peak_time),
        peak_wind_kt=req.peak_wind_kt,
        dpi=req.dpi,
        use_cache=req.use_cache,
        output_dir=output_dir,
    )


def create_app(settings: AppSettings | None = None) -> FastAPI:
    cfg = settings or AppSettings.load()
    cache = CacheManager(cfg.cache_dir)
    # Render jobs share Matplotlib and Cartopy process state. Run one at a time
    # while keeping search, status and progress endpoints responsive.
    renderer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tc-render")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            yield
        finally:
            renderer.shutdown(wait=True, cancel_futures=True)

    app = FastAPI(title="tc-ocean Studio", version=__version__, lifespan=lifespan)

    jobs: dict[str, dict[str, Any]] = {}
    jobs_lock = threading.Lock()

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        index_html = STATIC_DIR / "index.html"
        if not index_html.exists():
            return HTMLResponse("<h1>tc-ocean Web Studio</h1><p>Static UI not found.</p>")
        return HTMLResponse(index_html.read_text(encoding="utf-8"))

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.get("/api/cmems/status")
    def cmems_status() -> dict[str, Any]:
        configured, source = cfg.has_cmems_credentials()
        return {
            "configured": configured,
            "source": source,
            "cache_dir": str(cfg.cache_dir),
            "output_dir": str(cfg.output_dir),
        }

    @app.post("/api/cmems/credentials")
    def save_cmems_credentials(req: CmemsCredRequest) -> dict[str, Any]:
        try:
            env_path = cfg.save_cmems_to_env(req.username, req.password)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "saved_to": str(env_path), "source": "env"}

    @app.get("/api/search")
    def api_search(
        q: str = Query(..., min_length=1),
        year: int | None = Query(default=None),
        basin: str | None = Query(default=None),
        agency: str = Query(default="usa"),
        use_cache: bool = Query(default=True),
    ) -> dict[str, Any]:
        if not q.strip():
            raise HTTPException(status_code=400, detail="Provide a non-empty search query.")
        try:
            agency = normalize_agency(agency)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            cands = search_storms(
                query=q,
                cache=cache,
                year=year,
                basin=basin,
                agency=agency,
                use_cache=use_cache,
            )
            return {
                "query": q,
                "count": len(cands),
                "candidates": [_serialize_candidate(c) for c in cands[:80]],
            }
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    @app.post("/api/render")
    def api_render(req: RenderRequest) -> dict[str, str]:
        query = (req.query or "").strip()
        track_path = (req.track_file or "").strip()
        if not track_path and req.candidate and req.candidate.source == "local":
            track_path = (req.candidate.local_path or "").strip()
            query = req.candidate.name
            if not track_path:
                raise HTTPException(status_code=400, detail="Local candidate requires a track file.")
        if req.candidate is None and not query and not track_path:
            raise HTTPException(status_code=400, detail="Provide candidate, query, or track_file.")
        if track_path and Path(track_path).suffix.lower() not in {".csv", ".dat", ".txt", ".gz"}:
            raise HTTPException(status_code=400, detail="Use a .csv, .dat, .txt or .gz track file.")
        try:
            opts = _render_options(req, cfg.output_dir)
            cand = _deserialize_candidate(req.candidate) if req.candidate and not track_path else None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        job_id = uuid.uuid4().hex[:12]
        opts.filename_suffix = job_id
        with jobs_lock:
            finished = [key for key, job in jobs.items() if job["status"] in ("completed", "failed")]
            if len(jobs) - len(finished) >= MAX_PENDING_JOBS:
                raise HTTPException(status_code=429, detail="Render queue is full. Try again later.")
            for key in finished[:-MAX_FINISHED_JOBS]:
                del jobs[key]
            jobs[job_id] = {
                "job_id": job_id,
                "status": "queued",
                "stage": "queued",
                "percent": 0,
                "message": "Queued render job...",
                "result": None,
                "error": None,
            }

        def update_job(stage: str, pct: int, msg: str) -> None:
            with jobs_lock:
                job = jobs[job_id]
                job.update({"stage": stage, "percent": max(pct, job["percent"]), "message": msg})

        def worker() -> None:
            try:
                with jobs_lock:
                    jobs[job_id].update(status="running", stage="init", percent=2, message="Starting render...")
                if cand is not None:
                    res = run_pipeline_for_candidate(cand, opts, settings=cfg, stage_cb=update_job)
                else:
                    res = run_pipeline_by_query(
                        query=query,
                        year=req.year,
                        basin=req.basin,
                        options=opts,
                        track_file=Path(track_path) if track_path else None,
                        settings=cfg,
                        stage_cb=update_job,
                    )

                payload = {
                    "storm": _serialize_candidate(res.storm),
                    "peak": {
                        "time": res.peak.time.isoformat(),
                        "lat": res.peak.lat,
                        "lon": res.peak.lon,
                        "coord_label": format_lat_lon(res.peak.lat, res.peak.lon),
                        "vmax_kt": res.peak.vmax_kt,
                        "mslp_hpa": res.peak.mslp_hpa,
                        "target_date": res.peak.target_date.isoformat(),
                        "lead_hours": res.peak.lead_hours,
                    },
                    "stats": asdict(res.stats),
                    "extent": {
                        "west": res.extent.west,
                        "east": res.extent.east,
                        "south": res.extent.south,
                        "north": res.extent.north,
                        "central_longitude": res.extent.central_longitude,
                    },
                    "sst_source_label": res.sst_source_label,
                    "ohc_source_label": res.ohc_source_label,
                    "ohc_fallback_reason": res.ohc_fallback_reason,
                    "sst_from_cache": res.sst_from_cache,
                    "ohc_from_cache": res.ohc_from_cache,
                    "warnings": res.warnings,
                    "files": [
                        {
                            "name": p.name,
                            "url": f"/api/outputs/{p.name}?t={int(datetime.now().timestamp() * 1000)}",
                            "path": str(p),
                        }
                        for p in res.output_files
                    ],
                }
                with jobs_lock:
                    jobs[job_id].update(
                        {
                            "status": "completed",
                            "stage": "done",
                            "percent": 100,
                            "message": "Render completed.",
                            "result": payload,
                        }
                    )
            except Exception as exc:
                with jobs_lock:
                    jobs[job_id].update(
                        {
                            "status": "failed",
                            "stage": "error",
                            "message": str(exc),
                            "error": str(exc),
                        }
                    )

        renderer.submit(worker)
        return {"job_id": job_id}

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str) -> dict[str, Any]:
        with jobs_lock:
            job = jobs.get(job_id)
            if job is None:
                raise HTTPException(status_code=404, detail="Job not found.")
            return dict(job)

    @app.get("/api/jobs/{job_id}/events")
    async def stream_job_events(job_id: str) -> StreamingResponse:
        with jobs_lock:
            # Hold the job itself so a slow stream can finish after history eviction.
            job = jobs.get(job_id)
            if job is None:
                raise HTTPException(status_code=404, detail="Job not found.")

        async def event_generator():
            last_snapshot = ""
            while True:
                with jobs_lock:
                    snap = dict(job)
                encoded = json.dumps(snap, ensure_ascii=False)
                if encoded != last_snapshot:
                    yield f"data: {encoded}\n\n"
                    last_snapshot = encoded
                if snap["status"] in ("completed", "failed"):
                    break
                await asyncio.sleep(0.25)

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
        )

    @app.get("/api/outputs/{filename}")
    def get_output_file(filename: str) -> FileResponse:
        safe = Path(filename).name
        target = (cfg.output_dir / safe).resolve()
        if target.suffix.lower() != ".png" or target.parent != cfg.output_dir.resolve() or not target.is_file():
            raise HTTPException(status_code=404, detail="Output file not found.")
        return FileResponse(target, media_type="image/png", filename=safe)

    @app.post("/api/open-output-dir")
    def open_output_dir() -> dict[str, Any]:
        folder = cfg.output_dir.resolve()
        folder.mkdir(parents=True, exist_ok=True)
        try:
            if sys.platform == "win32":
                os.startfile(str(folder))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(folder)])
            else:
                subprocess.Popen(["xdg-open", str(folder)])
            return {"ok": True, "path": str(folder)}
        except Exception as exc:
            return {"ok": False, "path": str(folder), "error": str(exc)}

    return app
