"""Command-line interface for tc-ocean."""

from __future__ import annotations

import csv
import io
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any, Optional, cast, get_args

import typer
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.prompt import Confirm, IntPrompt, Prompt
from rich.table import Table

from tc_ocean import __version__
from tc_ocean.config import AppSettings
from tc_ocean.core.analysis import format_lat_lon, parse_peak_time
from tc_ocean.core.extent import validate_manual_extent
from tc_ocean.core.pipeline import run_pipeline_by_query, run_pipeline_for_candidate
from tc_ocean.data.cache import CacheManager
from tc_ocean.data.tracks import search_storms
from tc_ocean.models import (
    Language,
    LayoutMode,
    OhcSourcePref,
    RenderOptions,
    StormCandidate,
    normalize_agency,
)

app = typer.Typer(
    name="tc-ocean",
    help="Automated Tropical Cyclone Track, Background SST (NOAA OISST v2.1), and OHC (GLO12 / NOAA TCHP) toolkit.",
    add_completion=False,
    no_args_is_help=False,
)
console = Console()


def _validate_target(storm: str, year: int | None, track_file: Path | None = None) -> None:
    if not storm and track_file is None:
        raise ValueError("Provide a storm name/ID or a local track file.")
    if year is not None and not 1 <= year <= 9999:
        raise ValueError("Invalid year. Use a year between 1 and 9999.")


def _render_options(
    *,
    layout: str,
    lang: str,
    ohc_source: str,
    agency: str,
    lead_days: float,
    dpi: int,
    extent: tuple[float, float, float, float] | None,
    peak_wind_kt: float | None = None,
    **other: Any,
) -> RenderOptions:
    """Validate both CLI flags and CSV fields before any track or ocean requests."""
    layout, lang, ohc_source = layout.strip().lower(), lang.strip().lower(), ohc_source.strip().lower()
    for name, value, choices in (
        ("layout", layout, get_args(LayoutMode)),
        ("lang", lang, get_args(Language)),
        ("ohc-source", ohc_source, get_args(OhcSourcePref)),
    ):
        if value not in choices:
            raise ValueError(f"Invalid --{name} '{value}'. Choose from {', '.join(choices)}.")
    if extent is not None:
        validate_manual_extent(extent)
    return RenderOptions(
        layout=cast(LayoutMode, layout),
        lang=cast(Language, lang),
        ohc_source=cast(OhcSourcePref, ohc_source),
        agency=agency,
        lead_days=lead_days,
        dpi=dpi,
        extent=extent,
        peak_wind_kt=peak_wind_kt,
        **other,
    )


def _render_candidates_table(candidates: list[StormCandidate], title: str = "Matching Tropical Cyclones") -> None:
    table = Table(title=title, show_lines=False)
    table.add_column("#", style="cyan", justify="right")
    table.add_column("Storm ID", style="bold")
    table.add_column("Name", style="green")
    table.add_column("Year", justify="right")
    table.add_column("Basin", justify="center")
    table.add_column("Vmax (kt)", justify="right")
    table.add_column("Min P (hPa)", justify="right")
    table.add_column("Period (UTC)")
    table.add_column("Source", style="dim")

    for idx, c in enumerate(candidates, start=1):
        vmax = f"{c.max_wind_kt:.0f}" if c.max_wind_kt is not None else "-"
        pres = f"{c.min_pressure_hpa:.0f}" if c.min_pressure_hpa is not None else "-"
        period = (
            f"{c.start_time.strftime('%Y-%m-%d')} to {c.end_time.strftime('%Y-%m-%d')}"
            if c.start_time and c.end_time
            else "-"
        )
        table.add_row(
            str(idx),
            c.storm_id,
            c.name,
            str(c.year),
            c.basin,
            vmax,
            pres,
            period,
            c.source_label,
        )
    console.print(table)


@app.callback(invoke_without_command=True)
def root_callback(
    ctx: typer.Context,
    version: bool = typer.Option(False, "--version", "-V", help="Show version and exit."),
) -> None:
    if version:
        console.print(f"tc-ocean {__version__}")
        raise typer.Exit()
    if ctx.invoked_subcommand is None:
        console.print(
            Panel.fit(
                "[bold cyan]tc-ocean[/bold cyan] — Tropical Cyclone Track, SST & OHC Visualizer\n\n"
                "Commands:\n"
                "  [bold]tc-ocean plot CHAMPI 2026[/bold]     Fetch & render vertical SST + OHC composite\n"
                "  [bold]tc-ocean search YAGI[/bold]          Search matching cyclones across ATCF & IBTrACS\n"
                "  [bold]tc-ocean ui[/bold]                   Launch local Web studio in browser\n"
                "  [bold]tc-ocean batch storms.csv[/bold]     Batch render from CSV list\n"
                "  [bold]tc-ocean setup-cmems[/bold]          Configure free Copernicus Marine GLO12 account\n\n"
                "Run [bold]tc-ocean --help[/bold] for full CLI options.",
                title=f"v{__version__}",
            )
        )


@app.command()
def search(
    query: str = typer.Argument(..., help="Storm name (e.g. CHAMPI, YAGI), ATCF ID (WP232026), or IBTrACS SID."),
    year: Optional[int] = typer.Option(None, "--year", "-y", help="Filter by season year."),
    basin: Optional[str] = typer.Option(None, "--basin", "-b", help="Filter by basin (WP, NA, EP, NI, SI, SP)."),
    agency: str = typer.Option("usa", "--agency", help="Intensity agency: usa, jma, cma, wmo."),
    no_cache: bool = typer.Option(False, "--no-cache", help="Force refresh remote catalogs."),
) -> None:
    """Search for matching tropical cyclones across ATCF B-decks and IBTrACS."""
    query = query.strip()
    try:
        _validate_target(query, year)
        agency = normalize_agency(agency)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    settings = AppSettings.load()
    cache = CacheManager(settings.cache_dir)
    try:
        with console.status(f"[cyan]Searching for '{escape(query)}'...[/cyan]") as status:
            candidates = search_storms(
                query=query,
                cache=cache,
                year=year,
                basin=basin,
                agency=agency,
                use_cache=not no_cache,
                progress_cb=lambda m: status.update(f"[cyan]{m}[/cyan]"),
            )
    except Exception as exc:
        console.print(f"[bold red]Failed:[/bold red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc
    if not candidates:
        console.print(f"[yellow]No tropical cyclones matched '{escape(query)}'.[/yellow]")
        raise typer.Exit(code=1)
    _render_candidates_table(candidates[:25])


@app.command()
def plot(
    storm: str = typer.Argument("", help="Storm name, ATCF ID (WP232026), or display name when using --track-file."),
    year: Optional[int] = typer.Argument(None, help="Optional season year (e.g. 2024 or 2026)."),
    basin: Optional[str] = typer.Option(None, "--basin", "-b", help="Basin filter (WP, NA, EP, NI, SI, SP)."),
    agency: str = typer.Option("usa", "--agency", help="Intensity agency: usa (JTWC/NHC), jma, cma, wmo."),
    lead_days: float = typer.Option(2.0, "--lead-days", help="Days before peak time for background ocean sampling."),
    peak_time: Optional[str] = typer.Option(None, "--peak-time", help="Override peak UTC time (YYYY-MM-DDTHH:MM)."),
    peak_wind: Optional[float] = typer.Option(None, "--peak-wind", help="Override peak wind speed (kt)."),
    ohc_source: str = typer.Option("auto", "--ohc-source", help="OHC source: auto (GLO12->NOAA), glo12, noaa."),
    layout: str = typer.Option("vertical", "--layout", "-l", help="Output layout: vertical (default 2x1), side-by-side, separate, all."),
    lang: str = typer.Option("en", "--lang", help="Figure language: en (default) or zh."),
    extent: Optional[tuple[float, float, float, float]] = typer.Option(
        None, "--extent", help="Manual map bounds: WEST EAST SOUTH NORTH (degrees)."
    ),
    legend_loc: str = typer.Option("auto", "--legend-loc", help="Legend corner: auto, upper right, upper left, lower right, lower left."),
    watermark: Optional[str] = typer.Option(None, "--watermark", "-w", help="Optional bottom-left watermark (e.g. @your_handle)."),
    reanalysis: Optional[str] = typer.Option(None, "--reanalysis", help="Optional extra intensity line (e.g. '170kt (Unofficial Reanalysis)')."),
    dpi: int = typer.Option(300, "--dpi", min=1, help="Output PNG DPI (default 300)."),
    track_file: Optional[Path] = typer.Option(None, "--track-file", help="Use a local ATCF B-deck (.dat/.gz) or CSV track file."),
    output_dir: Optional[Path] = typer.Option(None, "--output-dir", "-o", help="Custom output directory."),
    prefix: Optional[str] = typer.Option(None, "--prefix", help="Custom output filename prefix."),
    no_cache: bool = typer.Option(False, "--no-cache", help="Bypass cached ocean & track files."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Automatically select top matching storm without prompting."),
) -> None:
    """Fetch track + background SST/OHC (48h before peak) and render publication-grade figure(s)."""
    storm = storm.strip()
    try:
        _validate_target(storm, year, track_file)
        options = _render_options(
            layout=layout,
            lang=lang,
            lead_days=lead_days,
            ohc_source=ohc_source,
            agency=agency,
            extent=extent,
            legend_loc=legend_loc,
            watermark=watermark,
            reanalysis=reanalysis,
            peak_time=parse_peak_time(peak_time),
            peak_wind_kt=peak_wind,
            dpi=dpi,
            use_cache=not no_cache,
            output_dir=output_dir,
            filename_prefix=prefix,
        )
    except (ValueError, OverflowError) as exc:
        raise typer.BadParameter(str(exc)) from exc

    settings = AppSettings.load()
    try:
        if track_file is not None:
            with console.status("[cyan]Running pipeline...[/cyan]") as status:
                result = run_pipeline_by_query(
                    query=storm,
                    year=year,
                    basin=basin,
                    track_file=track_file,
                    options=options,
                    settings=settings,
                    stage_cb=lambda _s, pct, msg: status.update(f"[cyan][{pct:3d}%] {msg}[/cyan]"),
                )
        else:
            with console.status(f"[cyan]Searching '{escape(storm)}'...[/cyan]") as status:
                candidates = search_storms(
                    query=storm,
                    cache=CacheManager(settings.cache_dir),
                    year=year,
                    basin=basin,
                    agency=options.agency,
                    use_cache=not no_cache,
                    progress_cb=lambda m: status.update(f"[cyan]{m}[/cyan]"),
                )

            if not candidates:
                console.print(f"[red]No matching storm found for '{escape(storm)}'.[/red]")
                raise typer.Exit(code=1)

            chosen = candidates[0]
            if len(candidates) > 1 and not yes and sys.stdin.isatty():
                _render_candidates_table(candidates[:15], title="Multiple Matches Found")
                idx = IntPrompt.ask("Select storm #", default=1)
                if 1 <= idx <= min(15, len(candidates)):
                    chosen = candidates[idx - 1]

            with console.status(f"[cyan]Processing {chosen.name} ({chosen.year})...[/cyan]") as status:
                result = run_pipeline_for_candidate(
                    candidate=chosen,
                    options=options,
                    settings=settings,
                    stage_cb=lambda _s, pct, msg: status.update(f"[cyan][{pct:3d}%] {msg}[/cyan]"),
                )
    except typer.Exit:
        raise
    except Exception as exc:
        console.print(f"[bold red]Failed:[/bold red] {escape(str(exc))}")
        raise typer.Exit(code=1)

    sst_txt = f"{result.stats.sst_c:.2f} °C" if result.stats.sst_c is not None else "N/A"
    ohc_txt = f"{result.stats.ohc_kj_cm2:.1f} kJ/cm²" if result.stats.ohc_kj_cm2 is not None else "N/A"

    wind_txt = f"{result.peak.vmax_kt:.0f} kt" if result.peak.vmax_kt is not None else "N/A"
    summary_lines = [
        f"[bold]{escape(result.storm.name)}[/bold] ({result.storm.year}, {result.storm.basin}) — {escape(result.storm.source_label)}",
        f"Peak: [bold]{wind_txt}[/bold] at {result.peak.time.strftime('%Y-%m-%d %H:%M UTC')} ({format_lat_lon(result.peak.lat, result.peak.lon)})",
        f"Background ocean date ({result.peak.lead_hours}h prior): [bold]{result.peak.target_date.isoformat()} UTC[/bold]",
        f"Peak Ocean Stats: [green]SST {sst_txt}[/green] | [magenta]OHC {ohc_txt}[/magenta]",
        f"Sources: {result.sst_source_label} ({'cache' if result.sst_from_cache else 'downloaded'}) | "
        f"{result.ohc_source_label} ({'cache' if result.ohc_from_cache else 'downloaded'})",
        "",
        "[bold]Generated Files:[/bold]",
        *[f"  • {escape(str(p))}" for p in result.output_files],
    ]
    console.print(Panel("\n".join(summary_lines), title="Render Complete", border_style="green"))
    for w in result.warnings:
        console.print(f"[yellow]Note:[/yellow] {escape(w)}")


def _parse_csv_extent(value: str) -> tuple[float, float, float, float] | None:
    if not value:
        return None
    try:
        west, east, south, north = map(float, value.replace(",", " ").split())
    except ValueError as exc:
        raise ValueError("extent requires four numbers (west east south north).") from exc
    return west, east, south, north


@app.command()
def batch(
    csv_file: Path = typer.Argument(..., help="CSV columns: storm, track_file, year, basin, agency, reanalysis, watermark, layout, lang, lead_days, ohc_source, extent, prefix."),
    output_dir: Optional[Path] = typer.Option(None, "--output-dir", "-o", help="Override output directory."),
    dpi: int = typer.Option(300, "--dpi", min=1, help="Default DPI."),
) -> None:
    """Batch generate SST + OHC figures for multiple tropical cyclones listed in a CSV file."""
    try:
        with csv_file.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
    except (OSError, UnicodeError, csv.Error) as exc:
        console.print(f"[red]Cannot read batch CSV:[/red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc
    if not rows:
        console.print("[yellow]Batch CSV is empty.[/yellow]")
        raise typer.Exit(code=1)

    settings = AppSettings.load()
    ok_count = 0
    for idx, row in enumerate(rows, start=1):
        try:
            if None in row:
                raise ValueError("Extra CSV columns. Quote fields containing commas.")
            fields = {key: value.strip() for key, value in row.items() if value and value.strip()}
            storm = fields.get("storm", "")
            track_file = Path(fields["track_file"]) if "track_file" in fields else None
            year = int(fields["year"]) if "year" in fields else None
            _validate_target(storm, year, track_file)
            opts = _render_options(
                layout=fields.get("layout", "vertical"),
                lang=fields.get("lang", "en"),
                lead_days=float(fields.get("lead_days", "2.0")),
                ohc_source=fields.get("ohc_source", "auto"),
                agency=fields.get("agency", "usa"),
                reanalysis=fields.get("reanalysis"),
                watermark=fields.get("watermark"),
                extent=_parse_csv_extent(fields.get("extent", "")),
                filename_prefix=fields.get("prefix"),
                dpi=dpi,
                output_dir=output_dir,
            )
            label = escape(storm or str(track_file))
            console.print(f"[cyan][{idx}/{len(rows)}] Processing {label} ({year or 'auto'})...[/cyan]")
            res = run_pipeline_by_query(
                query=storm,
                year=year,
                basin=fields.get("basin"),
                track_file=track_file,
                options=opts,
                settings=settings,
            )
            console.print(f"  [green]OK[/green] -> {', '.join(escape(p.name) for p in res.output_files)}")
            ok_count += 1
        except Exception as exc:
            console.print(f"[red]FAIL[/red] (record {idx}) -> {escape(str(exc))}")

    console.print(f"\nBatch finished: [bold]{ok_count}/{len(rows)}[/bold] succeeded.")
    if ok_count != len(rows):
        raise typer.Exit(code=1)


@app.command("setup-cmems")
def setup_cmems() -> None:
    """Configure free Copernicus Marine Service credentials for 1/12° GLO12 OHC."""
    settings = AppSettings.load()
    configured, src = settings.has_cmems_credentials()
    console.print(
        Panel.fit(
            "Copernicus Marine GLO12 provides 1/12° (~9 km) daily 3D ocean temperature (1993-present).\n"
            "Free registration: [link=https://data.marine.copernicus.eu/register]https://data.marine.copernicus.eu/register[/link]\n"
            f"Current status: [bold]{'Configured (' + src + ')' if configured else 'Not configured'}[/bold]",
            title="Copernicus Marine Setup",
        )
    )
    username = Prompt.ask("Copernicus Marine username")
    password = Prompt.ask("Copernicus Marine password", password=True)
    if not username.strip() or not password.strip():
        console.print("[red]Username and password cannot be empty.[/red]")
        raise typer.Exit(code=1)

    env_path = settings.save_cmems_to_env(username, password)
    console.print(f"[green]Saved credentials to {env_path}[/green]")

    if Confirm.ask("Also write standard ~/.copernicusmarine/.copernicusmarine-credentials file?", default=True):
        try:
            import copernicusmarine

            copernicusmarine.login(username=username.strip(), password=password.strip(), force_overwrite=True)
            console.print("[green]Copernicus Marine native credentials verified and saved.[/green]")
        except Exception as exc:
            console.print(f"[yellow]Could not verify via copernicusmarine.login: {exc}[/yellow]")


@app.command()
def ui(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host address."),
    port: int = typer.Option(8765, "--port", "-p", help="Bind port."),
    no_browser: bool = typer.Option(False, "--no-browser", help="Do not automatically open browser."),
) -> None:
    """Launch the local FastAPI Web studio for storm search, customization, and instant preview."""
    import uvicorn

    from tc_ocean.web.server import create_app

    url = f"http://{host}:{port}"
    console.print(f"[bold cyan]Starting tc-ocean Web Studio at {url}[/bold cyan]")

    if not no_browser:
        def _open() -> None:
            time.sleep(1.1)
            webbrowser.open(url)

        threading.Thread(target=_open, daemon=True).start()

    uvicorn.run(create_app(), host=host, port=port, log_level="info")


def main() -> None:
    # Windows pipes may default to GBK, which cannot encode the squared unit
    # in the summary. A successful plot must not fail while printing its path.
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            if isinstance(stream, io.TextIOWrapper) and not stream.isatty():
                encoding = stream.encoding if os.getenv("PYTHONIOENCODING") else "utf-8"
                stream.reconfigure(encoding=encoding, errors="backslashreplace")
    app()


if __name__ == "__main__":
    main()
