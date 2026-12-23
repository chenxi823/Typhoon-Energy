"""Publication-grade Cartopy + Matplotlib renderer matching reference SST & OHC aesthetics."""

from __future__ import annotations

import io
import warnings
from contextlib import ExitStack
from pathlib import Path
from typing import Literal

import matplotlib

matplotlib.use("Agg")

import cartopy
import cartopy.crs as ccrs
import cartopy.feature as cfeature
from cartopy.io import shapereader
import matplotlib.patheffects as patheffects
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
import numpy as np
from cartopy.mpl.ticker import LatitudeFormatter, LongitudeFormatter
from matplotlib.lines import Line2D
from PIL import Image

from tc_ocean.core.analysis import format_lat_lon
from tc_ocean.core.extent import (
    build_grid_ticks,
    choose_legend_location,
    pick_tick_step,
    track_lons_in_frame,
)
from tc_ocean.data.cache import CacheManager
from tc_ocean.models import (
    MapExtent,
    OceanField,
    PeakInfo,
    PeakOceanStats,
    RenderOptions,
    StormTrack,
)
from tc_ocean.plotting.colormaps import (
    OHC_CBAR_TICKS,
    OHC_FILL_LEVELS,
    OHC_LINE_LEVELS,
    SST_CBAR_TICKS,
    SST_FILL_LEVELS,
    SST_LINE_LEVELS,
    build_ohc_colormap,
    build_sst_colormap,
)
from tc_ocean.plotting.i18n import get_strings, select_font_family, select_mono_font_family


def _fmt_sst_contour(val: float) -> str:
    if abs(val - round(val)) < 1e-6:
        return f"{int(round(val))}"
    return f"{val:.1f}"


def _configure_cartopy_cache(cache_root: Path | None = None) -> None:
    target = (cache_root or (Path.cwd() / "cache")) / "cartopy"
    target.mkdir(parents=True, exist_ok=True)
    cartopy.config["data_dir"] = str(target)


def _select_land_feature(cache_root: Path | None = None) -> cfeature.NaturalEarthFeature | None:
    """Ensure Natural Earth land shapefile is available (10m preferred -> 50m -> 110m)."""
    _configure_cartopy_cache(cache_root)
    for scale in ("10m", "50m", "110m"):
        try:
            shapereader.natural_earth(resolution=scale, category="physical", name="land")
            return cfeature.NaturalEarthFeature(
                category="physical",
                name="land",
                scale=scale,
                facecolor="#c6cacf",
                edgecolor="#596066",
                linewidth=0.55,
            )
        except Exception:
            continue
    return None


def _format_stats_line(stats: PeakOceanStats, sst_short: str, ohc_short: str) -> str:
    sst_txt = f"{stats.sst_c:.2f} °C" if stats.sst_c is not None else "N/A"
    ohc_txt = f"{stats.ohc_kj_cm2:.1f} kJ/cm²" if stats.ohc_kj_cm2 is not None else "N/A"
    return f"{sst_short} {sst_txt} | {ohc_short} {ohc_txt}"


def _render_single_panel_png_bytes(
    kind: Literal["sst", "ohc"],
    track: StormTrack,
    peak: PeakInfo,
    field: OceanField,
    stats: PeakOceanStats,
    extent: MapExtent,
    options: RenderOptions,
    legend_loc: str,
    land_feat: cfeature.NaturalEarthFeature | None,
) -> bytes:
    """Render one standalone SST or OHC panel figure and return crisp PNG bytes."""
    strings = get_strings(options.lang)
    sans_fonts = select_font_family(options.lang)
    mono_fonts = select_mono_font_family(options.lang)

    # Compute exact figure dimensions so the Cartopy PlateCarree map fills its allocated box cleanly
    map_width_in = 10.2
    geo_aspect = extent.lon_span / max(1.0, extent.lat_span)
    map_height_in = float(np.clip(map_width_in / geo_aspect, 4.4, 7.8))

    left_in = 0.88
    right_in = 0.42
    top_in = 0.62
    bottom_in = 1.54
    fig_w = left_in + map_width_in + right_in
    fig_h = bottom_in + map_height_in + top_in

    rc_overrides = {
        "font.family": "sans-serif",
        "font.sans-serif": sans_fonts,
        "axes.unicode_minus": False,
    }

    with plt.rc_context(rc_overrides), ExitStack() as cleanup:
        fig = plt.figure(figsize=(fig_w, fig_h), dpi=options.dpi, facecolor="white")
        cleanup.callback(plt.close, fig)
        proj = ccrs.PlateCarree(central_longitude=extent.central_longitude)
        ax = fig.add_axes(
            [
                left_in / fig_w,
                bottom_in / fig_h,
                map_width_in / fig_w,
                map_height_in / fig_h,
            ],
            projection=proj,
        )
        ax.set_facecolor("#ffffff")

        x_west = extent.west - extent.central_longitude
        x_east = extent.east - extent.central_longitude
        ax.set_extent([x_west, x_east, extent.south, extent.north], crs=proj)

        x_lon = field.lon - extent.central_longitude
        if kind == "sst":
            cmap, norm = build_sst_colormap()
            plot_data = field.data
            cf = ax.contourf(
                x_lon,
                field.lat,
                plot_data,
                levels=SST_FILL_LEVELS,
                cmap=cmap,
                norm=norm,
                extend="both",
                transform=proj,
                zorder=2,
            )
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                cs = ax.contour(
                    x_lon,
                    field.lat,
                    plot_data,
                    levels=SST_LINE_LEVELS,
                    colors="#2a221d",
                    linewidths=0.45,
                    alpha=0.58,
                    transform=proj,
                    zorder=3,
                )
                ax.clabel(
                    cs,
                    inline=True,
                    inline_spacing=3,
                    fontsize=7.4,
                    fmt=_fmt_sst_contour,
                    colors="#2c241f",
                )
        else:
            cmap, norm = build_ohc_colormap()
            # Zero OHC and missing cells stay pure white (matching reference footnote)
            plot_data = np.where(np.isfinite(field.data) & (field.data > 0.0), field.data, np.nan)
            cf = ax.contourf(
                x_lon,
                field.lat,
                plot_data,
                levels=OHC_FILL_LEVELS,
                cmap=cmap,
                norm=norm,
                extend="both",
                transform=proj,
                zorder=2,
            )
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                cs = ax.contour(
                    x_lon,
                    field.lat,
                    plot_data,
                    levels=OHC_LINE_LEVELS,
                    colors="#2d2620",
                    linewidths=0.42,
                    alpha=0.52,
                    transform=proj,
                    zorder=3,
                )
                ax.clabel(
                    cs,
                    inline=True,
                    inline_spacing=3,
                    fontsize=7.2,
                    fmt="%.0f",
                    colors="#2d2620",
                )

        # Crisp land mask & coastline drawn above ocean contours
        if land_feat is not None:
            ax.add_feature(land_feat, zorder=5)

        # Clean dashed gridlines & degree tick formatters
        lon_step = pick_tick_step(extent.lon_span)
        lat_step = pick_tick_step(extent.lat_span)
        lon_ticks_frame = build_grid_ticks(extent.west, extent.east, lon_step)
        lon_ticks_180 = np.unique(
            np.round(((lon_ticks_frame + 180.0) % 360.0) - 180.0, 6)
        )
        lat_ticks = build_grid_ticks(extent.south, extent.north, lat_step)

        gl = ax.gridlines(
            crs=ccrs.PlateCarree(),
            draw_labels=True,
            linewidth=0.55,
            color="#30343a",
            alpha=0.28,
            linestyle="--",
            zorder=6,
        )
        gl.top_labels = False
        gl.right_labels = False
        gl.xlocator = mticker.FixedLocator(lon_ticks_180.tolist())
        gl.ylocator = mticker.FixedLocator(lat_ticks.tolist())
        gl.xformatter = LongitudeFormatter(zero_direction_label=False)
        gl.yformatter = LatitudeFormatter()
        gl.xlabel_style = {"size": 9.5, "color": "#20242a"}
        gl.ylabel_style = {"size": 9.5, "color": "#20242a"}
        gl.xpadding = 6
        gl.ypadding = 6

        for spine in ax.spines.values():
            spine.set_edgecolor("#6b727a")
            spine.set_linewidth(0.85)
            spine.set_zorder(11)

        # Tropical cyclone track (white outer halo + deep navy inner line)
        trk_x = track_lons_in_frame(track.points, extent.central_longitude) - extent.central_longitude
        trk_y = np.array([p.lat for p in track.points], dtype=np.float64)
        ax.plot(
            trk_x,
            trk_y,
            color="#ffffff",
            linewidth=4.2,
            solid_capstyle="round",
            solid_joinstyle="round",
            transform=proj,
            zorder=8,
        )
        ax.plot(
            trk_x,
            trk_y,
            color="#1b2672",
            linewidth=2.0,
            solid_capstyle="round",
            solid_joinstyle="round",
            transform=proj,
            zorder=9,
        )

        # Peak white star marker with deep navy edge
        pk_lon_frame = (
            (peak.lon % 360.0)
            if extent.central_longitude == 180.0
            else (((peak.lon + 180.0) % 360.0) - 180.0)
        )
        pk_x = pk_lon_frame - extent.central_longitude
        ax.plot(
            pk_x,
            peak.lat,
            marker="*",
            markersize=13.0,
            markerfacecolor="#ffffff",
            markeredgecolor="#1b2672",
            markeredgewidth=1.25,
            linestyle="none",
            transform=proj,
            zorder=10,
        )

        # Legend box matching reference structure
        storm_title = track.candidate.name
        wind_text = f"{peak.vmax_kt:.0f}kt" if peak.vmax_kt is not None else "N/A"
        coord_str = format_lat_lon(peak.lat, peak.lon)
        stats_str = _format_stats_line(stats, strings.sst_short, strings.ohc_short)

        handles = [
            Line2D([0], [0], color="#1b2672", linewidth=2.0),
            Line2D(
                [0],
                [0],
                marker="*",
                markersize=11.0,
                markerfacecolor="#ffffff",
                markeredgecolor="#1b2672",
                markeredgewidth=1.2,
                linestyle="none",
            ),
        ]
        labels = [
            f"{storm_title} · {track.candidate.source_label}",
            f"{strings.peak_prefix} {wind_text} ({peak.agency_label})",
        ]

        if options.reanalysis:
            handles.append(Line2D([], [], linestyle="none", marker="none"))
            labels.append(options.reanalysis.strip())

        handles.append(Line2D([], [], linestyle="none", marker="none"))
        labels.append(coord_str)

        handles.append(Line2D([], [], linestyle="none", marker="none"))
        labels.append(stats_str)

        leg = ax.legend(
            handles,
            labels,
            loc=legend_loc,
            frameon=True,
            fancybox=False,
            framealpha=0.93,
            facecolor="#ffffff",
            edgecolor="#4e545c",
            borderpad=0.62,
            labelspacing=0.45,
            handlelength=1.8,
            handletextpad=0.72,
            borderaxespad=0.65,
            prop={"family": mono_fonts, "size": 9.3},
        )
        leg.get_frame().set_linewidth(0.85)
        leg.set_zorder(12)
        for text_obj in leg.get_texts():
            text_obj.set_color("#1d2228")

        # Optional bottom-left watermark with crisp white stroke
        if options.watermark and options.watermark.strip():
            wm = ax.text(
                0.014,
                0.024,
                options.watermark.strip(),
                transform=ax.transAxes,
                ha="left",
                va="bottom",
                fontsize=10.5,
                fontweight="bold",
                family=mono_fonts,
                color="#474c52",
                zorder=11,
            )
            wm.set_path_effects([patheffects.withStroke(linewidth=2.6, foreground="white")])

        # get_position applies the axes aspect without rasterizing the map a second time.
        pos = ax.get_position()

        # Header: Left bold title + Right source & UTC date
        title_suffix = strings.sst_title_suffix if kind == "sst" else strings.ohc_title_suffix
        header_y = pos.y1 + (0.14 / fig_h)
        fig.text(
            pos.x0,
            header_y,
            f"{storm_title}  |  {title_suffix}",
            ha="left",
            va="bottom",
            fontsize=17.5,
            fontweight="bold",
            color="#15191f",
        )
        fig.text(
            pos.x1,
            header_y + (0.02 / fig_h),
            f"{field.source_label}  /  {field.target_date.isoformat()} UTC",
            ha="right",
            va="bottom",
            fontsize=10.6,
            family=mono_fonts,
            color="#4a5058",
        )

        # Horizontal bottom colorbar centered neatly below longitude ticks
        cbar_h_in = 0.21
        cbar_y = pos.y0 - (0.76 / fig_h)
        cbar_ax = fig.add_axes([pos.x0 + 0.015, cbar_y, pos.width - 0.03, cbar_h_in / fig_h])

        cbar_ticks = SST_CBAR_TICKS if kind == "sst" else OHC_CBAR_TICKS
        cbar = fig.colorbar(
            cf,
            cax=cbar_ax,
            orientation="horizontal",
            extend="both",
            ticks=cbar_ticks,
        )
        cbar.outline.set_edgecolor("#4f555c")
        cbar.outline.set_linewidth(0.75)
        cbar.ax.tick_params(labelsize=9.4, length=4, width=0.75, color="#3a4046", labelcolor="#22262c")
        cbar.set_label(
            strings.sst_cbar_label if kind == "sst" else strings.ohc_cbar_label,
            fontsize=10.8,
            labelpad=5.5,
            color="#1e2329",
        )

        # Bottom explanatory footnote
        if kind == "sst":
            footnote = strings.sst_footnote_tpl.format(lead_hours=peak.lead_hours)
        elif field.source_id == "noaa_aoml_tchp":
            footnote = strings.ohc_noaa_footnote_tpl.format(lead_hours=peak.lead_hours)
        else:
            footnote = strings.ohc_glo12_footnote_tpl.format(lead_hours=peak.lead_hours)

        fig.text(
            pos.x0 + pos.width / 2.0,
            0.14 / fig_h,
            footnote,
            ha="center",
            va="bottom",
            fontsize=8.5,
            color="#555b62",
        )

        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=options.dpi, facecolor="white")
        return buf.getvalue()


def _compose_vertical(sst_bytes: bytes, ohc_bytes: bytes, dpi: int) -> bytes:
    with Image.open(io.BytesIO(sst_bytes)) as top_im, Image.open(io.BytesIO(ohc_bytes)) as bot_im:
        top = top_im.convert("RGB")
        bot = bot_im.convert("RGB")
        gap = max(12, int(round(dpi * 0.10)))
        width = max(top.width, bot.width)
        height = top.height + bot.height + gap
        canvas = Image.new("RGB", (width, height), (255, 255, 255))
        canvas.paste(top, ((width - top.width) // 2, 0))
        canvas.paste(bot, ((width - bot.width) // 2, top.height + gap))
        out = io.BytesIO()
        canvas.save(out, format="PNG", dpi=(dpi, dpi))
        return out.getvalue()


def _compose_side_by_side(sst_bytes: bytes, ohc_bytes: bytes, dpi: int) -> bytes:
    with Image.open(io.BytesIO(sst_bytes)) as left_im, Image.open(io.BytesIO(ohc_bytes)) as right_im:
        left = left_im.convert("RGB")
        right = right_im.convert("RGB")
        gap = max(16, int(round(dpi * 0.14)))
        width = left.width + right.width + gap
        height = max(left.height, right.height)
        canvas = Image.new("RGB", (width, height), (255, 255, 255))
        canvas.paste(left, (0, (height - left.height) // 2))
        canvas.paste(right, (left.width + gap, (height - right.height) // 2))
        out = io.BytesIO()
        canvas.save(out, format="PNG", dpi=(dpi, dpi))
        return out.getvalue()


def render_storm_figures(
    track: StormTrack,
    peak: PeakInfo,
    sst_field: OceanField,
    ohc_field: OceanField,
    stats: PeakOceanStats,
    extent: MapExtent,
    options: RenderOptions,
    output_dir: Path,
    cache_root: Path | None = None,
) -> list[Path]:
    """Render and write PNG output(s) according to options.layout (default: vertical 2x1 composite)."""
    output_dir.mkdir(parents=True, exist_ok=True)
    legend_loc = choose_legend_location(track.points, extent, pref=options.legend_loc)
    land_feat = _select_land_feature(cache_root)

    sst_bytes = _render_single_panel_png_bytes(
        kind="sst",
        track=track,
        peak=peak,
        field=sst_field,
        stats=stats,
        extent=extent,
        options=options,
        legend_loc=legend_loc,
        land_feat=land_feat,
    )
    ohc_bytes = _render_single_panel_png_bytes(
        kind="ohc",
        track=track,
        peak=peak,
        field=ohc_field,
        stats=stats,
        extent=extent,
        options=options,
        legend_loc=legend_loc,
        land_feat=land_feat,
    )

    safe_name = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in track.candidate.name)
    prefix = options.filename_prefix or f"{safe_name}_{track.candidate.year}_{peak.target_date.strftime('%Y%m%d')}"
    if options.filename_suffix:
        prefix = f"{prefix}_{options.filename_suffix}"

    written: list[Path] = []

    def save(kind: str, data: bytes) -> None:
        written.append(CacheManager.atomic_write_bytes(output_dir / f"{prefix}_{kind}.png", data))

    if options.layout in ("vertical", "all"):
        save("sst_ohc", _compose_vertical(sst_bytes, ohc_bytes, dpi=options.dpi))
    if options.layout == "side-by-side":
        save("sst_ohc_side_by_side", _compose_side_by_side(sst_bytes, ohc_bytes, dpi=options.dpi))
    if options.layout in ("separate", "all"):
        save("sst", sst_bytes)
        save("ohc", ohc_bytes)
    if not written:
        raise ValueError(f"Unsupported layout mode: {options.layout}")

    return written
