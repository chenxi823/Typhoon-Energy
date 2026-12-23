"""Bilingual (English default + Chinese) figure labels and font selection."""

from __future__ import annotations

from dataclasses import dataclass
from matplotlib import font_manager

from tc_ocean.models import Language


@dataclass(frozen=True)
class PlotStrings:
    sst_title_suffix: str
    ohc_title_suffix: str
    sst_cbar_label: str
    ohc_cbar_label: str
    peak_prefix: str
    sst_short: str
    ohc_short: str
    sst_footnote_tpl: str
    ohc_glo12_footnote_tpl: str
    ohc_noaa_footnote_tpl: str


STRINGS_EN = PlotStrings(
    sst_title_suffix="Sea surface temperature",
    ohc_title_suffix="Ocean heat content",
    sst_cbar_label="Sea surface temperature (°C)",
    ohc_cbar_label="Ocean heat content (kJ/cm²)",
    peak_prefix="Peak",
    sst_short="SST",
    ohc_short="OHC",
    sst_footnote_tpl=(
        "* Daily SST is shown for the date {lead_hours} hours before peak intensity "
        "to better represent background ocean conditions and reduce the influence of storm-induced cooling."
    ),
    ohc_glo12_footnote_tpl=(
        "* OHC estimated from daily GLO12 temperatures above 26 °C, {lead_hours} h before peak. "
        "White ocean cells show zero OHC or missing data."
    ),
    ohc_noaa_footnote_tpl=(
        "* Daily OHC (TCHP) from NOAA AOML satellite analysis above 26 °C, {lead_hours} h before peak. "
        "White ocean cells show zero OHC or missing data."
    ),
)

STRINGS_ZH = PlotStrings(
    sst_title_suffix="海表温度（SST）",
    ohc_title_suffix="海洋热含量（OHC）",
    sst_cbar_label="海表温度 (°C)",
    ohc_cbar_label="海洋热含量 (kJ/cm²)",
    peak_prefix="巅峰",
    sst_short="海温",
    ohc_short="OHC",
    sst_footnote_tpl=(
        "* 海温取自巅峰时刻前 {lead_hours} 小时的日平均背景场，以更好反映环境海洋条件并减小台风自身搅动带来的降温影响。"
    ),
    ohc_glo12_footnote_tpl=(
        "* 海洋热含量由巅峰前 {lead_hours} 小时 Copernicus GLO12 逐日 26 °C 以上三维海温积分估算；白色海区表示零值或缺测。"
    ),
    ohc_noaa_footnote_tpl=(
        "* 海洋热含量取自巅峰前 {lead_hours} 小时 NOAA AOML 卫星反演逐日 TCHP 产品；白色海区表示零值或缺测。"
    ),
)


def get_strings(lang: Language) -> PlotStrings:
    return STRINGS_ZH if lang == "zh" else STRINGS_EN


def select_font_family(lang: Language) -> list[str]:
    """Return an ordered Matplotlib font stack supporting English or Chinese cleanly."""
    available = {f.name for f in font_manager.fontManager.ttflist}
    if lang == "zh":
        preferred = [
            "Microsoft YaHei",
            "SimHei",
            "Noto Sans CJK SC",
            "Source Han Sans SC",
            "PingFang SC",
            "DejaVu Sans",
        ]
    else:
        preferred = [
            "DejaVu Sans",
            "Segoe UI",
            "Arial",
            "Liberation Sans",
        ]
    picked = [name for name in preferred if name in available]
    return picked or ["DejaVu Sans"]


def select_mono_font_family(lang: Language) -> list[str]:
    available = {f.name for f in font_manager.fontManager.ttflist}
    if lang == "zh":
        return select_font_family("zh")
    preferred = ["DejaVu Sans Mono", "Consolas", "Liberation Mono", "DejaVu Sans"]
    picked = [name for name in preferred if name in available]
    return picked or ["DejaVu Sans Mono"]
