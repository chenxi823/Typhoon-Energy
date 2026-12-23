"""FastAPI local Web Studio endpoint tests."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from tc_ocean.config import AppSettings
from tc_ocean.models import MapExtent, PeakInfo, PeakOceanStats, RenderResult, StormCandidate
from tc_ocean.web import server
from tc_ocean.web.server import create_app


@pytest.fixture(autouse=True)
def isolate_workspace(monkeypatch):
    monkeypatch.delenv("TC_OCEAN_CACHE_DIR", raising=False)
    monkeypatch.delenv("TC_OCEAN_OUTPUT_DIR", raising=False)


def test_web_api_health_cmems_and_validation(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("COPERNICUSMARINE_SERVICE_USERNAME", raising=False)
    monkeypatch.delenv("COPERNICUSMARINE_SERVICE_PASSWORD", raising=False)
    settings = AppSettings.load(project_root=tmp_path)
    app = create_app(settings=settings)
    client = TestClient(app)

    r_home = client.get("/")
    assert r_home.status_code == 200
    assert "tc-ocean Studio" in r_home.text

    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"

    r_save = client.post(
        "/api/cmems/credentials",
        json={"username": "demo_user", "password": "demo_password"},
    )
    assert r_save.status_code == 200
    assert r_save.json()["ok"] is True

    r_status = client.get("/api/cmems/status")
    assert r_status.status_code == 200
    assert r_status.json()["configured"] is True
    assert r_status.json()["source"] == "env"

    # Reject empty render request cleanly
    r_bad = client.post("/api/render", json={"layout": "vertical"})
    assert r_bad.status_code == 400


def test_web_api_search_case_insensitive_and_historical(tmp_path: Path, monkeypatch) -> None:
    sample_hist = (
        "SID,SEASON,NUMBER,BASIN,NAME,ISO_TIME,NATURE,LAT,LON,WMO_WIND,WMO_PRES,"
        "USA_ATCF_ID,USA_LAT,USA_LON,USA_WIND,USA_PRES,USA_STATUS,"
        "TOKYO_LAT,TOKYO_LON,TOKYO_WIND,TOKYO_PRES,CMA_LAT,CMA_LON,CMA_WIND,CMA_PRES\n"
        " ,Year, , , , , ,degrees_north,degrees_east,kts,mb, ,degrees_north,degrees_east,kts,mb,"
        " ,degrees_north,degrees_east,kts,mb,degrees_north,degrees_east,kts,mb\n"
        "2013306N07162,2013,93,WP,HAIYAN,2013-11-07 18:00:00,TS,10.6,127.0,125,895,"
        "WP312013,10.6,127.0,170,895,ST,10.6,127.0,125,895,10.6,127.0,150,890\n"
        "2018219N19130,2018,62,WP,YAGI,2018-08-11 00:00:00,TS,24.5,127.2,40,990,"
        "WP182018,24.5,127.2,45,990,TS,24.5,127.2,40,990,24.5,127.2,45,990\n"
        "2024245N14123,2024,66,WP,YAGI,2024-09-05 12:00:00,TS,19.3,113.8,105,915,"
        "WP122024,19.4,113.7,140,922,ST,19.3,113.8,105,915,19.4,113.8,132,915\n"
    )
    sample_recent = (
        "SID,SEASON,NUMBER,BASIN,NAME,ISO_TIME,NATURE,LAT,LON,WMO_WIND,WMO_PRES,"
        "USA_ATCF_ID,USA_LAT,USA_LON,USA_WIND,USA_PRES,USA_STATUS,"
        "TOKYO_LAT,TOKYO_LON,TOKYO_WIND,TOKYO_PRES,CMA_LAT,CMA_LON,CMA_WIND,CMA_PRES\n"
        " ,Year, , , , , ,degrees_north,degrees_east,kts,mb, ,degrees_north,degrees_east,kts,mb,"
        " ,degrees_north,degrees_east,kts,mb,degrees_north,degrees_east,kts,mb\n"
        "2024245N14123,2024,66,WP,YAGI,2024-09-05 12:00:00,TS,19.3,113.8,105,915,"
        "WP122024,19.4,113.7,140,922,ST,19.3,113.8,105,915,19.4,113.8,132,915\n"
    )

    settings = AppSettings.load(project_root=tmp_path)
    tracks_dir = settings.cache_dir / "tracks"
    tracks_dir.mkdir(parents=True, exist_ok=True)
    (tracks_dir / "ibtracs.since1980.list.v04r01.csv").write_text(sample_hist, encoding="utf-8")
    (tracks_dir / "ibtracs.last3years.list.v04r01.csv").write_text(sample_recent, encoding="utf-8")
    monkeypatch.setattr("tc_ocean.data.tracks._list_atcf_year_index", lambda *a, **k: [])
    monkeypatch.setattr("tc_ocean.data.tracks.fetch_atcf_track_by_id", lambda *a, **k: None)

    app = create_app(settings=settings)
    client = TestClient(app)

    for q in ("Haiyan", "haiyan", "hAiYaN 2013", "wp312013"):
        r = client.get("/api/search", params={"q": q})
        assert r.status_code == 200
        body = r.json()
        assert body["count"] == 1
        assert body["candidates"][0]["name"] == "HAIYAN"
        assert body["candidates"][0]["year"] == 2013

    r_yagi = client.get("/api/search", params={"q": "YaGi"})
    assert r_yagi.status_code == 200
    assert [c["year"] for c in r_yagi.json()["candidates"]] == [2024, 2018]


def test_render_invalid_options_rejected_before_queue(tmp_path, monkeypatch):
    run = Mock()
    monkeypatch.setattr(server, "run_pipeline_by_query", run)
    with TestClient(create_app(AppSettings.load(tmp_path))) as client:
        for invalid in (
            {"query": " "}, {"agency": "invalid"}, {"lead_days": -1},
            {"peak_time": "bad"}, {"extent": [120, 120, 0, 10]}, {"track_file": "other.json"},
        ):
            response = client.post("/api/render", json={"query": "YAGI", **invalid})
            assert response.status_code == 400, invalid
    run.assert_not_called()


def test_render_queue_and_terminal_events(tmp_path, monkeypatch):
    started, release, finished = Event(), Event(), Event()
    calls = []

    def render(query, options, settings, stage_cb, **kwargs):
        calls.append(query)
        if query == "SECOND":
            assert finished.is_set()
            raise RuntimeError("missing track")
        stage_cb("sst", 35, "sampling")
        started.set()
        assert release.wait(5)
        now = datetime(2024, 9, 5, tzinfo=timezone.utc)
        finished.set()
        return RenderResult(
            storm=StormCandidate("WP122024", query, 2024, "WP", "atcf", "JTWC", "Official"),
            peak=PeakInfo(now, 19, 113, 140, 922, "Official", now.date(), 0),
            stats=PeakOceanStats(30, 90),
            extent=MapExtent(110, 120, 15, 25),
            sst_source_label="SST", ohc_source_label="OHC", ohc_fallback_reason=None,
            sst_from_cache=True, ohc_from_cache=True,
            output_files=[settings.output_dir / f"{options.filename_suffix}.png"],
        )

    monkeypatch.setattr(server, "run_pipeline_by_query", render)
    monkeypatch.setattr(server, "MAX_PENDING_JOBS", 2)
    with TestClient(create_app(AppSettings.load(tmp_path))) as client:
        first = client.post("/api/render", json={"query": "YAGI"}).json()["job_id"]
        try:
            assert started.wait(5)
            assert client.get(f"/api/jobs/{first}").json()["percent"] == 35
            second = client.post("/api/render", json={"query": "SECOND"}).json()["job_id"]
            assert client.get(f"/api/jobs/{second}").json()["status"] == "queued"
            assert client.post("/api/render", json={"query": "THIRD"}).status_code == 429
        finally:
            release.set()

        for job_id, expected in ((first, "completed"), (second, "failed")):
            url = f"/api/jobs/{job_id}"
            events = client.get(f"{url}/events")
            assert events.headers["content-type"].startswith("text/event-stream")
            last = json.loads(events.text.strip().splitlines()[-1].removeprefix("data: "))
            assert last == client.get(url).json()
            assert last["status"] == expected
            if expected == "completed":
                assert last["result"]["files"][0]["name"] == f"{first}.png"
            else:
                assert last["error"] == "missing track"
        assert calls == ["YAGI", "SECOND"]


def test_output_only_serves_png_files(tmp_path):
    settings = AppSettings.load(tmp_path)
    (settings.output_dir / "plot.png").write_bytes(b"preview")
    (settings.output_dir / "notes.txt").write_text("notes", encoding="utf-8")
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/outputs/plot.png").content == b"preview"
        assert client.get("/api/outputs/notes.txt").status_code == 404
        assert client.get("/api/outputs/missing.png").status_code == 404
