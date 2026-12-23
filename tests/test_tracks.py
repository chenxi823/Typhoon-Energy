"""Unit tests for ATCF B-deck, local CSV, and IBTrACS track parsing."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

from tc_ocean.data.cache import CacheManager
from tc_ocean.data.tracks import (
    _ensure_ibtracs_sqlite,
    _ibtracs_catalog_spec,
    _ibtracs_group_to_track,
    _load_track_from_sqlite,
    _search_ibtracs_sqlite,
    _split_query_and_year,
    build_ibtracs_sqlite_index,
    load_local_track,
    load_storm_track,
    parse_atcf_bdeck_text,
    search_storms,
)
from tc_ocean.models import StormCandidate

SAMPLE_ATCF = """\
WP, 23, 2026101800,   , BEST,   0, 120N, 1450E,  65,  980, TY,  34, NEQ,  120,  100,   90,  110, 1008,  200,  25,   0,   0,   W,   0,    ,   0,   0,     CHAMPI, D,
WP, 23, 2026101800,   , BEST,   0, 120N, 1450E,  65,  980, TY,  50, NEQ,   60,   50,   45,   55, 1008,  200,  25,   0,   0,   W,   0,    ,   0,   0,     CHAMPI, D,
WP, 23, 2026102006,   , BEST,   0, 174N, 1314E, 160,  895, ST,  34, NEQ,  200,  180,  170,  190, 1006,  250,  15,   0,   0,   W,   0,    ,   0,   0,     CHAMPI, D,
WP, 23, 2026102006,   , BEST,   0, 174N, 1314E, 160,  892, ST,  64, NEQ,   70,   65,   60,   65, 1006,  250,  15,   0,   0,   W,   0,    ,   0,   0,     CHAMPI, D,
WP, 23, 2026102012,   , BEST,   0, 182N, 1300E, 160,  898, ST,  34, NEQ,  200,  180,  170,  190, 1006,  250,  15,   0,   0,   W,   0,    ,   0,   0,     CHAMPI, D,
"""


def test_parse_atcf_bdeck_deduplicates_wind_radii_and_parses_coords() -> None:
    track = parse_atcf_bdeck_text(SAMPLE_ATCF)
    assert track.candidate.storm_id == "WP232026"
    assert track.candidate.name == "CHAMPI"
    assert track.candidate.basin == "WP"
    assert track.candidate.source_label == "JTWC provisional B-deck"
    assert len(track.points) == 3

    p_peak = track.points[1]
    assert p_peak.time == datetime(2026, 10, 20, 6, 0, tzinfo=timezone.utc)
    assert p_peak.lat == pytest.approx(17.4)
    assert p_peak.lon == pytest.approx(131.4)
    assert p_peak.vmax_kt == pytest.approx(160.0)
    # Merged minimum MSLP across 34kt & 64kt radii lines
    assert p_peak.mslp_hpa == pytest.approx(892.0)


def test_parse_atcf_southern_and_western_hemisphere() -> None:
    sh_line = "SH, 05, 2025021412, , BEST, 0, 165S, 1752W, 115, 938, TY, 34, NEQ, 0, 0, 0, 0, 0, 0, 0, 0, 0, , 0, , 0, 0, GITA, D,\n"
    track = parse_atcf_bdeck_text(sh_line)
    assert track.candidate.name == "GITA"
    assert track.points[0].lat == pytest.approx(-16.5)
    assert track.points[0].lon == pytest.approx(-175.2)


def test_load_local_csv_track(tmp_path: Path) -> None:
    csv_file = tmp_path / "sample_tc.csv"
    csv_file.write_text(
        "time,lat,lon,vmax_kt,mslp_hpa\n"
        "2024-09-04T00:00:00Z,18.5,118.0,95,960\n"
        "2024-09-05T12:00:00Z,19.4,113.5,140,915\n",
        encoding="utf-8",
    )
    track = load_local_track(csv_file, storm_name="YAGI")
    assert track.candidate.name == "YAGI"
    assert track.candidate.source == "local"
    assert len(track.points) == 2
    assert track.points[1].vmax_kt == pytest.approx(140.0)


def test_local_csv_preserves_compact_times_and_ignores_bad_coordinates(tmp_path: Path) -> None:
    path = tmp_path / "storm.csv"
    path.write_text(
        "time,lat,lon,wind\n"
        "2024090400,18,130,70\n"
        "202409051230,19,128,80\n"
        "2024090600,91,126,90\n"
        "2024090700,20,inf,100\n",
        encoding="utf-8",
    )
    track = load_local_track(path)
    assert track.candidate.year == 2024
    assert [p.time for p in track.points] == [
        datetime(2024, 9, 4, tzinfo=timezone.utc),
        datetime(2024, 9, 5, 12, 30, tzinfo=timezone.utc),
    ]


def test_atcf_season_from_id_even_if_storm_starts_in_previous_year() -> None:
    track = parse_atcf_bdeck_text(
        "SH, 02, 2023101012, , BEST, 0, 165S, 1752W, 115, 938, TY",
        storm_id_hint="SH022024",
    )
    assert track.candidate.year == 2024
    assert track.points[0].time.year == 2023


def test_ibtracs_group_agency_selection() -> None:
    df = pd.DataFrame(
        [
            {
                "SID": "2024245N14123",
                "SEASON": "2024",
                "BASIN": "WP",
                "NAME": "YAGI",
                "ISO_TIME": "2024-09-05 12:00:00",
                "NATURE": "TS",
                "LAT": "19.3",
                "LON": "113.8",
                "WMO_WIND": "105",
                "WMO_PRES": "915",
                "USA_ATCF_ID": "WP122024",
                "USA_LAT": "19.4",
                "USA_LON": "113.7",
                "USA_WIND": "140",
                "USA_PRES": "922",
                "USA_STATUS": "ST",
                "TOKYO_LAT": "19.3",
                "TOKYO_LON": "113.8",
                "TOKYO_WIND": "105",
                "TOKYO_PRES": "915",
                "CMA_LAT": "19.4",
                "CMA_LON": "113.8",
                "CMA_WIND": "132",
                "CMA_PRES": "915",
            }
        ]
    )
    trk_usa = _ibtracs_group_to_track(df, agency="usa")
    assert trk_usa.candidate.storm_id == "WP122024"
    assert trk_usa.points[0].vmax_kt == pytest.approx(140.0)
    assert trk_usa.candidate.agency_label == "Official"

    trk_jma = _ibtracs_group_to_track(df, agency="jma")
    assert trk_jma.points[0].vmax_kt == pytest.approx(105.0)
    assert trk_jma.candidate.agency_label == "JMA"


SAMPLE_IBTRACS_CSV = """\
SID,SEASON,NUMBER,BASIN,NAME,ISO_TIME,NATURE,LAT,LON,WMO_WIND,WMO_PRES,USA_ATCF_ID,USA_LAT,USA_LON,USA_WIND,USA_PRES,USA_STATUS,TOKYO_LAT,TOKYO_LON,TOKYO_WIND,TOKYO_PRES,CMA_LAT,CMA_LON,CMA_WIND,CMA_PRES
 ,Year, , , , , ,degrees_north,degrees_east,kts,mb, ,degrees_north,degrees_east,kts,mb, ,degrees_north,degrees_east,kts,mb,degrees_north,degrees_east,kts,mb
2013306N07162,2013,93,WP,HAIYAN,2013-11-07 12:00:00,TS,10.2,129.1,125,895,WP312013,10.2,129.1,165,895,ST,10.2,129.1,125,895,10.2,129.1,145,890
2013306N07162,2013,93,WP,HAIYAN,2013-11-07 18:00:00,TS,10.6,127.0,125,895,WP312013,10.6,127.0,170,895,ST,10.6,127.0,125,895,10.6,127.0,150,890
2018219N19130,2018,62,WP,YAGI,2018-08-11 00:00:00,TS,24.5,127.2,40,990,WP182018,24.5,127.2,45,990,TS,24.5,127.2,40,990,24.5,127.2,45,990
2024245N14123,2024,66,WP,YAGI,2024-09-05 12:00:00,TS,19.3,113.8,105,915,WP122024,19.4,113.7,140,922,ST,19.3,113.8,105,915,19.4,113.8,132,915
2024298N13144,2024,80,WP,KONG-REY,2024-10-30 12:00:00,TS,20.2,124.2,100,925,WP232024,20.2,124.2,130,928,TY,20.2,124.2,100,925,20.2,124.2,115,925
"""

SAMPLE_IBTRACS_RECENT_CSV = """\
SID,SEASON,NUMBER,BASIN,NAME,ISO_TIME,NATURE,LAT,LON,WMO_WIND,WMO_PRES,USA_ATCF_ID,USA_LAT,USA_LON,USA_WIND,USA_PRES,USA_STATUS,TOKYO_LAT,TOKYO_LON,TOKYO_WIND,TOKYO_PRES,CMA_LAT,CMA_LON,CMA_WIND,CMA_PRES
 ,Year, , , , , ,degrees_north,degrees_east,kts,mb, ,degrees_north,degrees_east,kts,mb, ,degrees_north,degrees_east,kts,mb,degrees_north,degrees_east,kts,mb
2024245N14123,2024,66,WP,YAGI,2024-09-05 12:00:00,TS,19.3,113.8,105,915,WP122024,19.4,113.7,140,922,ST,19.3,113.8,105,915,19.4,113.8,132,915
"""


def test_split_query_and_year() -> None:
    assert _split_query_and_year("haiyan 2013", None) == ("HAIYAN", 2013)
    assert _split_query_and_year("2018 mangkhut", None) == ("MANGKHUT", 2018)
    assert _split_query_and_year("WP122024", None) == ("WP122024", None)
    assert _split_query_and_year("2013306N07162", None) == ("2013306N07162", None)
    assert _split_query_and_year("haiyan 2013", 2007) == ("HAIYAN 2013", 2007)


def test_sqlite_index_search_and_load(tmp_path: Path) -> None:
    csv_path = tmp_path / "ibtracs.since1980.list.v04r01.csv"
    csv_path.write_text(SAMPLE_IBTRACS_CSV, encoding="utf-8")
    db_path = build_ibtracs_sqlite_index(csv_path, tmp_path / "ibtracs.sqlite")

    hits = _search_ibtracs_sqlite(db_path, query="HAIYAN", year=None, norm_basin="", agency="usa")
    assert len(hits) == 1
    assert hits[0].year == 2013
    assert hits[0].storm_id == "WP312013"
    assert hits[0].max_wind_kt == pytest.approx(170.0)

    hits_jma = _search_ibtracs_sqlite(db_path, query="WP312013", year=None, norm_basin="WP", agency="jma")
    assert len(hits_jma) == 1
    assert hits_jma[0].max_wind_kt == pytest.approx(125.0)
    assert hits_jma[0].agency_label == "JMA"

    # Hyphen-insensitive name lookup
    hits_hyphen = _search_ibtracs_sqlite(db_path, query="KONG REY", year=None, norm_basin="", agency="usa")
    assert len(hits_hyphen) == 1
    assert hits_hyphen[0].name == "KONG-REY"

    trk = _load_track_from_sqlite(db_path, sid="2013306N07162", agency="usa")
    assert trk is not None
    assert len(trk.points) == 2
    assert trk.points[-1].vmax_kt == pytest.approx(170.0)


def test_csv_index_keeps_north_atlantic_and_uses_one_agency_per_storm(tmp_path: Path) -> None:
    cache = CacheManager(tmp_path / "cache")
    source = cache.track_path("ibtracs.last3years.list.v04r01.csv")
    source.write_text(
        "SID,SEASON,BASIN,NAME,ISO_TIME,LAT,LON,TOKYO_WIND,TOKYO_PRES,WMO_WIND,WMO_PRES\n"
        ",Year,,,,,,kt,mb,kt,mb\n"
        "A,2024,WP,TEST,2024-09-04 00:00:00,18,130,,,135,935\n"
        "A,2024,WP,TEST,2024-09-05 00:00:00,19,128,40,,45,990\n"
        "B,2024,NA,MILTON,2024-10-07 00:00:00,22,-91,,970,155,895\n",
        encoding="utf-8",
    )
    # Simulate an existing pre-fix SQLite index which lost the literal "NA".
    source.with_suffix(".sqlite").write_bytes(b"outdated")
    db = _ensure_ibtracs_sqlite("IBTrACS.last3years.v04r01.nc", 3600, cache)

    [hit] = _search_ibtracs_sqlite(db, "TEST", 2024, "WP", "tokyo")
    track = _load_track_from_sqlite(db, "a", "jma")
    assert track is not None
    assert hit.agency_label == track.candidate.agency_label == "JMA"
    assert hit.max_wind_kt == track.candidate.max_wind_kt == 40
    assert hit.min_pressure_hpa is track.candidate.min_pressure_hpa is None
    assert track.points[0].vmax_kt is None

    [fallback] = _search_ibtracs_sqlite(db, "MILTON", 2024, "NA", "jma")
    track = _load_track_from_sqlite(db, "B", "jma")
    assert track is not None
    assert fallback.agency_label == track.candidate.agency_label == "WMO"
    assert fallback.source_label == track.candidate.source_label
    assert "WMO" in fallback.source_label
    assert fallback.max_wind_kt == track.candidate.max_wind_kt == 155
    assert fallback.min_pressure_hpa == track.candidate.min_pressure_hpa == 895


def test_direct_id_honors_filters_and_agency(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = CacheManager(tmp_path / "cache")
    source = cache.track_path("ibtracs.since1980.list.v04r01.csv")
    source.write_text(SAMPLE_IBTRACS_CSV, encoding="utf-8")
    atcf = parse_atcf_bdeck_text("WP, 31, 2013110718, , BEST, 0, 106N, 1270E, 170, 895, ST")
    monkeypatch.setattr("tc_ocean.data.tracks.fetch_atcf_track_by_id", lambda *a, **k: atcf)
    assert search_storms("WP312013", cache, year=2014) == []
    assert search_storms("WP312013", cache, basin="NA") == []
    [direct] = search_storms("WP312013", cache, basin="WP", agency="jtwc")
    assert direct.source == "atcf"

    def fail_network(*args, **kwargs):
        pytest.fail("Non-USA searches should not access ATCF")

    monkeypatch.setattr("tc_ocean.data.tracks.fetch_atcf_track_by_id", fail_network)
    monkeypatch.setattr("tc_ocean.data.tracks._list_atcf_year_index", fail_network)
    cache.track_path("ibtracs.last3years.list.v04r01.csv").write_text(
        SAMPLE_IBTRACS_RECENT_CSV, encoding="utf-8"
    )
    [jma] = search_storms("wp312013", cache, agency="jma")
    assert jma.agency_label == "JMA"
    assert jma.max_wind_kt == 125
    [cma] = search_storms("HAIYAN", cache, agency="sti")
    assert cma.agency_label == "CMA"
    assert cma.max_wind_kt == 150
    for query in ("%", "_"):
        assert search_storms(query, cache, year=2013) == []
    with pytest.raises(ValueError, match="non-empty"):
        search_storms("  ", cache)
    with pytest.raises(ValueError, match="agency"):
        search_storms("HAIYAN", cache, agency="invalid")


def test_atcf_fallback_matches_exact_id_and_rejects_similar_name(tmp_path: Path) -> None:
    cache = CacheManager(tmp_path / "cache")
    cache.track_path("ibtracs.since1980.list.v04r01.csv").write_text(
        SAMPLE_IBTRACS_CSV, encoding="utf-8"
    )
    candidate = StormCandidate(
        storm_id="WP312013", name="HAI", year=2013, basin="WP",
        source="atcf", source_label="JTWC", agency_label="Official",
    )
    track = load_storm_track(candidate, cache, agency="jma")
    assert track.candidate.name == "HAIYAN"
    candidate.storm_id = "WP992013"
    with pytest.raises(ValueError, match="Could not load track"):
        load_storm_track(candidate, cache, agency="jma")


def test_rolling_catalog_excludes_incomplete_boundary_season() -> None:
    year = datetime.now(timezone.utc).year
    assert "since1980" in _ibtracs_catalog_spec(year - 3, None)[0]
    assert "last3years" in _ibtracs_catalog_spec(year - 2, None)[0]


def test_cross_basin_search_finds_either_basin_and_displays_first_fix(tmp_path: Path) -> None:
    csv = tmp_path / "storm.csv"
    csv.write_text(
        "SID,SEASON,BASIN,NAME,ISO_TIME,LAT,LON,USA_WIND\n"
        ",Year,,,,,,kt\n"
        "A,2024,EP,TEST,2024-09-01 00:00:00,12,-179,40\n"
        "A,2024,WP,TEST,2024-09-02 00:00:00,13,179,45\n", encoding="utf-8"
    )
    db = build_ibtracs_sqlite_index(csv, tmp_path / "tracks.sqlite")
    track = _load_track_from_sqlite(db, "A", "usa")
    assert track is not None
    for basin in ("EP", "WP", ""):
        [hit] = _search_ibtracs_sqlite(db, "TEST", 2024, basin, "usa")
        assert hit.basin == track.candidate.basin == "EP"
    assert not _search_ibtracs_sqlite(db, "TEST", 2024, "NA", "usa")


def test_search_storms_merges_recent_and_historical_for_recycled_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = CacheManager(tmp_path / "cache")
    (cache.tracks_dir / "ibtracs.since1980.list.v04r01.csv").write_text(
        SAMPLE_IBTRACS_CSV, encoding="utf-8"
    )
    (cache.tracks_dir / "ibtracs.last3years.list.v04r01.csv").write_text(
        SAMPLE_IBTRACS_RECENT_CSV, encoding="utf-8"
    )
    # Neither broad scans nor direct WP312013 lookups should use the network.
    monkeypatch.setattr("tc_ocean.data.tracks._list_atcf_year_index", lambda *a, **k: [])
    monkeypatch.setattr("tc_ocean.data.tracks.fetch_atcf_track_by_id", lambda *a, **k: None)

    cands = search_storms("YAGI", cache=cache, year=None)
    years = [c.year for c in cands]
    assert years == [2024, 2018]
    assert len(cands) == 2  # deduplicated 2024 SID across last3years + since1980

    # Mixed-case, lowercase, fullwidth, and ATCF/SID case-insensitive lookups
    for q in ("yagi", "YaGi", "YAGI", "Ｙａｇｉ"):
        res_q = search_storms(q, cache=cache, year=None)
        assert [c.year for c in res_q] == [2024, 2018]

    for q in ("Haiyan 2013", "haiyan 2013", "wp312013", "Wp312013", "2013306n07162"):
        res_h = search_storms(q, cache=cache)
        assert len(res_h) == 1
        assert res_h[0].year == 2013
        assert res_h[0].storm_id == "WP312013"

    res_kr = search_storms("Kong Rey", cache=cache)
    assert len(res_kr) == 1
    assert res_kr[0].name == "KONG-REY"


def test_search_storms_surfaces_error_when_historical_catalog_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = CacheManager(tmp_path / "cache")
    (cache.tracks_dir / "ibtracs.last3years.list.v04r01.csv").write_text(
        SAMPLE_IBTRACS_RECENT_CSV, encoding="utf-8"
    )
    monkeypatch.setattr("tc_ocean.data.tracks._list_atcf_year_index", lambda *a, **k: [])

    real_ensure = __import__("tc_ocean.data.tracks", fromlist=["_ensure_ibtracs_sqlite"])._ensure_ibtracs_sqlite

    def fake_ensure(filename: str, *args, **kwargs):
        if "since1980" in filename:
            raise RuntimeError("simulated network timeout")
        return real_ensure(filename, *args, **kwargs)

    monkeypatch.setattr("tc_ocean.data.tracks._ensure_ibtracs_sqlite", fake_ensure)

    with pytest.raises(RuntimeError, match="simulated network timeout"):
        search_storms("HAIYAN", cache=cache, year=None)


@pytest.mark.parametrize("folder", ["cache", "气旋 路径"])
def test_build_sqlite_index_from_netcdf(tmp_path: Path, folder: str) -> None:
    import netCDF4 as nc
    import numpy as np

    nc_path = tmp_path / "IBTrACS.since1980.v04r01.nc"
    with nc.Dataset(str(nc_path), "w") as ds:
        ds.createDimension("storm", 1)
        ds.createDimension("date_time", 4)
        ds.createDimension("charsn", 13)
        ds.createDimension("char128", 128)
        ds.createDimension("char2", 2)
        ds.createDimension("niso", 19)
        ds.createDimension("char32", 32)

        def _put_s(name: str, dims: tuple[str, ...], text_vals) -> None:
            v = ds.createVariable(name, "S1", dims)
            arr = nc.stringtochar(np.array(text_vals, dtype=f"S{len(ds.dimensions[dims[-1]])}"))
            v[:] = arr

        _put_s("sid", ("storm", "charsn"), ["2018250N12170"])
        _put_s("name", ("storm", "char128"), ["MANGKHUT"])
        v_season = ds.createVariable("season", "i2", ("storm",))
        v_season[:] = [2018]
        v_nobs = ds.createVariable("numobs", "i2", ("storm",))
        v_nobs[:] = [2]

        _put_s("basin", ("storm", "date_time", "char2"), [["WP", "WP", "", ""]])
        _put_s(
            "iso_time",
            ("storm", "date_time", "niso"),
            [["2018-09-14 06:00:00", "2018-09-14 12:00:00", "", ""]],
        )
        _put_s("nature", ("storm", "date_time", "char2"), [["TS", "TS", "", ""]])
        _put_s("usa_status", ("storm", "date_time", "char2"), [["ST", "ST", "", ""]])
        _put_s("usa_atcf_id", ("storm", "date_time", "char32"), [["WP262018", "WP262018", "", ""]])

        for vname, vals in [
            ("lat", [16.5, 17.2]),
            ("lon", [125.0, 123.6]),
            ("usa_lat", [16.5, 17.2]),
            ("usa_lon", [125.0, 123.6]),
            ("usa_wind", [150.0, 155.0]),
            ("usa_pres", [905.0, 902.0]),
            ("wmo_wind", [110.0, 110.0]),
            ("wmo_pres", [905.0, 905.0]),
        ]:
            v = ds.createVariable(vname, "f4", ("storm", "date_time"), fill_value=-9999.0)
            v[0, :2] = vals

    catalog = tmp_path / folder
    catalog.mkdir()
    nc_path = nc_path.rename(catalog / nc_path.name)
    db_path = build_ibtracs_sqlite_index(nc_path, catalog / "ibtracs_nc.sqlite")
    hits = _search_ibtracs_sqlite(db_path, query="Mangkhut", year=None, norm_basin="", agency="usa")
    assert len(hits) == 1
    assert hits[0].name == "MANGKHUT"
    assert hits[0].year == 2018
    assert hits[0].storm_id == "WP262018"
    assert hits[0].max_wind_kt == pytest.approx(155.0)

    trk = _load_track_from_sqlite(db_path, sid="2018250n12170", agency="usa")
    assert trk is not None
    assert len(trk.points) == 2
    assert trk.points[-1].vmax_kt == pytest.approx(155.0)
