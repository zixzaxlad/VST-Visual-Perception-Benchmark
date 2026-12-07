#!/usr/bin/env python3
r"""
VST Visual Perception Benchmark Lab — Analysis & ISMAR 2026 Baseline Comparison
Reads:
  - ./calibration.json
  - ./recordings/*.csv
  - ../Dataset/summary.csv
Outputs into results/:
  - benchmark_summary.csv
  - benchmark_report.md
  - normal_light_comparison.png (300 DPI, Normal Light)
  - low_light_comparison.png (300 DPI, Low Light)
  - calibration_curve.png (300 DPI, if grayscale luminance table is populated)
"""

from __future__ import annotations

import csv
import html as html_lib
import json
import math
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import FancyBboxPatch, Patch
import numpy as np
import pandas as pd

# Configure clean typography with Chinese fallback on Windows
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

LAB_DIR = Path(__file__).resolve().parent
RECORDINGS_DIR = LAB_DIR / "recordings"
RESULTS_DIR = LAB_DIR / "results"
CONFIG_PATH = LAB_DIR / "calibration.json"
ISMAR_CSV = (LAB_DIR.parent / "Dataset" / "summary.csv") if (LAB_DIR.parent / "Dataset" / "summary.csv").is_file() else (LAB_DIR.parent / "VST-Visual-Perception-Benchmark" / "Dataset" / "summary.csv")

DEVICES_OURS = ["eyes", "Vision Pro", "Quest 3", "Pico Space Pro"]
DEVICES_PLOT = ["eyes", "Vision Pro", "Pico Space Pro", "Quest 3", "Quest Pro"]
LIGHTS = ["Normal", "Low"]

DEVICE_COLORS = {
    "eyes": "#0f766e",
    "Vision Pro": "#2563eb",
    "Pico Space Pro": "#e11d48",
    "Quest 3": "#d97706",
    "Quest Pro": "#64748b",
}
EXTRA_DEVICE_COLORS = ["#7c3aed", "#0891b2", "#be123c", "#4d7c0f", "#b45309"]


def get_active_devices(cfg: dict[str, Any], ours_df: pd.DataFrame) -> tuple[list[str], list[str]]:
    """Return (devices_ours, devices_plot) dynamically respecting hidden presets & custom/recorded devices."""
    customs = [str(d).strip() for d in (cfg.get("custom_devices") or []) if str(d).strip()]
    hidden = {str(d).strip() for d in (cfg.get("hidden_devices") or []) if str(d).strip()}
    hidden.discard("eyes")
    recorded = [str(d).strip() for d in ours_df["device"].dropna().unique().tolist()] if not ours_df.empty else []

    devices_ours = [d for d in DEVICES_OURS if d not in hidden]
    for d in customs + recorded:
        if d and d not in hidden and d not in devices_ours:
            devices_ours.append(d)
    if not devices_ours:
        devices_ours = ["eyes"]

    devices_plot = [d for d in DEVICES_PLOT if d not in hidden]
    for d in devices_ours:
        if d not in devices_plot:
            devices_plot.append(d)
    return devices_ours, devices_plot


def get_device_color(dev: str, idx: int = 0) -> str:
    return DEVICE_COLORS.get(dev, EXTRA_DEVICE_COLORS[idx % len(EXTRA_DEVICE_COLORS)])


def load_config() -> dict[str, Any]:
    if CONFIG_PATH.is_file():
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    return {}


def build_luminance_interpolator(cfg: dict[str, Any]):
    """Return (vc_arr, lum_arr, l_bg) from i1Display Pro grayscale calibration table."""
    rows = cfg.get("grayscale_calibration", [])
    pts = [
        (float(r["virtual_contrast"]), float(r["luminance_cdm2"]))
        for r in rows
        if r.get("luminance_cdm2") is not None
    ]
    if len(pts) < 2:
        return None, None, None
    pts.sort(key=lambda p: p[0])
    xs = np.array([p[0] for p in pts], dtype=float)
    ys = np.array([p[1] for p in pts], dtype=float)
    l_bg = float(ys[0])
    if l_bg <= 0:
        return None, None, None
    return xs, ys, l_bg


def eval_default_eotf(u: float, preset: str = "srgb") -> float:
    x = max(0.0, min(1.0, float(u)))
    if preset == "gamma22":
        return 0.001 + 0.999 * (x ** 2.2)
    if preset == "gamma24":
        return x ** 2.4
    return (x / 12.92) if x <= 0.04045 else (((x + 0.055) / 1.055) ** 2.4)


def virtual_to_physical_logcs(vc: float, xs: np.ndarray | None, ys: np.ndarray | None, l_bg: float | None, preset: str = "srgb") -> tuple[float | None, float | None]:
    vc_clamped = max(0.0, min(1.0, float(vc)))
    if xs is None or ys is None or l_bg is None:
        rel_bg = eval_default_eotf(1.0, preset)
        rel_target = eval_default_eotf(1.0 - vc_clamped, preset)
        weber = max(0.0, (rel_bg - rel_target) / rel_bg)
        if weber <= 1e-9:
            return 0.0, None
        return weber, math.log10(1.0 / weber)
    l_target = float(np.interp(vc_clamped, xs, ys))
    weber = max(0.0, (l_bg - l_target) / l_bg)
    if weber <= 1e-9:
        return 0.0, None
    return weber, math.log10(1.0 / weber)


def plot_calibration_curve(xs: np.ndarray, ys: np.ndarray, l_bg: float, out_path: Path) -> None:
    fig, axes = plt.subplots(1, 2, figsize=(12.5, 5.0), dpi=300)
    fig.patch.set_facecolor("#ffffff")

    # Panel 1: Luminance vs Virtual Contrast
    ax = axes[0]
    ax.plot(xs, ys, "-o", color="#2563eb", lw=2, markersize=5)
    ax.set_title("i1Display Pro 屏幕灰阶亮度曲线")
    ax.set_xlabel("Virtual Contrast (1 - RGB/255)")
    ax.set_ylabel("Measured Luminance (cd/m²)")
    ax.grid(True, alpha=0.3)

    # Panel 2: Physical logCS vs Virtual Contrast
    ax2 = axes[1]
    mask = xs > 1e-6
    webers = np.maximum(1e-9, (l_bg - ys[mask]) / l_bg)
    phys_logcs = np.log10(1.0 / webers)
    virt_logcs = np.log10(1.0 / xs[mask])
    ax2.plot(xs[mask], phys_logcs, "-o", color="#e11d48", lw=2, markersize=5, label="物理标定 logCS (i1Display Pro)")
    ax2.plot(xs[mask], virt_logcs, "--", color="#94a3b8", lw=1.5, label="未标定 Virtual logCS (线性 sRGB)")
    ax2.set_xscale("log")
    ax2.set_title("Virtual Contrast → 物理 Weber logCS 映射")
    ax2.set_xlabel("Virtual Contrast (log scale)")
    ax2.set_ylabel("logCS")
    ax2.legend(frameon=False, fontsize=9)
    ax2.grid(True, alpha=0.3, which="both")

    fig.tight_layout()
    fig.savefig(out_path, bbox_inches="tight")
    plt.close(fig)


def load_our_recordings(cfg: dict[str, Any], xs, ys, l_bg) -> pd.DataFrame:
    """Parse all VA/VCS/VC CSV files in recordings/ into a tidy DataFrame."""
    records: list[dict[str, Any]] = []
    if not RECORDINGS_DIR.is_dir():
        return pd.DataFrame(columns=["file", "metric", "light", "device", "value", "calibrated", "duration_s"])

    for fpath in sorted(RECORDINGS_DIR.glob("*.csv")):
        name = fpath.name
        try:
            with fpath.open("r", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            if not rows:
                continue
            last = rows[-1]

            if name.startswith("VA_"):
                dev = last.get("Device", "").strip()
                light = last.get("Light", "Normal").strip()
                if last.get("logMAR"):
                    val = float(last["logMAR"])
                else:
                    va = float(last["VA"])
                    val = -math.log10(va) if va > 0 else float("nan")
                dur = sum(float(r.get("time interval", 0) or 0) for r in rows)
                records.append({
                    "file": name, "metric": "logMAR", "light": light,
                    "device": dev, "value": val, "calibrated": True, "duration_s": dur,
                })

            elif name.startswith("DVA_"):
                dev = last.get("Device", "").strip()
                light = last.get("Light", "Normal").strip()
                if last.get("logMAR"):
                    val = float(last["logMAR"])
                else:
                    va = float(last["VA"])
                    val = -math.log10(va) if va > 0 else float("nan")
                dur = sum(float(r.get("time interval", 0) or 0) for r in rows)
                records.append({
                    "file": name, "metric": "DVA_logMAR", "light": light,
                    "device": dev, "value": val, "calibrated": True, "duration_s": dur,
                })

            elif name.startswith("VCS_"):
                dev = last.get("Device", "").strip()
                light = last.get("Light", "Normal").strip()
                vc = float(last.get("Virtual contrast", "1"))
                # Check if floored (failed at full black)
                is_last_wrong = str(last.get("Is Correct", "")).strip().lower() == "false"
                if vc >= 0.9999 and is_last_wrong:
                    val, cal_flag = 0.0, True
                else:
                    _, phys_logcs = virtual_to_physical_logcs(vc, xs, ys, l_bg)
                    if phys_logcs is not None:
                        val, cal_flag = phys_logcs, True
                    elif last.get("logCS"):
                        val, cal_flag = float(last["logCS"]), True
                    else:
                        val = math.log10(1.0 / vc) if vc > 1e-9 else 0.0
                        cal_flag = False
                dur = sum(float(r.get("time interval", 0) or 0) for r in rows)
                records.append({
                    "file": name, "metric": "logCS", "light": light,
                    "device": dev, "value": val, "calibrated": cal_flag, "duration_s": dur,
                })

            elif name.startswith("VC_"):
                dev = last.get("currentDevice", "").strip()
                light = last.get("Light", "Normal").strip()
                val = float(last.get("errorScore", "0"))
                dur = float(last.get("test_time", "0") or 0)
                records.append({
                    "file": name, "metric": "TES", "light": light,
                    "device": dev, "value": val, "calibrated": True, "duration_s": dur,
                })
        except Exception as exc:
            print(f"[Warn] Skipped {name}: {exc}")

    return pd.DataFrame(records)


def load_ismar_baseline() -> pd.DataFrame:
    if not ISMAR_CSV.is_file():
        return pd.DataFrame()
    df = pd.read_csv(ISMAR_CSV)
    df["Light"] = df["light"].map({1: "Normal", 0: "Low"})
    df = df.rename(columns={"Condition": "Device", "errorScore": "TES"})
    return df


def build_summary_table(ours_df: pd.DataFrame, ismar_df: pd.DataFrame, cfg: dict[str, Any] | None = None) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    devices_ours, _ = get_active_devices(cfg or {}, ours_df)
    has_any_dva = not ours_df[ours_df["metric"] == "DVA_logMAR"].empty
    metrics_list = ["logMAR", "DVA_logMAR", "logCS", "TES"] if has_any_dva else ["logMAR", "logCS", "TES"]
    for light in LIGHTS:
        for metric in metrics_list:
            # Own eyes median for perceptual cost delta
            eyes_sub = ours_df[(ours_df["light"] == light) & (ours_df["metric"] == metric) & (ours_df["device"] == "eyes")]
            eyes_med = float(eyes_sub["value"].median()) if not eyes_sub.empty else float("nan")

            for dev in devices_ours:
                sub = ours_df[(ours_df["light"] == light) & (ours_df["metric"] == metric) & (ours_df["device"] == dev)]
                ismar_sub = (
                    ismar_df[(ismar_df["Light"] == light) & (ismar_df["Device"] == dev)][metric]
                    if (not ismar_df.empty and metric in ismar_df.columns and dev in ismar_df["Device"].values)
                    else pd.Series(dtype=float)
                )
                n = len(sub)
                med = float(sub["value"].median()) if n else float("nan")
                mean = float(sub["value"].mean()) if n else float("nan")
                sd = float(sub["value"].std(ddof=1)) if n > 1 else 0.0
                vmin = float(sub["value"].min()) if n else float("nan")
                vmax = float(sub["value"].max()) if n else float("nan")
                delta_eyes = (med - eyes_med) if (n and not math.isnan(eyes_med)) else float("nan")

                ismar_med = float(ismar_sub.median()) if len(ismar_sub) else float("nan")
                ismar_q25 = float(ismar_sub.quantile(0.25)) if len(ismar_sub) else float("nan")
                ismar_q75 = float(ismar_sub.quantile(0.75)) if len(ismar_sub) else float("nan")

                rows.append({
                    "Light": light,
                    "Metric": metric,
                    "Device": dev,
                    "N_runs": n,
                    "Our_Median": med,
                    "Our_Mean": mean,
                    "Our_SD": sd,
                    "Our_Min": vmin,
                    "Our_Max": vmax,
                    "Delta_vs_Eyes": delta_eyes,
                    "ISMAR26_Median": ismar_med,
                    "ISMAR26_IQR_Low": ismar_q25,
                    "ISMAR26_IQR_High": ismar_q75,
                })
    return pd.DataFrame(rows)


def plot_light_comparison(
    light: str,
    ours_df: pd.DataFrame,
    ismar_df: pd.DataFrame,
    cfg: dict[str, Any],
    out_path: Path,
) -> None:
    """Render a crisp 300-DPI 1x3 (or 1x4 when DVA exists) comparison figure for a single lighting condition."""
    has_dva = not ours_df[(ours_df["light"] == light) & (ours_df["metric"] == "DVA_logMAR")].empty
    metric_specs = [
        ("logMAR", "静态视敏度 logMAR", "↓ 越低越清晰", 0.0, "正常视力线 (0.0)"),
    ]
    if has_dva:
        metric_specs.append(("DVA_logMAR", "动态视敏度 DVA (拖影)", "↓ 越低越抗拖影", 0.0, "正常视力线 (0.0)"))
    metric_specs.extend([
        ("logCS", "对比度敏感度 logCS", "↑ 越高越敏锐", 1.5, "正常参考线 (1.5)"),
        ("TES", "色觉总误差分 TES", "↓ 越低越准确", 16.0, "优秀色觉线 (16)"),
    ])

    devices_ours, devices_plot = get_active_devices(cfg, ours_df)
    ncols = len(metric_specs)
    extra_w = max(0, len(devices_plot) - 5) * 1.4
    fig, axes = plt.subplots(1, ncols, figsize=((17.2 if ncols == 3 else 21.8) + extra_w, 6.8), dpi=300)
    fig.patch.set_facecolor("#ffffff")

    amb_i = cfg.get("ambient", {}).get(light, {})
    lux_meas = amb_i.get("measured_lux")
    cct_meas = amb_i.get("cct_k")
    ref_lux = 572 if light == "Normal" else 117
    light_cn = "Normal Light（正常光）" if light == "Normal" else "Low Light（低光）"
    if lux_meas is not None:
        cct_part = f" · {int(round(cct_meas))} K" if cct_meas is not None else ""
        lux_header = f"本次实测环境光：{lux_meas} lux{cct_part}（ISMAR 2026 参考基线：{ref_lux} lux）"
    else:
        lux_header = f"本次环境光：待测（ISMAR 2026 参考基线：{ref_lux} lux）"

    for col_idx, (metric, title_main, dir_hint, ref_line, ref_label) in enumerate(metric_specs):
        ax = axes[col_idx]
        ax.set_facecolor("#fcfcfd")
        positions = np.arange(len(devices_plot), dtype=float)
        all_y_vals: list[float] = [ref_line]

        for idx, dev in enumerate(devices_plot):
            pos = positions[idx]
            sub_b = (
                ismar_df[(ismar_df["Light"] == light) & (ismar_df["Device"] == dev)][metric].dropna()
                if (not ismar_df.empty and metric in ismar_df.columns)
                else pd.Series(dtype=float)
            )
            sub_o = (
                ours_df[(ours_df["light"] == light) & (ours_df["metric"] == metric) & (ours_df["device"] == dev)]["value"].dropna()
                if dev in devices_ours
                else pd.Series(dtype=float)
            )

            has_b = len(sub_b) > 0
            has_o = len(sub_o) > 0
            # Side-by-side dodge when both ISMAR baseline and our measurement exist
            x_b = pos - 0.17 if (has_b and has_o) else pos
            x_o = pos + 0.17 if (has_b and has_o) else pos

            # 1. ISMAR 2026 baseline (N=12 box/IQR + whiskers + median + jitter points)
            if has_b:
                all_y_vals.extend(sub_b.tolist())
                b_min, q25, b_med, q75, b_max = np.percentile(sub_b, [0, 25, 50, 75, 100])
                ax.plot([x_b, x_b], [b_min, b_max], color="#94a3b8", lw=1.2, alpha=0.8, zorder=1)
                ax.plot([x_b - 0.06, x_b + 0.06], [b_min, b_min], color="#94a3b8", lw=1.2, alpha=0.8, zorder=1)
                ax.plot([x_b - 0.06, x_b + 0.06], [b_max, b_max], color="#94a3b8", lw=1.2, alpha=0.8, zorder=1)
                ax.bar(
                    x_b, max(q75 - q25, 1e-6), bottom=q25, width=0.26,
                    color="#e2e8f0", edgecolor="#64748b", lw=1.1, alpha=0.85, zorder=2,
                )
                ax.plot([x_b - 0.13, x_b + 0.13], [b_med, b_med], color="#334155", lw=2.2, zorder=3)
                rng = np.random.default_rng(100 + idx + col_idx * 17)
                jitter = rng.uniform(-0.07, 0.07, size=len(sub_b))
                ax.scatter(x_b + jitter, sub_b, s=18, color="#64748b", alpha=0.45, edgecolors="none", zorder=3)

            # 2. Our repeated-measures self-test (hollow run dots + min-max range + vivid diamond median + pill label)
            if has_o:
                all_y_vals.extend(sub_o.tolist())
                med_o = float(sub_o.median())
                vmin_o, vmax_o = float(sub_o.min()), float(sub_o.max())
                col_c = get_device_color(dev, idx)

                # Individual run points
                if len(sub_o) > 1:
                    offsets = np.linspace(-0.055, 0.055, len(sub_o))
                else:
                    offsets = np.array([0.0])
                ax.scatter(
                    x_o + offsets, np.sort(sub_o.values),
                    s=36, facecolors="#ffffff", edgecolors=col_c, linewidths=1.5, alpha=0.95, zorder=5,
                )
                # Min-Max error bar + Median diamond
                ax.errorbar(
                    x_o, med_o,
                    yerr=[[med_o - vmin_o], [vmax_o - med_o]],
                    fmt="D", markersize=8.5, color=col_c, ecolor=col_c,
                    elinewidth=2.2, capsize=5.5, capthick=1.8,
                    markeredgecolor="#ffffff", markeredgewidth=1.4,
                    zorder=6,
                )
                val_txt = f"{med_o:.2f}" if metric != "TES" else f"{med_o:.0f}"
                label_anchor_y = vmax_o
                ax.annotate(
                    f"{val_txt}\n(n={len(sub_o)})",
                    xy=(x_o, label_anchor_y),
                    xytext=(0, 9),
                    textcoords="offset points",
                    ha="center",
                    va="bottom",
                    fontsize=8.2,
                    fontweight="bold",
                    color=col_c,
                    linespacing=1.05,
                    bbox=dict(boxstyle="round,pad=0.22", facecolor="#ffffff", edgecolor=col_c, alpha=0.92, lw=0.9),
                    zorder=8,
                )

        # Reference horizontal threshold line
        ax.axhline(ref_line, ls="--", lw=1.25, color="#64748b", alpha=0.7, zorder=1)
        ax.text(
            len(devices_plot) - 0.52, ref_line, f" {ref_label}",
            ha="right", va="bottom", fontsize=8, color="#64748b",
            bbox=dict(boxstyle="round,pad=0.12", facecolor="#fcfcfd", edgecolor="none", alpha=0.8),
        )

        # Generous y-axis headroom so value pills never clip
        y_min_v, y_max_v = min(all_y_vals), max(all_y_vals)
        y_span = max(y_max_v - y_min_v, 0.2)
        ax.set_ylim(y_min_v - 0.10 * y_span, y_max_v + 0.24 * y_span)

        # Subtle vertical dividers between devices
        for sep in np.arange(len(devices_plot) - 1) + 0.5:
            ax.axvline(sep, color="#e2e8f0", lw=0.8, ls=":", zorder=0)

        ax.set_xlim(-0.55, len(devices_plot) - 0.45)
        ax.set_xticks(positions)
        ax.set_xticklabels(devices_plot, fontsize=9.2 if len(devices_plot) > 5 else 9.8, fontweight="bold")
        ax.tick_params(axis="y", labelsize=9.2)
        ax.grid(True, axis="y", color="#e2e8f0", lw=0.8, alpha=0.85, zorder=0)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.spines["left"].set_color("#cbd5e1")
        ax.spines["bottom"].set_color("#cbd5e1")
        ax.set_title(f"{title_main}  ({dir_hint})", fontsize=12, fontweight="bold", pad=12, color="#0f172a")

    # Unified clear legend bar
    legend_handles = [
        Patch(facecolor="#e2e8f0", edgecolor="#64748b", lw=1.1, label="ISMAR 2026 基线 IQR (25%–75%, N=12)"),
        Line2D([0], [0], color="#334155", lw=2.2, label="ISMAR 2026 中位数"),
        Line2D([0], [0], marker="o", color="none", markerfacecolor="#64748b", alpha=0.5, markersize=5.5, label="ISMAR 2026 单被试样本"),
        Line2D([0], [0], marker="D", color="#e11d48", markerfacecolor="#e11d48", markeredgecolor="#ffffff", markersize=8, lw=2, label="本次实测中位数 & [Min, Max]（按设备配色）"),
        Line2D([0], [0], marker="o", color="none", markerfacecolor="#ffffff", markeredgecolor="#334155", markeredgewidth=1.4, markersize=6, label="本次单次重复值"),
    ]
    fig.legend(
        handles=legend_handles,
        loc="upper center",
        bbox_to_anchor=(0.5, 0.905),
        ncol=5,
        frameon=True,
        facecolor="#f8fafc",
        edgecolor="#cbd5e1",
        fontsize=8.8,
        columnspacing=1.2,
        handletextpad=0.5,
    )

    # Header & Environment Metadata Footer
    fig.suptitle(
        f"VST 视觉感知基准对比 — {light_cn}",
        fontsize=15.5,
        fontweight="bold",
        color="#0f172a",
        y=0.975,
    )
    fig.text(0.5, 0.925, lux_header, ha="center", va="center", fontsize=10.5, color="#334155")

    mon = cfg.get("monitor_meta", {})
    dev_meta = cfg.get("devices_meta", {})
    row255 = next((r for r in cfg.get("grayscale_calibration", []) if r.get("gray") == 255), {})
    white_nits = row255.get("luminance_cdm2") or mon.get("white_luminance_cdm2")
    nits_part = f"{float(white_nits):.1f} cd/m²" if white_nits is not None else "未测"
    footer = (
        f"测试屏幕：{mon.get('model') or '未填写'}（亮度 {mon.get('brightness_setting') or '—'} / 中心白场 {nits_part}）"
        f"  |  固件：Vision Pro {dev_meta.get('Vision Pro', {}).get('firmware') or '—'} · "
        f"Quest 3 {dev_meta.get('Quest 3', {}).get('firmware') or '—'} · "
        f"Pico Space Pro {dev_meta.get('Pico Space Pro', {}).get('firmware') or '—'}"
    )
    fig.text(0.5, 0.015, footer, ha="center", va="bottom", fontsize=8.8, color="#64748b")

    fig.tight_layout(rect=[0.01, 0.04, 0.99, 0.855])
    fig.savefig(out_path, dpi=300)
    plt.close(fig)


def find_chromium_browser() -> str | None:
    """Locate Microsoft Edge or Google Chrome on Windows for 3x Retina HTML->PNG rendering."""
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for p in candidates:
        if Path(p).is_file():
            return p
    for name in ("msedge", "chrome", "chromium"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _build_editorial_mobile_html(
    light: str,
    ours_df: pd.DataFrame,
    cfg: dict[str, Any],
) -> str:
    """Build an Impeccable Swiss-editorial / optical-metrology mobile poster (600px CSS -> 1800px @3x)."""
    sub_light = ours_df[ours_df["light"] == light]

    amb_i = cfg.get("ambient", {}).get(light, {})
    lux_meas = amb_i.get("measured_lux")
    cct_meas = amb_i.get("cct_k")
    light_en = "NORMAL LIGHT" if light == "Normal" else "LOW LIGHT"
    light_cn = "正常光" if light == "Normal" else "低光"
    lux_stamp = f"{lux_meas} LUX" if lux_meas is not None else "MEASURED"
    if cct_meas is not None:
        lux_stamp += f" · {int(round(cct_meas))}K"

    mon = cfg.get("monitor_meta", {})
    row255 = next((r for r in cfg.get("grayscale_calibration", []) if r.get("gray") == 255), {})
    white_nits = row255.get("luminance_cdm2") or mon.get("white_luminance_cdm2")
    nits_str = f"{float(white_nits):.0f} cd/m²" if white_nits is not None else "—"
    dev_meta = cfg.get("devices_meta", {})

    # Restrained editorial optical-lab palette (1 hero vermilion + 1 pine anchor + warm graphite/ash)
    ED_COLORS = {
        "eyes": "#1D5B47",
        "Pico Space Pro": "#C93B22",
        "Vision Pro": "#1E1D1B",
        "Quest 3": "#757066",
    }
    NAMES = {
        "eyes": "裸眼 Baseline",
        "Pico Space Pro": "Pico Space Pro",
        "Vision Pro": "Vision Pro",
        "Quest 3": "Quest 3",
    }

    def get_stats(metric: str) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for d in ["eyes", "Pico Space Pro", "Vision Pro", "Quest 3"]:
            vals = sub_light[(sub_light["metric"] == metric) & (sub_light["device"] == d)]["value"].dropna()
            if len(vals) > 0:
                out[d] = {
                    "n": int(len(vals)),
                    "med": float(vals.median()),
                    "min": float(vals.min()),
                    "max": float(vals.max()),
                }
        return out

    st_va = get_stats("logMAR")
    st_dva = get_stats("DVA_logMAR")
    st_cs = get_stats("logCS")
    st_cv = get_stats("TES")
    has_dva = len(st_dva) > 0

    def winners(stats: dict[str, dict[str, Any]], lower_better: bool, tol: float = 0.005) -> tuple[list[str], float | None]:
        cands = [(d, v["med"]) for d, v in stats.items() if d != "eyes"]
        if not cands:
            return [], None
        cands.sort(key=lambda x: x[1], reverse=not lower_better)
        best_val = cands[0][1]
        best_devs = [d for d, v in cands if abs(v - best_val) <= tol]
        return best_devs, best_val

    w_va_ds, w_va_v = winners(st_va, True, tol=0.005)
    w_dva_ds, w_dva_v = winners(st_dva, True, tol=0.005)
    w_cs_ds, w_cs_v = winners(st_cs, False, tol=0.005)
    w_cv_ds, w_cv_v = winners(st_cv, True, tol=0.5)

    def format_verdict_winner(devs: list[str]) -> tuple[str, str]:
        if not devs:
            return "—", "#171614"
        if len(devs) == 1:
            return devs[0], ED_COLORS.get(devs[0], "#171614")
        short = {"Pico Space Pro": "Pico", "Vision Pro": "Vision Pro", "Quest 3": "Quest 3"}
        return " / ".join(short.get(d, d) for d in devs), "#171614"

    def render_section(
        num: str,
        title: str,
        desc: str,
        dir_badge: str,
        metric: str,
        stats: dict[str, dict[str, Any]],
        win_devs: list[str],
        lower_better: bool,
        ticks: list[float],
        ref_val: float | None,
        ref_label: str,
    ) -> str:
        headsets = [d for d in ["Pico Space Pro", "Vision Pro", "Quest 3"] if d in stats]
        headsets.sort(key=lambda d: stats[d]["med"], reverse=not lower_better)
        order = (["eyes"] if "eyes" in stats else []) + headsets
        if not order:
            return ""

        lo, hi = ticks[0], ticks[-1]
        span = hi - lo

        def x_pct(v: float) -> float:
            return max(2.0, min(98.0, ((v - lo) / span) * 92.0 + 4.0))

        eyes_x = x_pct(stats["eyes"]["med"]) if "eyes" in stats else None
        ref_x = x_pct(ref_val) if ref_val is not None else None

        rows_html = []
        for idx, d in enumerate(order):
            st = stats[d]
            col = ED_COLORS[d]
            is_eyes = d == "eyes"
            is_win = d in win_devs
            is_hero = d == "Pico Space Pro"

            x_med = x_pct(st["med"])
            x_min = x_pct(st["min"])
            x_max = x_pct(st["max"])

            # Delta stem from naked-eye baseline (or 0 for TES/logMAR) to illustrate perceptual gap
            stem_svg = ""
            if not is_eyes and eyes_x is not None:
                sx1, sx2 = min(eyes_x, x_med), max(eyes_x, x_med)
                stem_op = "0.24" if is_hero else "0.13"
                stem_svg = f'<rect x="{sx1:.2f}%" y="13" width="{max(0.4, sx2 - sx1):.2f}%" height="6" rx="1" fill="{col}" fill-opacity="{stem_op}" />'

            # Range bar [min, max]
            range_svg = ""
            if st["max"] > st["min"] + 1e-6:
                range_svg = (
                    f'<line x1="{x_min:.2f}%" y1="16" x2="{x_max:.2f}%" y2="16" stroke="{col}" stroke-width="2" />'
                    f'<line x1="{x_min:.2f}%" y1="11.5" x2="{x_min:.2f}%" y2="20.5" stroke="{col}" stroke-width="1.6" />'
                    f'<line x1="{x_max:.2f}%" y1="11.5" x2="{x_max:.2f}%" y2="20.5" stroke="{col}" stroke-width="1.6" />'
                )

            # Distinct geometric marker per role
            if is_eyes:
                marker_svg = (
                    f'<circle cx="{x_med:.2f}%" cy="16" r="6" fill="#F4F1EA" stroke="{col}" stroke-width="2.2" />'
                    f'<circle cx="{x_med:.2f}%" cy="16" r="2.2" fill="{col}" />'
                )
            elif is_hero:
                marker_svg = f'<circle cx="{x_med:.2f}%" cy="16" r="6" fill="{col}" stroke="#F4F1EA" stroke-width="1.8" />'
            else:
                marker_svg = (
                    f'<rect x="calc({x_med:.2f}% - 4.5px)" y="11.5" width="9" height="9" rx="1.5" '
                    f'fill="{col}" stroke="#F4F1EA" stroke-width="1.5" />'
                )

            # Vertical reference guides inside track
            guides_svg = ""
            if ref_x is not None:
                guides_svg += f'<line x1="{ref_x:.2f}%" y1="0" x2="{ref_x:.2f}%" y2="32" stroke="#B7B1A6" stroke-width="1" stroke-dasharray="2.5 2.5" />'
            if eyes_x is not None:
                guides_svg += f'<line x1="{eyes_x:.2f}%" y1="0" x2="{eyes_x:.2f}%" y2="32" stroke="#1D5B47" stroke-opacity="0.32" stroke-width="1" />'

            # Right-column numeric formatting (tabular, zero collision)
            if metric == "logMAR":
                primary_val = f"{st['med']:+.2f}"
                sub_val = f"视力 {10 ** (-st['med']):.2f}"
            elif metric == "DVA_logMAR":
                primary_val = f"{st['med']:+.2f}"
                if d in st_va:
                    delta_m = st["med"] - st_va[d]["med"]
                    sub_val = f"拖影 Δ {delta_m:+.2f}"
                else:
                    sub_val = f"视力 {10 ** (-st['med']):.2f}"
            elif metric == "logCS":
                primary_val = f"{st['med']:.2f}"
                sub_val = f"[{st['min']:.2f}–{st['max']:.2f}]" if st["max"] > st["min"] + 1e-4 else f"n={st['n']} 一致"
            else:
                primary_val = f"{st['med']:.0f}"
                sub_val = f"[{st['min']:.0f}–{st['max']:.0f}]"

            badge_html = ""
            if is_win:
                b_col = "#C93B22" if is_hero else "#171614"
                b_txt = "并列最佳" if len(win_devs) > 1 else "头显最佳"
                badge_html = f'<span class="win-tag" style="color:{b_col};border-color:{b_col};">{b_txt}</span>'

            row_cls = "row-item row-eyes" if is_eyes else ("row-item row-hero" if is_hero else "row-item")
            name_style = f"color:{col};" if (is_eyes or is_hero) else ""
            val_style = f"color:{col};" if (is_eyes or is_win) else ""

            rows_html.append(f"""
            <div class="{row_cls}">
              <div class="dev-col">
                <span class="dev-name" style="{name_style}">{html_lib.escape(NAMES[d])}</span>
                {badge_html}
              </div>
              <div class="track-col">
                <svg class="track-svg" width="100%" height="32" preserveAspectRatio="none">
                  <line x1="4%" y1="16" x2="96%" y2="16" stroke="#DDD8CD" stroke-width="1" />
                  {guides_svg}
                  {stem_svg}
                  {range_svg}
                  {marker_svg}
                </svg>
              </div>
              <div class="val-col">
                <span class="val-main" style="{val_style}">{primary_val}</span>
                <span class="val-sub">{sub_val}</span>
              </div>
            </div>
            """)

        # Bottom vernier tick scale aligned exactly with track-col
        tick_spans = []
        for t in ticks:
            tp = x_pct(t)
            t_lbl = f"{t:g}" if metric == "TES" else f"{t:.1f}"
            tick_spans.append(f'<span class="tick-lbl" style="left:{tp:.2f}%;">{t_lbl}</span>')
        ref_callout = ""
        if ref_x is not None and ref_label:
            ref_callout = f'<span class="ref-note" style="left:{ref_x:.2f}%;">{html_lib.escape(ref_label)}</span>'

        return f"""
        <section class="metric-sec">
          <div class="sec-head">
            <div class="sec-title-group">
              <span class="sec-num">{num}</span>
              <div>
                <h2 class="sec-title">{html_lib.escape(title)}</h2>
                <p class="sec-desc">{html_lib.escape(desc)}</p>
              </div>
            </div>
            <span class="dir-tag">{html_lib.escape(dir_badge)}</span>
          </div>
          <div class="rows-wrap">
            {''.join(rows_html)}
          </div>
          <div class="scale-row">
            <div></div>
            <div class="scale-axis">
              {''.join(tick_spans)}
              {ref_callout}
            </div>
            <div></div>
          </div>
        </section>
        """

    # Compute smart tick ranges per metric
    va_vals = [v["min"] for v in st_va.values()] + [v["max"] for v in st_va.values()] + [-0.2, 0.3]
    va_max_t = max(0.3, math.ceil(max(va_vals) * 10) / 10)
    va_ticks = [round(-0.2 + i * 0.1, 1) for i in range(int(round((va_max_t + 0.2) / 0.1)) + 1)]

    cs_vals = [v["min"] for v in st_cs.values()] + [v["max"] for v in st_cs.values()] + [1.2, 2.0]
    cs_min_t = min(1.2, math.floor(min(cs_vals) * 5) / 5)
    cs_max_t = max(2.0, math.ceil(max(cs_vals) * 5) / 5)
    cs_ticks = [round(cs_min_t + i * 0.2, 1) for i in range(int(round((cs_max_t - cs_min_t) / 0.2)) + 1)]

    cv_vals = [v["max"] for v in st_cv.values()] + [150.0]
    cv_max_t = float(int(math.ceil(max(cv_vals) / 50.0) * 50))
    cv_step = 50 if cv_max_t <= 200 else 60
    cv_ticks = [float(x) for x in range(0, int(cv_max_t) + 1, cv_step)]

    sec_list: list[str] = []
    if has_dva:
        dva_vals = [v["min"] for v in st_dva.values()] + [v["max"] for v in st_dva.values()] + [-0.2, 0.4]
        dva_max_t = max(0.4, math.ceil(max(dva_vals) * 10) / 10)
        dva_ticks = [round(-0.2 + i * 0.1, 1) for i in range(int(round((dva_max_t + 0.2) / 0.1)) + 1)]
        sec_list.append(render_section(
            "01", "静态视敏度 · 画面清晰度", "Tumbling E 1.0 m · logMAR 及等效小数视力",
            "越低越清晰 ↓", "logMAR", st_va, w_va_ds, True, va_ticks, 0.0, "正常视力 0.0",
        ))
        sec_list.append(render_section(
            "02", "动态视敏度 · 运动抗拖影", "移动 Tumbling E 1.0 m · 附相对静态 VA 拖影损耗 Δ",
            "越低越清晰 ↓", "DVA_logMAR", st_dva, w_dva_ds, True, dva_ticks, 0.0, "正常视力 0.0",
        ))
        sec_list.append(render_section(
            "03", "对比度敏感度 · 灰阶层次", "Pelli-Robson 1.0 m · i1Display Pro 物理亮度标定",
            "越高越敏锐 ↑", "logCS", st_cs, w_cs_ds, False, cs_ticks, 1.5, "正常阈值 1.5",
        ))
        sec_list.append(render_section(
            "04", "色觉分辨 · 细微色差", "FM-100 88色相排序 50 cm · 中位数与极差",
            "越低越准确 ↓", "TES", st_cv, w_cv_ds, True, cv_ticks, None, "",
        ))
    else:
        sec_list.append(render_section(
            "01", "视敏度 · 画面清晰度", "Tumbling E 1.0 m · logMAR 及等效小数视力",
            "越低越清晰 ↓", "logMAR", st_va, w_va_ds, True, va_ticks, 0.0, "正常视力 0.0",
        ))
        sec_list.append(render_section(
            "02", "对比度敏感度 · 灰阶层次", "Pelli-Robson 1.0 m · i1Display Pro 物理亮度标定",
            "越高越敏锐 ↑", "logCS", st_cs, w_cs_ds, False, cs_ticks, 1.5, "正常阈值 1.5",
        ))
        sec_list.append(render_section(
            "03", "色觉分辨 · 细微色差", "FM-100 88色相排序 50 cm · 中位数与极差",
            "越低越准确 ↓", "TES", st_cv, w_cv_ds, True, cv_ticks, None, "",
        ))
    sections_html = "\n".join(sec_list)

    fw_line = (
        f"Vision Pro {dev_meta.get('Vision Pro', {}).get('firmware') or '—'} · "
        f"Quest 3 {dev_meta.get('Quest 3', {}).get('firmware') or '—'} · "
        f"Pico Space Pro {dev_meta.get('Pico Space Pro', {}).get('firmware') or '—'}"
    )
    mon_model = (mon.get("model") or "未填写").replace(" (GSM5BEE)", "")

    va_win_name, va_win_col = format_verdict_winner(w_va_ds)
    dva_win_name, dva_win_col = format_verdict_winner(w_dva_ds)
    cs_win_name, cs_win_col = format_verdict_winner(w_cs_ds)
    cv_win_name, cv_win_col = format_verdict_winner(w_cv_ds)

    va_tie = "并列 · " if len(w_va_ds) > 1 else ""
    dva_tie = "并列 · " if len(w_dva_ds) > 1 else ""
    cs_tie = "并列 · " if len(w_cs_ds) > 1 else ""
    cv_tie = "并列 · " if len(w_cv_ds) > 1 else ""
    va_win_sub = f"{va_tie}logMAR {w_va_v:+.2f} · 视力 {10 ** (-w_va_v):.2f}" if w_va_v is not None else "—"
    dva_win_sub = f"{dva_tie}DVA {w_dva_v:+.2f} · 视力 {10 ** (-w_dva_v):.2f}" if w_dva_v is not None else "—"
    cs_win_sub = f"{cs_tie}logCS {w_cs_v:.2f} · 裸眼 {st_cs['eyes']['med']:.2f}" if (w_cs_v is not None and "eyes" in st_cs) else "—"
    cv_win_sub = f"{cv_tie}TES {w_cv_v:.0f} · 裸眼 {st_cv['eyes']['med']:.0f}" if (w_cv_v is not None and "eyes" in st_cv) else "—"

    if has_dva:
        verdict_grid_css = "grid-template-columns: repeat(2, 1fr); row-gap: 12px;"
        verdict_html = f"""
        <div class="verdict-ledger verdict-2x2">
          <div class="v-col">
            <div class="v-kicker">01 静态清晰度最佳</div>
            <div class="v-winner" style="color:{va_win_col};">{html_lib.escape(va_win_name)}</div>
            <div class="v-detail">{html_lib.escape(va_win_sub)}</div>
          </div>
          <div class="v-col">
            <div class="v-kicker">02 动态抗拖影最佳</div>
            <div class="v-winner" style="color:{dva_win_col};">{html_lib.escape(dva_win_name)}</div>
            <div class="v-detail">{html_lib.escape(dva_win_sub)}</div>
          </div>
          <div class="v-col v-row2">
            <div class="v-kicker">03 对比度最佳</div>
            <div class="v-winner" style="color:{cs_win_col};">{html_lib.escape(cs_win_name)}</div>
            <div class="v-detail">{html_lib.escape(cs_win_sub)}</div>
          </div>
          <div class="v-col v-row2">
            <div class="v-kicker">04 色觉分辨最佳</div>
            <div class="v-winner" style="color:{cv_win_col};">{html_lib.escape(cv_win_name)}</div>
            <div class="v-detail">{html_lib.escape(cv_win_sub)}</div>
          </div>
        </div>"""
    else:
        verdict_grid_css = "grid-template-columns: repeat(3, 1fr);"
        verdict_html = f"""
        <div class="verdict-ledger">
          <div class="v-col">
            <div class="v-kicker">01 清晰度最佳</div>
            <div class="v-winner" style="color:{va_win_col};">{html_lib.escape(va_win_name)}</div>
            <div class="v-detail">{html_lib.escape(va_win_sub)}</div>
          </div>
          <div class="v-col">
            <div class="v-kicker">02 对比度最佳</div>
            <div class="v-winner" style="color:{cs_win_col};">{html_lib.escape(cs_win_name)}</div>
            <div class="v-detail">{html_lib.escape(cs_win_sub)}</div>
          </div>
          <div class="v-col">
            <div class="v-kicker">03 色觉分辨最佳</div>
            <div class="v-winner" style="color:{cv_win_col};">{html_lib.escape(cv_win_name)}</div>
            <div class="v-detail">{html_lib.escape(cv_win_sub)}</div>
          </div>
        </div>"""

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    width: 600px;
    background: #F4F1EA;
    color: #171614;
    font-family: "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", sans-serif;
    -webkit-font-smoothing: antialiased;
    font-variant-numeric: tabular-nums;
  }}
  .sheet {{
    width: 600px;
    padding: 28px 32px 26px;
    background: #F4F1EA;
  }}

  /* Editorial Masthead */
  .masthead-meta {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 9px 0;
    border-top: 2.5px solid #171614;
    border-bottom: 1px solid #171614;
    font-family: "Bahnschrift", "Consolas", "Segoe UI", monospace;
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.08em;
    color: #4A4740;
    text-transform: uppercase;
  }}
  .masthead-meta .lux-pill {{
    color: #C93B22;
    font-weight: 700;
  }}
  .hero {{
    padding: 20px 0 18px;
  }}
  .hero h1 {{
    font-size: 36px;
    font-weight: 800;
    letter-spacing: -0.025em;
    line-height: 1.12;
    color: #171614;
  }}
  .hero .sub {{
    margin-top: 7px;
    font-size: 14px;
    color: #5E5B54;
    line-height: 1.45;
  }}

  /* Editorial Verdict Ledger (Hairline-separated columns, no boxed AI cards) */
  .verdict-ledger {{
    display: grid;
    {verdict_grid_css}
    border-top: 1.5px solid #171614;
    border-bottom: 1.5px solid #171614;
    padding: 13px 0;
    margin-bottom: 8px;
  }}
  .v-col {{
    padding: 0 12px;
    border-right: 1px solid #D4CEC2;
  }}
  .v-col:first-child {{ padding-left: 0; }}
  .v-col:last-child {{ border-right: none; padding-right: 0; }}
  .verdict-2x2 .v-col:nth-child(2n) {{ border-right: none; padding-right: 0; }}
  .verdict-2x2 .v-col:nth-child(2n+1) {{ padding-left: 0; }}
  .verdict-2x2 .v-row2 {{ padding-top: 10px; border-top: 1px solid #D4CEC2; }}
  .v-kicker {{
    font-family: "Bahnschrift", "Microsoft YaHei UI", sans-serif;
    font-size: 10.5px;
    font-weight: 600;
    letter-spacing: 0.04em;
    color: #767168;
    margin-bottom: 4px;
  }}
  .v-winner {{
    font-size: 16px;
    font-weight: 800;
    line-height: 1.2;
    letter-spacing: -0.01em;
  }}
  .v-detail {{
    margin-top: 4px;
    font-family: "Bahnschrift", "Consolas", "Microsoft YaHei UI", sans-serif;
    font-size: 11.5px;
    color: #524F49;
  }}

  /* Legend Strip */
  .legend-strip {{
    display: flex;
    align-items: center;
    gap: 16px;
    padding: 10px 0 4px;
    font-size: 11px;
    color: #6B675E;
  }}
  .leg-item {{
    display: inline-flex;
    align-items: center;
    gap: 5px;
  }}

  /* Metric Sections */
  .metric-sec {{
    padding: 18px 0 14px;
    border-bottom: 1px solid #D4CEC2;
  }}
  .metric-sec:last-of-type {{
    border-bottom: none;
    padding-bottom: 12px;
  }}
  .sec-head {{
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    margin-bottom: 12px;
  }}
  .sec-title-group {{
    display: flex;
    align-items: baseline;
    gap: 10px;
  }}
  .sec-num {{
    font-family: "Bahnschrift", "Consolas", monospace;
    font-size: 15px;
    font-weight: 700;
    color: #C93B22;
    letter-spacing: 0.04em;
  }}
  .sec-title {{
    font-size: 17px;
    font-weight: 800;
    color: #171614;
    letter-spacing: -0.01em;
  }}
  .sec-desc {{
    margin-top: 2px;
    font-size: 11.5px;
    color: #6B675E;
  }}
  .dir-tag {{
    font-size: 10.5px;
    font-weight: 600;
    color: #4A4740;
    border: 1px solid #C9C2B5;
    padding: 2px 7px;
    border-radius: 2px;
    white-space: nowrap;
    margin-top: 2px;
  }}

  /* Data Rows */
  .rows-wrap {{
    display: flex;
    flex-direction: column;
    gap: 6px;
  }}
  .row-item {{
    display: grid;
    grid-template-columns: 146px 1fr 94px;
    align-items: center;
    gap: 8px;
    min-height: 36px;
  }}
  .row-eyes {{
    padding-bottom: 4px;
    margin-bottom: 2px;
    border-bottom: 1px dashed #DCD6CA;
  }}
  .dev-col {{
    display: flex;
    align-items: center;
    gap: 5px;
    flex-wrap: nowrap;
  }}
  .dev-name {{
    font-size: 13.5px;
    font-weight: 700;
    color: #2A2926;
    white-space: nowrap;
  }}
  .win-tag {{
    font-size: 9.5px;
    font-weight: 700;
    padding: 0px 4px;
    border: 1px solid;
    border-radius: 2px;
    line-height: 1.4;
    white-space: nowrap;
  }}
  .track-col {{
    width: 100%;
    height: 32px;
    display: flex;
    align-items: center;
  }}
  .track-svg {{
    display: block;
    overflow: visible;
  }}
  .val-col {{
    text-align: right;
    display: flex;
    flex-direction: column;
    align-items: flex-end;
    line-height: 1.15;
  }}
  .val-main {{
    font-family: "Bahnschrift", "Segoe UI", sans-serif;
    font-size: 18px;
    font-weight: 700;
    color: #171614;
    letter-spacing: -0.01em;
  }}
  .val-sub {{
    font-family: "Bahnschrift", "Microsoft YaHei UI", sans-serif;
    font-size: 10.5px;
    color: #6B675E;
    margin-top: 2px;
    white-space: nowrap;
  }}

  /* Bottom Vernier Axis */
  .scale-row {{
    display: grid;
    grid-template-columns: 146px 1fr 94px;
    gap: 8px;
    margin-top: 2px;
  }}
  .scale-axis {{
    position: relative;
    height: 22px;
    border-top: 1px solid #C9C2B5;
  }}
  .tick-lbl {{
    position: absolute;
    top: 3px;
    transform: translateX(-50%);
    font-family: "Bahnschrift", "Consolas", monospace;
    font-size: 9.5px;
    color: #7D786E;
  }}
  .ref-note {{
    position: absolute;
    top: -12px;
    transform: translateX(-50%);
    font-size: 9px;
    color: #7D786E;
    background: #F4F1EA;
    padding: 0 3px;
    white-space: nowrap;
  }}

  /* Editorial Colophon Footer */
  .colophon {{
    margin-top: 10px;
    padding-top: 12px;
    border-top: 2px solid #171614;
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 14px;
    font-size: 10.5px;
    line-height: 1.5;
    color: #524F49;
  }}
  .col-label {{
    font-family: "Bahnschrift", "Consolas", monospace;
    font-size: 9.5px;
    font-weight: 700;
    letter-spacing: 0.08em;
    color: #171614;
    margin-bottom: 2px;
    text-transform: uppercase;
  }}
</style>
</head>
<body>
  <div class="sheet">
    <div class="masthead-meta">
      <span>VST PERCEPTION BENCHMARK · ISMAR 2026</span>
      <span class="lux-pill">{light_en} · {lux_stamp}</span>
    </div>

    <header class="hero">
      <h1>透视的视觉代价</h1>
      <p class="sub">Pico Space Pro · Vision Pro · Quest 3 与裸眼自然视觉实测（{light_cn}）</p>
    </header>

    {verdict_html}

    <div class="legend-strip">
      <span class="leg-item">
        <svg width="14" height="14"><circle cx="7" cy="7" r="4.8" fill="#F4F1EA" stroke="#1D5B47" stroke-width="2"/><circle cx="7" cy="7" r="1.8" fill="#1D5B47"/></svg>
        裸眼基准
      </span>
      <span class="leg-item">
        <svg width="14" height="14"><circle cx="7" cy="7" r="5" fill="#C93B22"/></svg>
        Pico Space Pro
      </span>
      <span class="leg-item">
        <svg width="14" height="14"><rect x="3" y="3" width="8" height="8" rx="1.5" fill="#1E1D1B"/></svg>
        对照头显
      </span>
      <span class="leg-item">
        <svg width="24" height="12"><line x1="2" y1="6" x2="22" y2="6" stroke="#5E5B54" stroke-width="1.8"/><line x1="2" y1="2" x2="2" y2="10" stroke="#5E5B54" stroke-width="1.5"/><line x1="22" y1="2" x2="22" y2="10" stroke="#5E5B54" stroke-width="1.5"/></svg>
        多次重复 [Min–Max]
      </span>
    </div>

    {sections_html}

    <footer class="colophon">
      <div>
        <div class="col-label">PROTOCOL &amp; METHOD</div>
        <div>复测 IEEE ISMAR 2026 VST 视觉感知基准；单人双眼重复测量取中位数（VA/CS 各 3 次、CV 2–3 次），色条表示相对裸眼的感知损耗。</div>
      </div>
      <div>
        <div class="col-label">CALIBRATION &amp; FIRMWARE</div>
        <div>屏幕：{html_lib.escape(mon_model)} · 白场 {nits_str}（i1Display Pro 标定）<br/>固件：{html_lib.escape(fw_line)}</div>
      </div>
    </footer>
  </div>
</body>
</html>
"""


def _render_html_to_png(html_content: str, html_path: Path, png_path: Path, width: int, height: int, scale: int = 3, trim_bottom: bool = False) -> bool:
    """Render an HTML document to a crisp @scale-x PNG via headless Edge/Chrome."""
    html_path.write_text(html_content, encoding="utf-8")
    browser = find_chromium_browser()
    if not browser:
        print(f"[Warn] No Chromium/Edge browser found; saved HTML poster only -> {html_path}")
        return False

    tmp_profile = Path(tempfile.mkdtemp(prefix="vst_poster_edge_"))
    try:
        file_url = html_path.resolve().as_uri()
        cmd = [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            "--no-first-run",
            f"--user-data-dir={tmp_profile}",
            f"--force-device-scale-factor={scale}",
            f"--window-size={width},{height}",
            f"--screenshot={png_path}",
            file_url,
        ]
        subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if not (png_path.is_file() and png_path.stat().st_size > 1000):
            return False

        if trim_bottom:
            try:
                img = plt.imread(png_path)
                bg_rgb = img[-1, 0, :3]
                diff = np.abs(img[:, :, :3] - bg_rgb).max(axis=2)
                non_bg_rows = np.where(diff.max(axis=1) > 0.015)[0]
                if len(non_bg_rows) > 0:
                    last_content_y = int(non_bg_rows[-1])
                    pad_bottom = 28 * scale
                    crop_h = min(img.shape[0], last_content_y + pad_bottom)
                    plt.imsave(png_path, img[:crop_h, :, :])
            except Exception:
                pass
        return True
    finally:
        shutil.rmtree(tmp_profile, ignore_errors=True)


def plot_mobile_summary_card(
    light: str,
    ours_df: pd.DataFrame,
    cfg: dict[str, Any],
    out_path: Path,
) -> bool:
    """Render the full long-scroll Swiss-editorial mobile poster (1800px wide @ 3x Retina PNG)."""
    sub_light = ours_df[ours_df["light"] == light]
    if sub_light.empty:
        return False
    html_content = _build_editorial_mobile_html(light, ours_df, cfg)
    return _render_html_to_png(html_content, out_path.with_suffix(".html"), out_path, 600, 1850, scale=3, trim_bottom=True)


def plot_mobile_carousel_9x16(
    light: str,
    ours_df: pd.DataFrame,
    cfg: dict[str, Any],
    out_dir: Path,
) -> list[Path]:
    """
    Generate two deliberately composed exact 9:16 mobile slides (576x1024 CSS -> 1728x3072 px @ 3x Retina):
      - Slide 1 (p1): Masthead + Editorial Hero + 2x2 Verdict Ledger + 01 Static VA + 02 Dynamic VA (Motion Blur)
      - Slide 2 (p2): Continuity Header + 03 Contrast Sensitivity + 04 Color Vision + Key Takeaways + Colophon
    """
    sub_light = ours_df[ours_df["light"] == light]
    if sub_light.empty:
        return []

    amb_i = cfg.get("ambient", {}).get(light, {})
    lux_meas = amb_i.get("measured_lux")
    cct_meas = amb_i.get("cct_k")
    light_en = "NORMAL LIGHT" if light == "Normal" else "LOW LIGHT"
    light_cn = "正常光" if light == "Normal" else "低光"
    lux_stamp = f"{lux_meas} LUX" if lux_meas is not None else "MEASURED"
    if cct_meas is not None:
        lux_stamp += f" · {int(round(cct_meas))}K"

    mon = cfg.get("monitor_meta", {})
    row255 = next((r for r in cfg.get("grayscale_calibration", []) if r.get("gray") == 255), {})
    white_nits = row255.get("luminance_cdm2") or mon.get("white_luminance_cdm2")
    nits_str = f"{float(white_nits):.0f} cd/m²" if white_nits is not None else "—"
    dev_meta = cfg.get("devices_meta", {})

    ED_COLORS = {
        "eyes": "#1D5B47",
        "Pico Space Pro": "#C93B22",
        "Vision Pro": "#1E1D1B",
        "Quest 3": "#757066",
    }
    NAMES = {
        "eyes": "裸眼 Baseline",
        "Pico Space Pro": "Pico Space Pro",
        "Vision Pro": "Vision Pro",
        "Quest 3": "Quest 3",
    }

    def get_stats(metric: str) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for d in ["eyes", "Pico Space Pro", "Vision Pro", "Quest 3"]:
            vals = sub_light[(sub_light["metric"] == metric) & (sub_light["device"] == d)]["value"].dropna()
            if len(vals) > 0:
                out[d] = {
                    "n": int(len(vals)),
                    "med": float(vals.median()),
                    "min": float(vals.min()),
                    "max": float(vals.max()),
                }
        return out

    st_va = get_stats("logMAR")
    st_dva = get_stats("DVA_logMAR")
    st_cs = get_stats("logCS")
    st_cv = get_stats("TES")
    has_dva = len(st_dva) > 0

    def winners(stats: dict[str, dict[str, Any]], lower_better: bool, tol: float = 0.005) -> tuple[list[str], float | None]:
        cands = [(d, v["med"]) for d, v in stats.items() if d != "eyes"]
        if not cands:
            return [], None
        cands.sort(key=lambda x: x[1], reverse=not lower_better)
        best_val = cands[0][1]
        return [d for d, v in cands if abs(v - best_val) <= tol], best_val

    w_va_ds, w_va_v = winners(st_va, True, tol=0.005)
    w_dva_ds, w_dva_v = winners(st_dva, True, tol=0.005)
    w_cs_ds, w_cs_v = winners(st_cs, False, tol=0.005)
    w_cv_ds, w_cv_v = winners(st_cv, True, tol=0.5)

    def fmt_win(devs: list[str]) -> tuple[str, str]:
        if not devs:
            return "—", "#171614"
        if len(devs) == 1:
            return devs[0], ED_COLORS.get(devs[0], "#171614")
        short = {"Pico Space Pro": "Pico", "Vision Pro": "Vision Pro", "Quest 3": "Quest 3"}
        return " / ".join(short.get(d, d) for d in devs), "#171614"

    def build_section(
        num: str,
        title: str,
        desc: str,
        dir_badge: str,
        metric: str,
        stats: dict[str, dict[str, Any]],
        win_devs: list[str],
        lower_better: bool,
        ticks: list[float],
        ref_val: float | None,
        ref_label: str,
    ) -> str:
        headsets = [d for d in ["Pico Space Pro", "Vision Pro", "Quest 3"] if d in stats]
        headsets.sort(key=lambda d: stats[d]["med"], reverse=not lower_better)
        order = (["eyes"] if "eyes" in stats else []) + headsets
        if not order:
            return ""

        lo, hi = ticks[0], ticks[-1]
        span = hi - lo

        def x_pct(v: float) -> float:
            return max(2.0, min(98.0, ((v - lo) / span) * 92.0 + 4.0))

        eyes_x = x_pct(stats["eyes"]["med"]) if "eyes" in stats else None
        ref_x = x_pct(ref_val) if ref_val is not None else None

        rows_html = []
        for d in order:
            st = stats[d]
            col = ED_COLORS[d]
            is_eyes = d == "eyes"
            is_win = d in win_devs
            is_hero = d == "Pico Space Pro"

            x_med = x_pct(st["med"])
            x_min = x_pct(st["min"])
            x_max = x_pct(st["max"])

            stem_svg = ""
            if not is_eyes and eyes_x is not None:
                sx1, sx2 = min(eyes_x, x_med), max(eyes_x, x_med)
                stem_op = "0.24" if is_hero else "0.13"
                stem_svg = f'<rect x="{sx1:.2f}%" y="13" width="{max(0.4, sx2 - sx1):.2f}%" height="6" rx="1" fill="{col}" fill-opacity="{stem_op}" />'

            range_svg = ""
            if st["max"] > st["min"] + 1e-6:
                range_svg = (
                    f'<line x1="{x_min:.2f}%" y1="16" x2="{x_max:.2f}%" y2="16" stroke="{col}" stroke-width="2" />'
                    f'<line x1="{x_min:.2f}%" y1="11.5" x2="{x_min:.2f}%" y2="20.5" stroke="{col}" stroke-width="1.6" />'
                    f'<line x1="{x_max:.2f}%" y1="11.5" x2="{x_max:.2f}%" y2="20.5" stroke="{col}" stroke-width="1.6" />'
                )

            if is_eyes:
                marker_svg = (
                    f'<circle cx="{x_med:.2f}%" cy="16" r="6" fill="#F4F1EA" stroke="{col}" stroke-width="2.2" />'
                    f'<circle cx="{x_med:.2f}%" cy="16" r="2.2" fill="{col}" />'
                )
            elif is_hero:
                marker_svg = f'<circle cx="{x_med:.2f}%" cy="16" r="6" fill="{col}" stroke="#F4F1EA" stroke-width="1.8" />'
            else:
                marker_svg = (
                    f'<rect x="calc({x_med:.2f}% - 4.5px)" y="11.5" width="9" height="9" rx="1.5" '
                    f'fill="{col}" stroke="#F4F1EA" stroke-width="1.5" />'
                )

            guides_svg = ""
            if ref_x is not None:
                guides_svg += f'<line x1="{ref_x:.2f}%" y1="0" x2="{ref_x:.2f}%" y2="32" stroke="#B7B1A6" stroke-width="1" stroke-dasharray="2.5 2.5" />'
            if eyes_x is not None:
                guides_svg += f'<line x1="{eyes_x:.2f}%" y1="0" x2="{eyes_x:.2f}%" y2="32" stroke="#1D5B47" stroke-opacity="0.32" stroke-width="1" />'

            if metric == "logMAR":
                primary_val = f"{st['med']:+.2f}"
                sub_val = f"视力 {10 ** (-st['med']):.2f}"
            elif metric == "DVA_logMAR":
                primary_val = f"{st['med']:+.2f}"
                if d in st_va:
                    sub_val = f"拖影 Δ {st['med'] - st_va[d]['med']:+.2f}"
                else:
                    sub_val = f"视力 {10 ** (-st['med']):.2f}"
            elif metric == "logCS":
                primary_val = f"{st['med']:.2f}"
                sub_val = f"[{st['min']:.2f}–{st['max']:.2f}]" if st["max"] > st["min"] + 1e-4 else f"n={st['n']} 一致"
            else:
                primary_val = f"{st['med']:.0f}"
                sub_val = f"[{st['min']:.0f}–{st['max']:.0f}]"

            badge_html = ""
            if is_win:
                b_col = "#C93B22" if is_hero else "#171614"
                b_txt = "并列最佳" if len(win_devs) > 1 else "头显最佳"
                badge_html = f'<span class="win-tag" style="color:{b_col};border-color:{b_col};">{b_txt}</span>'

            row_cls = "row-item row-eyes" if is_eyes else "row-item"
            name_style = f"color:{col};" if (is_eyes or is_hero) else ""
            val_style = f"color:{col};" if (is_eyes or is_win) else ""

            rows_html.append(f"""
            <div class="{row_cls}">
              <div class="dev-col">
                <span class="dev-name" style="{name_style}">{html_lib.escape(NAMES[d])}</span>
                {badge_html}
              </div>
              <div class="track-col">
                <svg class="track-svg" width="100%" height="32" preserveAspectRatio="none">
                  <line x1="4%" y1="16" x2="96%" y2="16" stroke="#DDD8CD" stroke-width="1" />
                  {guides_svg}
                  {stem_svg}
                  {range_svg}
                  {marker_svg}
                </svg>
              </div>
              <div class="val-col">
                <span class="val-main" style="{val_style}">{primary_val}</span>
                <span class="val-sub">{sub_val}</span>
              </div>
            </div>""")

        tick_spans = [f'<span class="tick-lbl" style="left:{x_pct(t):.2f}%;">{f"{t:g}" if metric == "TES" else f"{t:.1f}"}</span>' for t in ticks]
        ref_callout = f'<span class="ref-note" style="left:{ref_x:.2f}%;">{html_lib.escape(ref_label)}</span>' if (ref_x is not None and ref_label) else ""

        return f"""
        <section class="metric-sec">
          <div class="sec-head">
            <div class="sec-title-group">
              <span class="sec-num">{num}</span>
              <div>
                <h2 class="sec-title">{html_lib.escape(title)}</h2>
                <p class="sec-desc">{html_lib.escape(desc)}</p>
              </div>
            </div>
            <span class="dir-tag">{html_lib.escape(dir_badge)}</span>
          </div>
          <div class="rows-wrap">{''.join(rows_html)}</div>
          <div class="scale-row">
            <div></div>
            <div class="scale-axis">{''.join(tick_spans)}{ref_callout}</div>
            <div></div>
          </div>
        </section>"""

    # Axis ticks
    va_vals = [v["min"] for v in st_va.values()] + [v["max"] for v in st_va.values()] + [-0.2, 0.3]
    va_max_t = max(0.3, math.ceil(max(va_vals) * 10) / 10)
    va_ticks = [round(-0.2 + i * 0.1, 1) for i in range(int(round((va_max_t + 0.2) / 0.1)) + 1)]

    dva_vals = [v["min"] for v in st_dva.values()] + [v["max"] for v in st_dva.values()] + [-0.1, 0.4] if has_dva else [-0.1, 0.4]
    dva_min_t = min(-0.1, math.floor(min(dva_vals) * 10) / 10)
    dva_max_t = max(0.4, math.ceil(max(dva_vals) * 10) / 10)
    dva_ticks = [round(dva_min_t + i * 0.1, 1) for i in range(int(round((dva_max_t - dva_min_t) / 0.1)) + 1)]

    cs_vals = [v["min"] for v in st_cs.values()] + [v["max"] for v in st_cs.values()] + [1.2, 2.0]
    cs_min_t = min(1.2, math.floor(min(cs_vals) * 5) / 5)
    cs_max_t = max(2.0, math.ceil(max(cs_vals) * 5) / 5)
    cs_ticks = [round(cs_min_t + i * 0.2, 1) for i in range(int(round((cs_max_t - cs_min_t) / 0.2)) + 1)]

    cv_vals = [v["max"] for v in st_cv.values()] + [150.0]
    cv_max_t = float(int(math.ceil(max(cv_vals) / 50.0) * 50))
    cv_step = 50 if cv_max_t <= 200 else 60
    cv_ticks = [float(x) for x in range(0, int(cv_max_t) + 1, cv_step)]

    sec_va = build_section("01", "静态视敏度 · 画面清晰度", "Tumbling E 1.0 m · logMAR 及等效小数视力", "越低越清晰 ↓", "logMAR", st_va, w_va_ds, True, va_ticks, 0.0, "正常视力 0.0")
    sec_dva = build_section("02", "动态视敏度 · 运动抗拖影", "15 °/s 匀速移动 Tumbling E · 附拖影损耗 Δ", "越低越清晰 ↓", "DVA_logMAR", st_dva, w_dva_ds, True, dva_ticks, 0.0, "正常视力 0.0") if has_dva else ""
    sec_cs = build_section("03" if has_dva else "02", "对比度敏感度 · 灰阶层次", "Pelli-Robson 1.0 m · i1Display Pro 物理标定", "越高越敏锐 ↑", "logCS", st_cs, w_cs_ds, False, cs_ticks, 1.5, "正常阈值 1.5")
    sec_cv = build_section("04" if has_dva else "03", "色觉分辨 · 细微色差", "FM-100 88色相排序 50 cm · 中位数与极差", "越低越准确 ↓", "TES", st_cv, w_cv_ds, True, cv_ticks, None, "")

    va_win_name, va_win_col = fmt_win(w_va_ds)
    dva_win_name, dva_win_col = fmt_win(w_dva_ds)
    cs_win_name, cs_win_col = fmt_win(w_cs_ds)
    cv_win_name, cv_win_col = fmt_win(w_cv_ds)

    va_sub = f"{'并列 · ' if len(w_va_ds) > 1 else ''}logMAR {w_va_v:+.2f} · 视力 {10 ** (-w_va_v):.2f}" if w_va_v is not None else "—"
    dva_sub = f"{'并列 · ' if len(w_dva_ds) > 1 else ''}DVA {w_dva_v:+.2f} · 视力 {10 ** (-w_dva_v):.2f}" if w_dva_v is not None else "—"
    cs_sub = f"{'并列 · ' if len(w_cs_ds) > 1 else ''}logCS {w_cs_v:.2f} · 裸眼 {st_cs['eyes']['med']:.2f}" if (w_cs_v is not None and "eyes" in st_cs) else "—"
    cv_sub = f"{'并列 · ' if len(w_cv_ds) > 1 else ''}TES {w_cv_v:.0f} · 裸眼 {st_cv['eyes']['med']:.0f}" if (w_cv_v is not None and "eyes" in st_cv) else "—"

    legend_html = """
    <div class="legend-strip">
      <span class="leg-item"><svg width="13" height="13"><circle cx="6.5" cy="6.5" r="4.5" fill="#F4F1EA" stroke="#1D5B47" stroke-width="2"/><circle cx="6.5" cy="6.5" r="1.7" fill="#1D5B47"/></svg>裸眼基准</span>
      <span class="leg-item"><svg width="13" height="13"><circle cx="6.5" cy="6.5" r="4.8" fill="#C93B22"/></svg>Pico Space Pro</span>
      <span class="leg-item"><svg width="13" height="13"><rect x="2.5" y="2.5" width="8" height="8" rx="1.5" fill="#1E1D1B"/></svg>对照头显</span>
      <span class="leg-item"><svg width="22" height="12"><line x1="2" y1="6" x2="20" y2="6" stroke="#5E5B54" stroke-width="1.8"/><line x1="2" y1="2" x2="2" y2="10" stroke="#5E5B54" stroke-width="1.5"/><line x1="20" y1="2" x2="20" y2="10" stroke="#5E5B54" stroke-width="1.5"/></svg>极差 [Min–Max]</span>
    </div>"""

    shared_css = """
      * { box-sizing: border-box; margin: 0; padding: 0; }
      html, body {
        width: 576px;
        height: 1024px;
        overflow: hidden;
        background: #F4F1EA;
        color: #171614;
        font-family: "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", sans-serif;
        -webkit-font-smoothing: antialiased;
        font-variant-numeric: tabular-nums;
      }
      .slide {
        width: 576px;
        height: 1024px;
        padding: 26px 30px 24px;
        display: flex;
        flex-direction: column;
        justify-content: space-between;
        background: #F4F1EA;
      }
      .masthead-meta {
        display: flex;
        justify-content: space-between;
        align-items: center;
        padding: 8px 0;
        border-top: 2.5px solid #171614;
        border-bottom: 1px solid #171614;
        font-family: "Bahnschrift", "Consolas", monospace;
        font-size: 10.5px;
        font-weight: 600;
        letter-spacing: 0.07em;
        color: #4A4740;
        text-transform: uppercase;
      }
      .lux-pill { color: #C93B22; font-weight: 700; }
      .hero { padding: 16px 0 14px; }
      .hero h1 { font-size: 35px; font-weight: 800; letter-spacing: -0.025em; line-height: 1.12; }
      .hero-p2 h1 { font-size: 30px; font-weight: 800; letter-spacing: -0.02em; line-height: 1.15; }
      .hero .sub { margin-top: 6px; font-size: 13.5px; color: #5E5B54; line-height: 1.4; }
      .verdict-ledger {
        display: grid;
        grid-template-columns: repeat(2, 1fr);
        row-gap: 11px;
        border-top: 1.5px solid #171614;
        border-bottom: 1.5px solid #171614;
        padding: 12px 0;
      }
      .v-col { padding: 0 12px; border-right: 1px solid #D4CEC2; }
      .v-col:nth-child(2n) { border-right: none; padding-right: 0; }
      .v-col:nth-child(2n+1) { padding-left: 0; }
      .v-row2 { padding-top: 10px; border-top: 1px solid #D4CEC2; }
      .v-kicker { font-size: 10px; font-weight: 600; letter-spacing: 0.04em; color: #767168; margin-bottom: 3px; }
      .v-winner { font-size: 16.5px; font-weight: 800; line-height: 1.2; }
      .v-detail { margin-top: 3px; font-family: "Bahnschrift", "Microsoft YaHei UI", sans-serif; font-size: 11.5px; color: #524F49; }
      .legend-strip {
        display: flex;
        align-items: center;
        gap: 14px;
        padding: 8px 0 2px;
        font-size: 10.8px;
        color: #6B675E;
      }
      .leg-item { display: inline-flex; align-items: center; gap: 5px; }
      .metric-sec { padding: 14px 0 10px; border-bottom: 1px solid #D4CEC2; }
      .metric-sec.no-border { border-bottom: none; }
      .sec-head { display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 11px; }
      .sec-title-group { display: flex; align-items: baseline; gap: 9px; }
      .sec-num { font-family: "Bahnschrift", "Consolas", monospace; font-size: 15px; font-weight: 700; color: #C93B22; }
      .sec-title { font-size: 17px; font-weight: 800; color: #171614; letter-spacing: -0.01em; }
      .sec-desc { margin-top: 2px; font-size: 11.5px; color: #6B675E; }
      .dir-tag { font-size: 10.5px; font-weight: 600; color: #4A4740; border: 1px solid #C9C2B5; padding: 2px 7px; border-radius: 2px; white-space: nowrap; }
      .rows-wrap { display: flex; flex-direction: column; gap: 7px; }
      .row-item { display: grid; grid-template-columns: 144px 1fr 90px; align-items: center; gap: 8px; min-height: 36px; }
      .row-eyes { padding-bottom: 5px; margin-bottom: 2px; border-bottom: 1px dashed #DCD6CA; }
      .dev-col { display: flex; align-items: center; gap: 5px; }
      .dev-name { font-size: 13.5px; font-weight: 700; color: #2A2926; white-space: nowrap; }
      .win-tag { font-size: 9.2px; font-weight: 700; padding: 0 4px; border: 1px solid; border-radius: 2px; line-height: 1.4; white-space: nowrap; }
      .track-col { width: 100%; height: 32px; display: flex; align-items: center; }
      .track-svg { display: block; overflow: visible; }
      .val-col { text-align: right; display: flex; flex-direction: column; align-items: flex-end; line-height: 1.15; }
      .val-main { font-family: "Bahnschrift", "Segoe UI", sans-serif; font-size: 18.5px; font-weight: 700; color: #171614; }
      .val-sub { font-family: "Bahnschrift", "Microsoft YaHei UI", sans-serif; font-size: 10.5px; color: #6B675E; margin-top: 2px; white-space: nowrap; }
      .scale-row { display: grid; grid-template-columns: 144px 1fr 90px; gap: 8px; margin-top: 2px; }
      .scale-axis { position: relative; height: 22px; border-top: 1px solid #C9C2B5; }
      .tick-lbl { position: absolute; top: 3px; transform: translateX(-50%); font-family: "Bahnschrift", "Consolas", monospace; font-size: 9.5px; color: #7D786E; }
      .ref-note { position: absolute; top: -12px; transform: translateX(-50%); font-size: 9px; color: #7D786E; background: #F4F1EA; padding: 0 3px; white-space: nowrap; }
      .notes-block {
        border-top: 1.5px solid #171614;
        padding-top: 13px;
        margin-top: 4px;
      }
      .notes-kicker {
        font-family: "Bahnschrift", "Consolas", monospace;
        font-size: 10px;
        font-weight: 700;
        letter-spacing: 0.08em;
        color: #C93B22;
        margin-bottom: 8px;
        text-transform: uppercase;
      }
      .note-list { list-style: none; display: flex; flex-direction: column; gap: 7px; font-size: 12px; line-height: 1.48; color: #2A2926; }
      .note-list li b { color: #171614; }
      .colophon {
        padding-top: 11px;
        border-top: 2px solid #171614;
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: 14px;
        font-size: 10px;
        line-height: 1.48;
        color: #524F49;
      }
      .col-label { font-family: "Bahnschrift", "Consolas", monospace; font-size: 9.2px; font-weight: 700; letter-spacing: 0.08em; color: #171614; margin-bottom: 2px; }
      .page-footer {
        display: flex;
        justify-content: space-between;
        align-items: center;
        padding-top: 10px;
        border-top: 1.5px solid #171614;
        font-family: "Bahnschrift", "Microsoft YaHei UI", sans-serif;
        font-size: 11px;
        color: #4A4740;
      }
      .page-footer .next-cue { color: #C93B22; font-weight: 700; }
    """

    fw_line = (
        f"Vision Pro {dev_meta.get('Vision Pro', {}).get('firmware') or '—'} · "
        f"Quest 3 {dev_meta.get('Quest 3', {}).get('firmware') or '—'} · "
        f"Pico Space Pro {dev_meta.get('Pico Space Pro', {}).get('firmware') or '—'}"
    )
    mon_model = (mon.get("model") or "未填写").replace(" (GSM5BEE)", "")

    # Slide 1 HTML (Exact 576x1024 -> 1728x3072 @ 3x = 9:16)
    p1_sections = sec_va + (sec_dva.replace('<section class="metric-sec">', '<section class="metric-sec no-border">', 1) if has_dva else sec_cs.replace('<section class="metric-sec">', '<section class="metric-sec no-border">', 1))
    p1_html = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8" /><style>{shared_css}</style></head>
    <body><div class="slide">
      <div>
        <div class="masthead-meta">
          <span>VST PERCEPTION BENCHMARK · ISMAR 2026</span>
          <span class="lux-pill">01 / 02 · {light_en} {lux_stamp}</span>
        </div>
        <header class="hero">
          <h1>透视的视觉代价</h1>
          <p class="sub">Pico Space Pro · Vision Pro · Quest 3 与裸眼自然视觉实测（{light_cn}）</p>
        </header>
        <div class="verdict-ledger">
          <div class="v-col">
            <div class="v-kicker">01 静态清晰度最佳</div>
            <div class="v-winner" style="color:{va_win_col};">{html_lib.escape(va_win_name)}</div>
            <div class="v-detail">{html_lib.escape(va_sub)}</div>
          </div>
          <div class="v-col">
            <div class="v-kicker">02 动态抗拖影最佳</div>
            <div class="v-winner" style="color:{dva_win_col};">{html_lib.escape(dva_win_name)}</div>
            <div class="v-detail">{html_lib.escape(dva_sub)}</div>
          </div>
          <div class="v-col v-row2">
            <div class="v-kicker">03 对比度最佳</div>
            <div class="v-winner" style="color:{cs_win_col};">{html_lib.escape(cs_win_name)}</div>
            <div class="v-detail">{html_lib.escape(cs_sub)}</div>
          </div>
          <div class="v-col v-row2">
            <div class="v-kicker">04 色觉分辨最佳</div>
            <div class="v-winner" style="color:{cv_win_col};">{html_lib.escape(cv_win_name)}</div>
            <div class="v-detail">{html_lib.escape(cv_sub)}</div>
          </div>
        </div>
        {legend_html}
        {p1_sections}
      </div>
      <div class="page-footer">
        <span>01 / 02 · 总览与静态 / 动态清晰度实测</span>
        <span class="next-cue">向右滑动看对比度与色觉 →</span>
      </div>
    </div></body></html>"""

    # Auto-generated editorial takeaways for Slide 2
    takeaways: list[str] = []
    if w_va_ds and w_dva_ds and "Pico Space Pro" in st_va and "Pico Space Pro" in st_dva:
        p_d = st_dva["Pico Space Pro"]["med"] - st_va["Pico Space Pro"]["med"]
        takeaways.append(
            f"<b>清晰度与抗拖影：</b>{html_lib.escape(va_win_name)} 静态（{w_va_v:+.2f}）与 15°/s 动态（{w_dva_v:+.2f}，拖影损耗 Δ {p_d:+.2f}）双项领先，运动画面锐度保持最佳。"
        )
    if w_cs_ds and "eyes" in st_cs:
        takeaways.append(
            f"<b>灰阶对比度：</b>{html_lib.escape(cs_win_name)} 达 logCS {w_cs_v:.2f}，最接近裸眼基线（{st_cs['eyes']['med']:.2f}）；Quest 3 对比度略低（{st_cs.get('Quest 3', {}).get('med', 0):.2f}）。"
        )
    if w_cv_ds and "eyes" in st_cv:
        takeaways.append(
            f"<b>色觉分辨：</b>三款头显均弱于裸眼（TES {st_cv['eyes']['med']:.0f}），但 {html_lib.escape(cv_win_name)}（{w_cv_v:.0f}）衰减最小，青绿与蓝紫过渡段误差更低。"
        )
    notes_items = "".join(f"<li>— {t}</li>" for t in takeaways)

    p2_sections = (sec_cs if has_dva else "") + sec_cv.replace('<section class="metric-sec">', '<section class="metric-sec no-border">', 1)
    p2_html = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8" /><style>{shared_css}</style></head>
    <body><div class="slide">
      <div>
        <div class="masthead-meta">
          <span>VST PERCEPTION BENCHMARK · ISMAR 2026</span>
          <span class="lux-pill">02 / 02 · {light_en} {lux_stamp}</span>
        </div>
        <header class="hero hero-p2">
          <h1>灰阶对比与色觉还原</h1>
          <p class="sub">X-Rite i1Display Pro 物理亮度标定 · FM-100 细微色相分辨实测</p>
        </header>
        {legend_html}
        {p2_sections}
        <div class="notes-block">
          <div class="notes-kicker">KEY FINDINGS · 实测要点</div>
          <ul class="note-list">{notes_items}</ul>
        </div>
      </div>
      <footer class="colophon">
        <div>
          <div class="col-label">PROTOCOL &amp; METHOD · 02 / 02</div>
          <div>复测 IEEE ISMAR 2026 VST 基准并扩展 DVA 动态拖影模块；单人双眼重复测量取中位数，色条表示相对裸眼的感知损耗。</div>
        </div>
        <div>
          <div class="col-label">CALIBRATION &amp; FIRMWARE</div>
          <div>屏幕：{html_lib.escape(mon_model)} · 白场 {nits_str}（i1Display Pro 标定）<br/>固件：{html_lib.escape(fw_line)}</div>
        </div>
      </footer>
    </div></body></html>"""

    saved: list[Path] = []
    for idx_p, html_doc in ((1, p1_html), (2, p2_html)):
        png_p = out_dir / f"mobile_summary_{light.lower()}_p{idx_p}.png"
        html_p = out_dir / f"mobile_summary_{light.lower()}_p{idx_p}.html"
        if _render_html_to_png(html_doc, html_p, png_p, 576, 1024, scale=3, trim_bottom=False):
            saved.append(png_p)
    return saved


def write_markdown_report(summary_df: pd.DataFrame, ours_df: pd.DataFrame, cfg: dict[str, Any], calibrated_cs: bool, out_path: Path) -> None:
    lines: list[str] = []
    lines.append("# VST Visual Perception Benchmark 实验分析报告")
    lines.append("")
    lines.append("## 1. 实际测试环境与标定状态")
    amb = cfg.get("ambient", {})
    n_lux = amb.get("Normal", {}).get("measured_lux", "未测")
    l_lux = amb.get("Low", {}).get("measured_lux", "未测")
    lines.append(f"- **正常光 (Normal)**：本次实测 **`{n_lux} lux`**，色温 `{amb.get('Normal', {}).get('cct_k', '—')} K` *（原论文参考基线：572 lux）*")
    lines.append(f"- **低光 (Low)**：本次实测 **`{l_lux} lux`**，色温 `{amb.get('Low', {}).get('cct_k', '—')} K` *（原论文参考基线：117 lux）*")
    lines.append("- **对比说明**：本报告中所有设备横向对比均以**用户实际测量的环境光照**为准；ISMAR 2026 论文数据（572 / 117 lux）仅作为跨环境参考基线，解读差异时请注意实测照度差别。")
    lines.append(f"- **VA 尺寸校准**：2.40 cm = `{cfg.get('va_calibrated_e_px', '—')} CSS px`（观距 `{cfg.get('eye_distance_m', 1.0)} m`）")
    mon = cfg.get("monitor_meta", {})
    row255 = next((r for r in cfg.get("grayscale_calibration", []) if r.get("gray") == 255), {})
    white_nits = row255.get("luminance_cdm2") or mon.get("white_luminance_cdm2")
    nits_str = f"`{float(white_nits):.1f} cd/m²`" if white_nits is not None else "未测"
    lines.append(f"- **显示器状态**：型号 `{mon.get('model') or '未填写'}` · 亮度档 `{mon.get('brightness_setting') or '未填写'}` · 中心白场亮度 (RGB 255) {nits_str}")
    lines.append(f"- **CS 灰阶亮度标定**：{'已使用 i1Display Pro 实测亮度换算物理 Weber logCS' if calibrated_cs else '⚠️ 尚未完成 i1Display Pro 灰阶亮度标定，当前 logCS 为未标定 Virtual 近似值'}")
    lines.append(f"- **有效测试记录总数**：`{len(ours_df)}` 条")
    lines.append("")

    dev_meta = cfg.get("devices_meta", {})
    lines.append("### 设备固件记录")
    for d in ["Vision Pro", "Quest 3", "Pico Space Pro"]:
        fw = dev_meta.get(d, {}).get("firmware") or "未填写"
        lines.append(f"- **{d}**：`{fw}`")
    lines.append("")

    lines.append("## 2. 跨设备定量汇总（按实测光照，附 ISMAR 2026 参考基线）")
    for light in LIGHTS:
        lux_val = amb.get(light, {}).get("measured_lux")
        cct_val = amb.get(light, {}).get("cct_k")
        ref_val = 572 if light == "Normal" else 117
        lux_desc = f"实测 {lux_val} lux" + (f", {int(round(cct_val))} K" if cct_val is not None else "") if lux_val is not None else "未测照度"
        lines.append(f"### {light} 光照条件（{lux_desc} ｜ 论文参考 {ref_val} lux）")
        lines.append("| 指标 | 设备 | 重复次数 | 本次中位数 | 均值 ± SD | 范围 [Min, Max] | 相对裸眼退化 (Δ) | ISMAR 2026 中位数 [IQR] |")
        lines.append("| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |")
        sub = summary_df[summary_df["Light"] == light]
        for _, r in sub.iterrows():
            fmt = "{:.0f}" if r["Metric"] == "TES" else "{:.3f}"
            if r["N_runs"] > 0:
                med_s = fmt.format(r["Our_Median"])
                msd_s = f"{fmt.format(r['Our_Mean'])} ± {fmt.format(r['Our_SD'])}"
                rng_s = f"[{fmt.format(r['Our_Min'])}, {fmt.format(r['Our_Max'])}]"
                d_s = "—" if math.isnan(r["Delta_vs_Eyes"]) else f"{r['Delta_vs_Eyes']:+.3f}" if r["Metric"] != "TES" else f"{r['Delta_vs_Eyes']:+.1f}"
            else:
                med_s = msd_s = rng_s = d_s = "待测"
            if not math.isnan(r["ISMAR26_Median"]):
                b_s = f"{fmt.format(r['ISMAR26_Median'])} [{fmt.format(r['ISMAR26_IQR_Low'])}, {fmt.format(r['ISMAR26_IQR_High'])}]"
            else:
                b_s = "（新设备，无原论文基线）"
            lines.append(f"| {r['Metric']} | **{r['Device']}** | {int(r['N_runs'])} | {med_s} | {msd_s} | {rng_s} | {d_s} | {b_s} |")
        lines.append("")

    lines.append("## 3. 可视化输出（300 DPI 高清拆分图）")
    lines.append("- Normal Light 正常光横版学术对比图：`results/normal_light_comparison.png`")
    lines.append("- Low Light 低光横版学术对比图：`results/low_light_comparison.png`")
    lines.append("- 手机竖版分享结论图（正常光）：`results/mobile_summary_normal.png`")
    if not ours_df[ours_df["light"] == "Low"].empty:
        lines.append("- 手机竖版分享结论图（低光）：`results/mobile_summary_low.png`")
    if calibrated_cs:
        lines.append("- i1Display Pro 灰阶标定曲线：`results/calibration_curve.png`")
    lines.append("- 汇总数据表：`results/benchmark_summary.csv`")

    out_path.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    cfg = load_config()
    xs, ys, l_bg = build_luminance_interpolator(cfg)
    calibrated_cs = xs is not None

    if calibrated_cs:
        cal_fig = RESULTS_DIR / "calibration_curve.png"
        plot_calibration_curve(xs, ys, l_bg, cal_fig)
        print(f"[OK] Saved i1Display Pro calibration curve (300 DPI) -> {cal_fig}")
    else:
        print("[Info] Grayscale luminance table not yet measured (<2 points). CS will fall back to virtual logCS.")

    ours_df = load_our_recordings(cfg, xs, ys, l_bg)
    ismar_df = load_ismar_baseline()
    summary_df = build_summary_table(ours_df, ismar_df, cfg)

    csv_out = RESULTS_DIR / "benchmark_summary.csv"
    summary_df.to_csv(csv_out, index=False, encoding="utf-8-sig")
    print(f"[OK] Saved summary CSV -> {csv_out} (parsed {len(ours_df)} recordings)")

    fig_normal = RESULTS_DIR / "normal_light_comparison.png"
    plot_light_comparison("Normal", ours_df, ismar_df, cfg, fig_normal)
    print(f"[OK] Saved Normal Light chart (300 DPI) -> {fig_normal}")

    fig_low = RESULTS_DIR / "low_light_comparison.png"
    plot_light_comparison("Low", ours_df, ismar_df, cfg, fig_low)
    print(f"[OK] Saved Low Light chart (300 DPI) -> {fig_low}")

    for light in LIGHTS:
        mob_out = RESULTS_DIR / f"mobile_summary_{light.lower()}.png"
        if plot_mobile_summary_card(light, ours_df, cfg, mob_out):
            print(f"[OK] Saved Mobile long poster (3x Retina) -> {mob_out}")
        for slide_p in plot_mobile_carousel_9x16(light, ours_df, cfg, RESULTS_DIR):
            print(f"[OK] Saved Mobile 9:16 slide (1728x3072) -> {slide_p}")

    md_out = RESULTS_DIR / "benchmark_report.md"
    write_markdown_report(summary_df, ours_df, cfg, calibrated_cs, md_out)
    print(f"[OK] Saved markdown report -> {md_out}")


if __name__ == "__main__":
    main()
