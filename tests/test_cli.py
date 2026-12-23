"""Offline CLI tests for validation, batch isolation and pipeline dispatch."""

import io
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from tc_ocean import cli
from tc_ocean.config import AppSettings


runner = CliRunner()


def test_windows_redirected_summary_uses_utf8(monkeypatch):
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding="gbk")
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    monkeypatch.setattr(cli, "sys", SimpleNamespace(platform="win32", stdout=stream, stderr=None))
    monkeypatch.setattr(cli, "app", lambda: stream.write("海温 °C • OHC kJ/cm²"))
    cli.main()
    stream.flush()
    assert buffer.getvalue().decode("utf-8") == "海温 °C • OHC kJ/cm²"


@pytest.fixture
def pipeline(tmp_path: Path, monkeypatch):
    settings = AppSettings(tmp_path, tmp_path / "cache", tmp_path / "output", tmp_path / ".env")
    monkeypatch.setattr(cli.AppSettings, "load", lambda: settings)
    run = Mock(return_value=SimpleNamespace(output_files=[tmp_path / "result.png"]))
    monkeypatch.setattr(cli, "run_pipeline_by_query", run)
    return run


def test_batch_continues_after_invalid_rows_and_failed_render(tmp_path: Path, pipeline) -> None:
    storms = tmp_path / "storms.csv"
    storms.write_text(
        "storm,year,lead_days,extent,agency,layout,ohc_source,lang\n"
        "BADYEAR,abc,,,,,,\n"
        "BADLEAD,,invalid,,,,,\n"
        "BADWIDTH,,,120 120 0 24,,,,\n"
        "SHORT,,,120 130 0,,,,\n"
        "BADAGENCY,,,,fake,,,\n"
        "BADLAYOUT,,,,,unknown,,\n"
        "BADSOURCE,,,,,,typo,\n"
        "BADLANG,,,,,,,invalid\n"
        ",2024,,,,,,\n"
        "MISS,2024,,,,,,\n"
        'YAGI,2024,0,"120,160,0,30",Tokyo, SEPARATE ,NOAA,ZH\n',
        encoding="utf-8-sig",
    )
    pipeline.side_effect = [LookupError("No match [/red]"), pipeline.return_value]
    result = runner.invoke(cli.app, ["batch", str(storms)])
    assert result.exit_code == 1
    assert "1/11 succeeded" in result.output
    assert "record 1)" in result.output
    assert "No match [/red]" in result.output
    assert [call.kwargs["query"] for call in pipeline.call_args_list] == ["MISS", "YAGI"]
    opts = pipeline.call_args.kwargs["options"]
    assert opts.agency == "jma"
    assert opts.lead_days == 0
    assert opts.extent == (120, 160, 0, 30)
    assert (opts.layout, opts.ohc_source, opts.lang) == ("separate", "noaa", "zh")


def test_batch_accepts_local_files_and_defaults(tmp_path: Path, pipeline) -> None:
    storms = tmp_path / "storms.csv"
    storms.write_text(
        'storm,track_file,watermark,prefix\n,local.csv,"first\nsecond",example\nYAGI,,,\n', encoding="utf-8"
    )
    result = runner.invoke(cli.app, ["batch", str(storms), "--dpi", "150", "-o", str(tmp_path)])
    assert result.exit_code == 0
    assert "2/2 succeeded" in result.output
    local, remote = [call.kwargs for call in pipeline.call_args_list]
    assert local["track_file"] == Path("local.csv")
    assert local["query"] == ""
    assert local["options"].watermark.splitlines() == ["first", "second"]
    assert local["options"].filename_prefix == "example"
    assert remote["track_file"] is None
    assert remote["query"] == "YAGI"
    opts = remote["options"]
    assert (opts.dpi, opts.output_dir, opts.agency, opts.lead_days) == (150, tmp_path, "usa", 2)


@pytest.mark.parametrize(
    "args",
    [
        ["search", "  "],
        ["search", "YAGI", "--agency", "typo"],
        ["plot", "YAGI", "--peak-time", "oops"],
        ["plot", "YAGI", "--peak-wind", "nan"],
        ["plot", "YAGI", "--lead-days", "-1"],
        ["plot", "YAGI", "--lead-days", "inf"],
        ["plot", "YAGI", "--extent", "120", "120", "0", "25"],
        ["plot", "YAGI", "--dpi", "0"],
        ["plot", "YAGI", "--prefix", "../storm"],
    ],
)
def test_invalid_arguments_do_not_search(args, monkeypatch) -> None:
    load = Mock(side_effect=AssertionError("Invalid CLI input must fail before loading settings."))
    monkeypatch.setattr(cli.AppSettings, "load", load)
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 2
    load.assert_not_called()


def test_local_plot_keeps_utc_override_and_reports_pipeline_error(pipeline) -> None:
    pipeline.side_effect = RuntimeError("Cannot load local track")
    result = runner.invoke(
        cli.app,
        [
            "plot", "Storm", "--track-file", "storm.dat", "--no-cache",
            "--peak-time", "2024-08-12T00:00:00+08:00", "--agency", "JTWC",
        ],
    )
    assert result.exit_code == 1
    assert "Cannot load local track" in result.output
    opts = pipeline.call_args.kwargs["options"]
    assert opts.peak_time == datetime(2024, 8, 11, 16, tzinfo=timezone.utc)
    assert opts.agency == "usa"
    assert not opts.use_cache
