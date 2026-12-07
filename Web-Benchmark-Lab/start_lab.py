#!/usr/bin/env python3
"""
VST Visual Perception Benchmark Lab — Local Server & i1Display Pro Bridge
1:1 faithful local web replica of the IEEE ISMAR 2026 VST Visual Perception Benchmark,
tailored for single-user cross-device benchmarking (eyes / Vision Pro / Quest 3 / Pico Space Pro)
with direct ArgyllCMS `spotread` integration for X-Rite i1Display Pro.
"""

from __future__ import annotations

import csv
import ctypes
import ctypes.wintypes as wt
import datetime
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import webbrowser
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

try:
    import winreg
except ImportError:
    winreg = None

LAB_DIR = Path(__file__).resolve().parent
WEB_DIR = LAB_DIR / "web"
RECORDINGS_DIR = LAB_DIR / "recordings"
RESULTS_DIR = LAB_DIR / "results"
CONFIG_PATH = LAB_DIR / "calibration.json"
UPSTREAM_REPO = LAB_DIR.parent if (LAB_DIR.parent / "Dataset").is_dir() else (LAB_DIR.parent / "VST-Visual-Perception-Benchmark")
UPSTREAM_COLORS = UPSTREAM_REPO / "Assets" / "StreamingAssets" / "colors.json"
LOCAL_COLORS = WEB_DIR / "colors.json"

DEFAULT_PORT = 8765
DEVICES = ["eyes", "Vision Pro", "Quest 3", "Pico Space Pro"]
LIGHT_LEVELS = ["Normal", "Low"]

# 16 grayscale patches dense near white (low Weber contrast region) for accurate Pelli-Robson calibration
DEFAULT_GRAY_LEVELS = [255, 254, 253, 252, 250, 248, 245, 240, 230, 220, 200, 170, 128, 64, 32, 0]

SPOTREAD_LOCK = threading.Lock()


def discover_spotread() -> str:
    """Locate ArgyllCMS spotread.exe automatically on Windows / PATH."""
    env_override = os.environ.get("SPOTREAD_PATH", "").strip()
    if env_override and Path(env_override).is_file():
        return env_override

    candidates: list[Path] = []
    which_sr = shutil.which("spotread")
    if which_sr:
        candidates.append(Path(which_sr))

    # Common ArgyllCMS installation paths (Windows)
    for root in (Path("C:/"), Path(r"C:\Program Files"), Path(r"C:\Program Files (x86)")):
        if root.is_dir():
            for p in sorted(root.glob("Argyll*/bin/spotread.exe"), reverse=True):
                candidates.append(p)

    appdata = os.environ.get("APPDATA", "")
    if appdata:
        dc_ini = Path(appdata) / "DisplayCAL" / "DisplayCAL.ini"
        if dc_ini.is_file():
            try:
                for line in dc_ini.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if line.strip().startswith("argyll.dir"):
                        _, val = line.split("=", 1)
                        candidates.append(Path(val.strip()) / "spotread.exe")
            except OSError:
                pass
        dc_dl = Path(appdata) / "DisplayCAL" / "dl"
        if dc_dl.is_dir():
            for p in sorted(dc_dl.glob("Argyll*/bin/spotread.exe"), reverse=True):
                candidates.append(p)

    for c in candidates:
        if c.is_file():
            return str(c)
    return ""


def default_config() -> dict[str, Any]:
    return {
        "participant_id": "1",
        "eye_distance_m": 1.0,
        "va_calibrated_e_height_cm": 2.4,
        "va_calibrated_e_px": 91.0,  # User calibrates with ruler to exact 2.40 cm
        "cs_letter_height_cm": 4.9,  # Standard Pelli-Robson (~2.8 deg at 1m)
        "spotread_path": discover_spotread(),
        "display_mode_flag": "l",  # Argyll -y l (LCD)
        "default_cs_curve": "srgb",  # Fallback EOTF when <2 grayscale meter points exist
        "custom_devices": [],
        "hidden_devices": [],
        "ambient": {
            "Normal": {"target_lux": 572.0, "measured_lux": None, "cct_k": None, "timestamp": None},
            "Low": {"target_lux": 117.0, "measured_lux": None, "cct_k": None, "timestamp": None},
        },
        "devices_meta": {
            "eyes": {"notes": "Naked eyes (BCVA)"},
            "Vision Pro": {"firmware": "", "notes": ""},
            "Quest 3": {"firmware": "", "notes": ""},
            "Pico Space Pro": {"firmware": "", "notes": ""},
        },
        "monitor_meta": {
            "model": "",
            "icc_profile": "",
            "brightness_setting": "100%",
            "white_luminance_cdm2": None,
        },
        "grayscale_calibration": [
            {"gray": g, "virtual_contrast": round(1.0 - g / 255.0, 6), "luminance_cdm2": None, "cct_k": None}
            for g in DEFAULT_GRAY_LEVELS
        ],
    }


def load_config() -> dict[str, Any]:
    if CONFIG_PATH.is_file():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            base = default_config()
            # Shallow-merge missing top-level keys
            for k, v in base.items():
                if k not in data:
                    data[k] = v
            if not data.get("spotread_path") or not Path(data["spotread_path"]).is_file():
                found = discover_spotread()
                if found:
                    data["spotread_path"] = found
            return data
        except Exception:
            pass
    cfg = default_config()
    save_config(cfg)
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


def mccamy_cct(x: float, y: float) -> float | None:
    """Compute Correlated Color Temperature (K) from CIE 1931 (x, y) via McCamy's formula."""
    denom = 0.1858 - y
    if abs(denom) < 1e-6:
        return None
    n = (x - 0.3320) / denom
    cct = 449.0 * (n ** 3) + 3525.0 * (n ** 2) + 6823.3 * n + 5520.33
    if 1000.0 <= cct <= 25000.0:
        return round(cct, 1)
    return None


def parse_spotread_output(stdout: str, stderr: str, mode: str = "emissive") -> dict[str, Any]:
    """Parse ArgyllCMS spotread output for XYZ, Yxy, Ambient Lux, and CCT."""
    combined = f"{stdout}\n{stderr}"
    result: dict[str, Any] = {
        "luminance_cdm2": None,
        "lux": None,
        "cct_k": None,
        "xyz": None,
        "yxy": None,
        "raw": combined.strip(),
    }

    m_amb = re.search(r"Ambient\s*=\s*([0-9]+(?:\.[0-9]+)?)\s*Lux", combined, re.IGNORECASE)
    if m_amb:
        result["lux"] = float(m_amb.group(1))

    m_yxy = re.search(
        r"Yxy:\s*([0-9]+(?:\.[0-9]+)?)\s+([0-9]+(?:\.[0-9]+)?)\s+([0-9]+(?:\.[0-9]+)?)",
        combined,
    )
    if m_yxy:
        y_val = float(m_yxy.group(1))
        result["yxy"] = [y_val, float(m_yxy.group(2)), float(m_yxy.group(3))]
        result["luminance_cdm2"] = y_val

    m_xyz = re.search(
        r"XYZ:\s*([0-9]+(?:\.[0-9]+)?)\s+([0-9]+(?:\.[0-9]+)?)\s+([0-9]+(?:\.[0-9]+)?)",
        combined,
    )
    if m_xyz:
        x_v, y_v, z_v = float(m_xyz.group(1)), float(m_xyz.group(2)), float(m_xyz.group(3))
        result["xyz"] = [x_v, y_v, z_v]
        if result["luminance_cdm2"] is None:
            result["luminance_cdm2"] = y_v

    # In Argyll ambient mode (-a), Y in Yxy/XYZ is illuminance in Lux
    if mode == "ambient" and result["lux"] is None and result["luminance_cdm2"] is not None:
        result["lux"] = result["luminance_cdm2"]

    m_cct_direct = re.search(r"\bCCT\s*=\s*([0-9]+(?:\.[0-9]+)?)\s*K", combined, re.IGNORECASE)
    m_cct_closest = re.search(
        r"Closest\s+(?:Daylight|Planckian)\s+temperature\s*=\s*([0-9]+(?:\.[0-9]+)?)\s*K",
        combined,
        re.IGNORECASE,
    )
    if m_cct_direct:
        result["cct_k"] = round(float(m_cct_direct.group(1)), 1)
    elif m_cct_closest:
        result["cct_k"] = round(float(m_cct_closest.group(1)), 1)
    elif result["yxy"] is not None:
        result["cct_k"] = mccamy_cct(result["yxy"][1], result["yxy"][2])

    return result


def run_spotread(mode: str, spotread_path: str, display_flag: str = "l") -> dict[str, Any]:
    """Execute a single-shot spotread measurement with i1Display Pro."""
    if not spotread_path or not Path(spotread_path).is_file():
        return {"ok": False, "error": f"未找到 spotread.exe：{spotread_path or '(空)'}"}

    cmd = [spotread_path]
    if mode == "ambient":
        # Note: in Argyll V3.3.0 ambient mode, Lux & CCT are shown by default; -T would suppress them!
        cmd.extend(["-a", "-x", "-O"])
    elif mode == "emissive":
        cmd.extend(["-e", "-x", "-T", "-O"])
        if display_flag in ("l", "c"):
            cmd.extend(["-y", display_flag])
    else:
        return {"ok": False, "error": f"不支持的测量模式：{mode}"}

    with SPOTREAD_LOCK:
        try:
            proc = subprocess.run(
                cmd,
                input="\n",
                text=True,
                capture_output=True,
                timeout=25,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "error": "spotread 读数超时（25秒）。请检查 i1Display Pro 是否已插入 USB、或是否被 DisplayCAL 占用。",
            }
        except Exception as exc:
            return {"ok": False, "error": f"启动 spotread 失败：{exc}"}

    parsed = parse_spotread_output(proc.stdout, proc.stderr, mode=mode)
    raw_lower = parsed["raw"].lower()

    if mode == "ambient" and parsed["lux"] is None:
        hint = "未能解析环境照度 (Lux)。"
        if "diffuser" in raw_lower:
            hint += " 请确认已将 i1Display Pro 的白色柔光扩散罩扣在镜头上！"
        elif "no instrument" in raw_lower or "failed to open" in raw_lower or "comms failed" in raw_lower:
            hint += " 未检测到校色仪，请确认 USB 连接正常且关闭了 DisplayCAL / X-Rite 后台软件。"
        return {"ok": False, "error": hint, "raw": parsed["raw"], "returncode": proc.returncode}

    if mode == "emissive" and parsed["luminance_cdm2"] is None:
        hint = "未能解析屏幕亮度 (cd/m²)。"
        if "diffuser" in raw_lower:
            hint += " 请确认已将柔光扩散罩拨开，使镜头紧贴显示器屏幕！"
        elif "no instrument" in raw_lower or "failed" in raw_lower:
            hint += " 未检测到校色仪，请确认 USB 连接正常且关闭了 DisplayCAL / X-Rite 后台软件。"
        return {"ok": False, "error": hint, "raw": parsed["raw"], "returncode": proc.returncode}

    return {"ok": True, "mode": mode, **parsed}


def eval_default_eotf(u: float, preset: str = "srgb") -> float:
    x = max(0.0, min(1.0, float(u)))
    if preset == "gamma22":
        return 0.001 + 0.999 * (x ** 2.2)
    if preset == "gamma24":
        return x ** 2.4
    # IEC 61966-2-1 standard sRGB EOTF
    return (x / 12.92) if x <= 0.04045 else (((x + 0.055) / 1.055) ** 2.4)


def compute_weber_from_calibration(virtual_contrast: float, cfg: dict[str, Any]) -> tuple[float | None, float | None]:
    """
    Map virtual_contrast (0..1) -> physical Weber contrast and logCS using
    the measured i1Display Pro luminance table, or falling back to standard sRGB EOTF
    when fewer than 2 measured grayscale points exist.
    """
    rows = cfg.get("grayscale_calibration", [])
    pts = [
        (float(r["virtual_contrast"]), float(r["luminance_cdm2"]))
        for r in rows
        if r.get("luminance_cdm2") is not None
    ]
    vc = max(0.0, min(1.0, float(virtual_contrast)))
    if len(pts) < 2:
        preset = str(cfg.get("default_cs_curve") or "srgb")
        rel_bg = eval_default_eotf(1.0, preset)
        rel_target = eval_default_eotf(1.0 - vc, preset)
        weber = max(0.0, (rel_bg - rel_target) / rel_bg)
        if weber <= 1e-9:
            return 0.0, None
        return weber, math.log10(1.0 / weber)

    # Sort ascending by virtual_contrast (0 = white, 1 = black)
    pts.sort(key=lambda x: x[0])
    # Deduplicate same x
    dedup: list[tuple[float, float]] = []
    for x, y in pts:
        if not dedup or abs(x - dedup[-1][0]) > 1e-9:
            dedup.append((x, y))
    if len(dedup) < 2:
        return None, None

    xs = [p[0] for p in dedup]
    ys = [p[1] for p in dedup]

    # Background luminance is at virtual_contrast == 0 (gray 255)
    l_bg = ys[0]
    if l_bg <= 0:
        return None, None

    vc = max(0.0, min(1.0, float(virtual_contrast)))
    # Piecewise linear interpolation in luminance space (strictly monotone & robust on noisy low-L readings)
    if vc <= xs[0]:
        l_target = ys[0]
    elif vc >= xs[-1]:
        l_target = ys[-1]
    else:
        l_target = ys[-1]
        for i in range(len(xs) - 1):
            if xs[i] <= vc <= xs[i + 1]:
                t = (vc - xs[i]) / (xs[i + 1] - xs[i])
                l_target = ys[i] + t * (ys[i + 1] - ys[i])
                break

    weber = max(0.0, (l_bg - l_target) / l_bg)
    if weber <= 1e-9:
        return 0.0, None
    log_cs = math.log10(1.0 / weber)
    return weber, log_cs


def safe_filename_part(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_\-\u4e00-\u9fff]+", "_", s.strip())


def timestamp_24h() -> str:
    return datetime.datetime.now().strftime("%Y_%m_%d_%H_%M_%S_%f")


def save_recording(payload: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    """Save VA / CS / CV test trial logs as ISMAR-compatible CSV in recordings/."""
    RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)

    test_type = payload.get("test_type")
    participant_id = str(payload.get("participant_id") or cfg.get("participant_id", "1"))
    device = str(payload.get("device") or "eyes")
    light = str(payload.get("light") or "Normal")
    trial_cond = f"Both_{light}"
    ts = timestamp_24h()

    dev_safe = safe_filename_part(device)
    light_safe = safe_filename_part(light)
    amb_info = cfg.get("ambient", {}).get(light, {})
    amb_lux = "" if amb_info.get("measured_lux") is None else f"{float(amb_info['measured_lux']):.1f}"
    amb_cct = "" if amb_info.get("cct_k") is None else f"{float(amb_info['cct_k']):.1f}"

    if test_type == "VA":
        fname = f"VA_ID_{participant_id}_Device_{dev_safe}_Light_{light_safe}_Trail_Both_{ts}.csv"
        fpath = RECORDINGS_DIR / fname
        trials = payload.get("trials", [])
        header = [
            "Timestamp", "ID", "Device", "Light", "Ambient_Lux", "Ambient_CCT", "trail", "time interval",
            "scale", "currentMinScale", "currentMaxScale", "Width", "Height",
            "Correct Button", "Pressed Button", "Is Correct", "VA", "logMAR",
        ]
        with fpath.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(header)
            for row in trials:
                writer.writerow([
                    row.get("timestamp", ts),
                    participant_id,
                    device,
                    light,
                    amb_lux,
                    amb_cct,
                    "Both",
                    f"{float(row.get('interval', 0)):.4f}",
                    f"{float(row.get('scale', 0)):.6f}",
                    f"{float(row.get('minScale', 0)):.6f}",
                    f"{float(row.get('maxScale', 0)):.6f}",
                    f"{float(row.get('widthPx', 0)):.2f}",
                    f"{float(row.get('heightPx', 0)):.2f}",
                    row.get("correctButton", ""),
                    row.get("pressedButton", ""),
                    bool(row.get("isCorrect", False)),
                    f"{float(row.get('va', 0)):.6f}",
                    f"{float(row.get('logMAR', 0)):.6f}",
                ])
        final_va = float(payload.get("final_va", 0))
        final_logmar = float(payload.get("final_logmar", 0))
        return {
            "ok": True,
            "filename": fname,
            "path": str(fpath),
            "summary": {"va": final_va, "logMAR": final_logmar},
        }

    elif test_type == "CS":
        fname = f"VCS_ID_{participant_id}_Device_{dev_safe}_Light_{light_safe}_Trail_Both_{ts}.csv"
        fpath = RECORDINGS_DIR / fname
        trials = payload.get("trials", [])
        header = [
            "Timestamp", "ID", "Device", "Light", "Ambient_Lux", "Ambient_CCT", "trail", "time interval",
            "Virtual contrast", "currentMinContrast", "currentMaxContrast",
            "Correct letter", "Pressed letter", "Is Correct",
            "Virtual contrast sensitivity", "Weber contrast", "logCS",
        ]
        with fpath.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(header)
            for row in trials:
                vc = float(row.get("virtualContrast", 1.0))
                vcs = (1.0 / vc) if vc > 1e-9 else 0.0
                weber, log_cs = compute_weber_from_calibration(vc, cfg)
                writer.writerow([
                    row.get("timestamp", ts),
                    participant_id,
                    device,
                    light,
                    amb_lux,
                    amb_cct,
                    "Both",
                    f"{float(row.get('interval', 0)):.4f}",
                    f"{vc:.6f}",
                    f"{float(row.get('minContrast', 0)):.6f}",
                    f"{float(row.get('maxContrast', 1)):.6f}",
                    row.get("correctLetters", ""),
                    row.get("pressedLetters", ""),
                    bool(row.get("isCorrect", False)),
                    f"{vcs:.6f}",
                    "" if weber is None else f"{weber:.6f}",
                    "" if log_cs is None else f"{log_cs:.6f}",
                ])
        final_vc = float(payload.get("final_virtual_contrast", 1.0))
        floored = bool(payload.get("floored", False))
        weber, log_cs = (1.0, 0.0) if floored else compute_weber_from_calibration(final_vc, cfg)
        return {
            "ok": True,
            "filename": fname,
            "path": str(fpath),
            "summary": {
                "virtual_contrast": final_vc,
                "weber_contrast": weber,
                "logCS": log_cs,
                "floored": floored,
            },
        }

    elif test_type == "CV":
        fname = f"VC_ID_{participant_id}_Device_{dev_safe}_Light_{light_safe}_Trail_Both_{ts}.csv"
        fpath = RECORDINGS_DIR / fname
        rows_arr = payload.get("rows", [[], [], [], []])
        row_errors = payload.get("row_errors", [0, 0, 0, 0])
        tes = int(payload.get("errorScore", 0))
        test_time = float(payload.get("test_time", 0.0))
        header = [
            "id", "currentDevice", "Light", "Ambient_Lux", "Ambient_CCT", "currentTrail",
            "row1", "row2", "row3", "row4",
            "errorScore", "row1_err", "row2_err", "row3_err", "row4_err", "test_time",
        ]
        with fpath.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(header)
            writer.writerow([
                participant_id,
                device,
                light,
                amb_lux,
                amb_cct,
                "Both",
                ";".join(str(x) for x in rows_arr[0]),
                ";".join(str(x) for x in rows_arr[1]),
                ";".join(str(x) for x in rows_arr[2]),
                ";".join(str(x) for x in rows_arr[3]),
                tes,
                row_errors[0],
                row_errors[1],
                row_errors[2],
                row_errors[3],
                f"{test_time:.3f}",
            ])
        return {
            "ok": True,
            "filename": fname,
            "path": str(fpath),
            "summary": {"errorScore": tes, "row_errors": row_errors, "test_time": test_time},
        }

    elif test_type == "DVA":
        speed_deg_s = float(payload.get("speed_deg_s", 15.0))
        spd_safe = safe_filename_part(f"{speed_deg_s:g}dps")
        fname = f"DVA_ID_{participant_id}_Device_{dev_safe}_Light_{light_safe}_Speed_{spd_safe}_Trail_Both_{ts}.csv"
        fpath = RECORDINGS_DIR / fname
        trials = payload.get("trials", [])
        header = [
            "Timestamp", "ID", "Device", "Light", "Ambient_Lux", "Ambient_CCT",
            "Speed_deg_s", "trail", "time interval",
            "scale", "currentMinScale", "currentMaxScale", "Width", "Height",
            "Correct Button", "Pressed Button", "Is Correct", "VA", "logMAR",
        ]
        with fpath.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(header)
            for row in trials:
                writer.writerow([
                    row.get("timestamp", ts),
                    participant_id,
                    device,
                    light,
                    amb_lux,
                    amb_cct,
                    f"{speed_deg_s:.2f}",
                    "Both",
                    f"{float(row.get('interval', 0)):.4f}",
                    f"{float(row.get('scale', 0)):.6f}",
                    f"{float(row.get('minScale', 0)):.6f}",
                    f"{float(row.get('maxScale', 0)):.6f}",
                    f"{float(row.get('widthPx', 0)):.2f}",
                    f"{float(row.get('heightPx', 0)):.2f}",
                    row.get("correctButton", ""),
                    row.get("pressedButton", ""),
                    bool(row.get("isCorrect", False)),
                    f"{float(row.get('va', 0)):.6f}",
                    f"{float(row.get('logMAR', 0)):.6f}",
                ])
        final_va = float(payload.get("final_va", 0))
        final_logmar = float(payload.get("final_logmar", 0))
        return {
            "ok": True,
            "filename": fname,
            "path": str(fpath),
            "summary": {"va": final_va, "logMAR": final_logmar, "speed_deg_s": speed_deg_s},
        }

    return {"ok": False, "error": f"Unknown test_type: {test_type}"}


def scan_recordings(cfg: dict[str, Any]) -> dict[str, Any]:
    """Scan recordings/ and return progress matrix + recent run summaries."""
    RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
    customs = [str(d).strip() for d in (cfg.get("custom_devices") or []) if str(d).strip()]
    hidden = {str(d).strip() for d in (cfg.get("hidden_devices") or []) if str(d).strip()}
    hidden.discard("eyes")
    all_devices = [d for d in DEVICES if d not in hidden]
    for d in customs:
        if d not in all_devices:
            all_devices.append(d)
    if not all_devices:
        all_devices = ["eyes"]
    counts: dict[str, dict[str, dict[str, list[dict[str, Any]]]]] = {
        light: {dev: {"VA": [], "DVA": [], "CS": [], "CV": []} for dev in all_devices}
        for light in LIGHT_LEVELS
    }
    recent: list[dict[str, Any]] = []

    for fpath in sorted(RECORDINGS_DIR.glob("*.csv"), key=lambda p: p.stat().st_mtime, reverse=True):
        name = fpath.name
        try:
            with fpath.open("r", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            if not rows:
                continue
            last = rows[-1]
            if name.startswith("VA_"):
                ttype = "VA"
                dev = last.get("Device", "")
                light = last.get("Light", "Normal")
                metric = float(last.get("logMAR", "nan"))
                metric_str = f"logMAR {metric:.3f}"
            elif name.startswith("DVA_"):
                ttype = "DVA"
                dev = last.get("Device", "")
                light = last.get("Light", "Normal")
                metric = float(last.get("logMAR", "nan"))
                spd = last.get("Speed_deg_s", "")
                spd_tag = f" @{spd}°/s" if spd else ""
                metric_str = f"DVA {metric:.3f}{spd_tag}"
            elif name.startswith("VCS_"):
                ttype = "CS"
                dev = last.get("Device", "")
                light = last.get("Light", "Normal")
                vc = float(last.get("Virtual contrast", "1"))
                _, log_cs = compute_weber_from_calibration(vc, cfg)
                if log_cs is not None:
                    metric = log_cs
                    metric_str = f"logCS {log_cs:.3f}"
                else:
                    metric = math.log10(1.0 / vc) if vc > 1e-9 else 0.0
                    metric_str = f"virt logCS {metric:.3f} (未标定)"
            elif name.startswith("VC_"):
                ttype = "CV"
                dev = last.get("currentDevice", "")
                light = last.get("Light", "Normal")
                metric = float(last.get("errorScore", "0"))
                metric_str = f"TES {int(metric)}"
            else:
                continue

            entry = {
                "file": name,
                "type": ttype,
                "device": dev,
                "light": light,
                "value": metric,
                "label": metric_str,
                "mtime": datetime.datetime.fromtimestamp(fpath.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            }
            recent.append(entry)
            if light in counts and dev:
                if dev not in counts[light]:
                    counts[light][dev] = {"VA": [], "DVA": [], "CS": [], "CV": []}
                counts[light][dev][ttype].append(entry)
        except Exception:
            continue

    return {"counts": counts, "recent": recent[:30], "total_files": len(recent)}


def parse_edid_bytes(raw: bytes) -> dict[str, Any]:
    """Parse 128-byte EDID block for monitor name (0xFC), serial (0xFF), native res, and exact physical size (mm)."""
    info: dict[str, Any] = {
        "name": "",
        "serial": "",
        "width_cm": None,
        "height_cm": None,
        "width_mm": None,
        "height_mm": None,
        "native_w": None,
        "native_h": None,
        "diag_in": None,
    }
    if len(raw) < 128 or raw[:8] != b"\x00\xff\xff\xff\xff\xff\xff\x00":
        return info
    if raw[21] and raw[22]:
        info["width_cm"] = int(raw[21])
        info["height_cm"] = int(raw[22])
    # First Detailed Timing Descriptor (bytes 54..71) holds native active pixels & exact mm size
    dtd = raw[54:72]
    if dtd[0] != 0 or dtd[1] != 0:
        h_active = dtd[2] | ((dtd[4] & 0xF0) << 4)
        v_active = dtd[5] | ((dtd[7] & 0xF0) << 4)
        h_mm = dtd[12] | ((dtd[14] & 0xF0) << 4)
        v_mm = dtd[13] | ((dtd[14] & 0x0F) << 8)
        if h_active >= 640 and v_active >= 480:
            info["native_w"] = int(h_active)
            info["native_h"] = int(v_active)
        if h_mm >= 100 and v_mm >= 80:
            info["width_mm"] = int(h_mm)
            info["height_mm"] = int(v_mm)
    if info["width_mm"] is None and info["width_cm"]:
        info["width_mm"] = info["width_cm"] * 10
        info["height_mm"] = info["height_cm"] * 10
    if info["width_mm"] and info["height_mm"]:
        info["diag_in"] = round(math.hypot(info["width_mm"], info["height_mm"]) / 25.4, 1)
    for off in (54, 72, 90, 108):
        blk = raw[off : off + 18]
        if blk[:3] == b"\x00\x00\x00":
            tag = blk[3]
            txt = blk[5:18].decode("ascii", errors="ignore").replace("\x00", "").strip()
            if tag == 0xFC and txt:
                info["name"] = txt
            elif tag == 0xFF and txt:
                info["serial"] = txt
    return info


def get_windows_displays() -> list[dict[str, Any]]:
    """Enumerate active Windows monitors with logical bounds + EDID hardware info."""
    if os.name != "nt" or winreg is None:
        return []
    user32 = ctypes.windll.user32

    class RECT(ctypes.Structure):
        _fields_ = [("left", wt.LONG), ("top", wt.LONG), ("right", wt.LONG), ("bottom", wt.LONG)]

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD),
            ("rcMonitor", RECT),
            ("rcWork", RECT),
            ("dwFlags", wt.DWORD),
            ("szDevice", wt.WCHAR * 32),
        ]

    class DISPLAY_DEVICEW(ctypes.Structure):
        _fields_ = [
            ("cb", wt.DWORD),
            ("DeviceName", wt.WCHAR * 32),
            ("DeviceString", wt.WCHAR * 128),
            ("StateFlags", wt.DWORD),
            ("DeviceID", wt.WCHAR * 128),
            ("DeviceKey", wt.WCHAR * 128),
        ]

    monitors: list[dict[str, Any]] = []

    def cb(h_mon, hdc, lprc, lparam):
        mi = MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
        user32.GetMonitorInfoW(h_mon, ctypes.byref(mi))
        dd = DISPLAY_DEVICEW()
        dd.cb = ctypes.sizeof(DISPLAY_DEVICEW)
        user32.EnumDisplayDevicesW(mi.szDevice, 0, ctypes.byref(dd), 1)
        parts = dd.DeviceID.replace("\\\\?\\", "").split("#")
        hwid = parts[1] if len(parts) > 2 else ""
        inst = parts[2] if len(parts) > 2 else ""
        edid = {
            "name": "", "serial": "", "width_cm": None, "height_cm": None,
            "width_mm": None, "height_mm": None, "native_w": None, "native_h": None, "diag_in": None,
        }
        if hwid and inst:
            try:
                key_path = rf"SYSTEM\CurrentControlSet\Enum\DISPLAY\{hwid}\{inst}\Device Parameters"
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as k:
                    raw, _ = winreg.QueryValueEx(k, "EDID")
                    edid = parse_edid_bytes(raw)
            except OSError:
                pass
        name = edid["name"] or hwid or dd.DeviceString
        label = f"{name} ({hwid})" if (hwid and hwid.upper() not in name.upper()) else name
        monitors.append({
            "gdi": mi.szDevice,
            "primary": bool(mi.dwFlags & 1),
            "bounds": [mi.rcMonitor.left, mi.rcMonitor.top, mi.rcMonitor.right, mi.rcMonitor.bottom],
            "hwid": hwid,
            "name": name,
            "label": label,
            "serial": edid["serial"],
            "width_cm": edid["width_cm"],
            "height_cm": edid["height_cm"],
            "width_mm": edid["width_mm"],
            "height_mm": edid["height_mm"],
            "native_w": edid["native_w"],
            "native_h": edid["native_h"],
            "diag_in": edid["diag_in"],
        })
        return 1

    proc_type = ctypes.WINFUNCTYPE(wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.POINTER(RECT), wt.LPARAM)
    user32.EnumDisplayMonitors(0, 0, proc_type(cb), 0)
    return monitors


def match_display_for_point(displays: list[dict[str, Any]], cx: float | None, cy: float | None) -> dict[str, Any] | None:
    if not displays:
        return None
    if cx is not None and cy is not None:
        for d in displays:
            l, t, r, b = d["bounds"]
            if l <= cx < r and t <= cy < b:
                return d
    # Fallback to primary display
    for d in displays:
        if d.get("primary"):
            return d
    return displays[0]


def delete_recording(filename: str) -> dict[str, Any]:
    """Delete a single CSV recording by basename (safe path check)."""
    if "/" in filename or "\\" in filename or ".." in filename or not filename.endswith(".csv"):
        return {"ok": False, "error": "非法文件名"}
    target = RECORDINGS_DIR / filename
    if not target.is_file():
        return {"ok": False, "error": "文件不存在"}
    target.unlink()
    return {"ok": True, "deleted": filename}


class LabHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEB_DIR), **kwargs)

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        super().end_headers()

    def log_message(self, format: str, *args) -> None:
        # Keep console output concise
        if args and str(args[0]).startswith(("POST /api", "DELETE /api")):
            sys.stdout.write(f"[VST-Lab] {self.address_string()} - {format % args}\n")

    def _send_json(self, data: dict[str, Any], status: int = HTTPStatus.OK) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/config":
            cfg = load_config()
            self._send_json({"ok": True, "config": cfg})
            return
        if path == "/api/colors":
            src = UPSTREAM_COLORS if UPSTREAM_COLORS.is_file() else LOCAL_COLORS
            if src.is_file():
                data = json.loads(src.read_text(encoding="utf-8"))
                self._send_json({"ok": True, "colors": data})
            else:
                self._send_json({"ok": False, "error": "colors.json not found"}, HTTPStatus.NOT_FOUND)
            return
        if path == "/api/meter/status":
            cfg = load_config()
            sr = cfg.get("spotread_path") or discover_spotread()
            self._send_json({
                "ok": True,
                "available": bool(sr and Path(sr).is_file()),
                "spotread_path": sr,
            })
            return
        if path == "/api/displays":
            qs = parse_qs(urlparse(self.path).query)
            try:
                cx = float(qs["cx"][0]) if "cx" in qs else None
                cy = float(qs["cy"][0]) if "cy" in qs else None
            except (ValueError, IndexError):
                cx, cy = None, None
            displays = get_windows_displays()
            current = match_display_for_point(displays, cx, cy)
            self._send_json({"ok": True, "displays": displays, "current": current})
            return
        if path == "/api/recordings/summary":
            cfg = load_config()
            self._send_json({"ok": True, **scan_recordings(cfg)})
            return
        super().do_GET()

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        try:
            body = self._read_json_body()
        except Exception as exc:
            self._send_json({"ok": False, "error": f"Invalid JSON: {exc}"}, HTTPStatus.BAD_REQUEST)
            return

        if path == "/api/config":
            cfg = load_config()
            cfg.update(body)
            save_config(cfg)
            self._send_json({"ok": True, "config": cfg})
            return

        if path == "/api/meter/read":
            cfg = load_config()
            mode = body.get("mode", "emissive")
            sr_path = body.get("spotread_path") or cfg.get("spotread_path") or discover_spotread()
            disp_flag = body.get("display_mode_flag") or cfg.get("display_mode_flag", "l")
            res = run_spotread(mode, sr_path, disp_flag)
            self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
            return

        if path == "/api/recordings/save":
            cfg = load_config()
            res = save_recording(body, cfg)
            self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
            return

        if path == "/api/recordings/delete":
            res = delete_recording(str(body.get("filename", "")))
            self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
            return

        if path == "/api/analyze":
            analyze_script = LAB_DIR / "analyze.py"
            if not analyze_script.is_file():
                self._send_json({"ok": False, "error": "analyze.py 不存在"}, HTTPStatus.NOT_FOUND)
                return
            try:
                proc = subprocess.run(
                    [sys.executable, str(analyze_script)],
                    cwd=str(LAB_DIR),
                    text=True,
                    capture_output=True,
                    timeout=60,
                )
                self._send_json({
                    "ok": proc.returncode == 0,
                    "stdout": proc.stdout,
                    "stderr": proc.stderr,
                    "results_dir": str(RESULTS_DIR),
                }, HTTPStatus.OK if proc.returncode == 0 else HTTPStatus.INTERNAL_SERVER_ERROR)
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        self._send_json({"ok": False, "error": f"Unknown endpoint: {path}"}, HTTPStatus.NOT_FOUND)


def ensure_assets() -> None:
    WEB_DIR.mkdir(parents=True, exist_ok=True)
    RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    if UPSTREAM_COLORS.is_file() and not LOCAL_COLORS.is_file():
        shutil.copy2(UPSTREAM_COLORS, LOCAL_COLORS)


def bind_server(preferred_port: int) -> tuple[ThreadingHTTPServer, int]:
    """Bind to preferred_port, falling back across safe ports (avoids Windows Hyper-V/WSL excluded port WinError 10013)."""
    candidates = [preferred_port, 18765, 28765, 38765, 48765, 0]
    seen: set[int] = set()
    last_err: Exception | None = None
    for p in candidates:
        if p in seen:
            continue
        seen.add(p)
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", p), LabHandler)
            return srv, int(srv.server_address[1])
        except OSError as exc:
            last_err = exc
            if p == preferred_port:
                print(f"[VST-Lab] 端口 {p} 被系统/Hyper-V 保留或占用 ({exc})，自动切换可用端口...")
    raise RuntimeError(f"无法绑定任何本地端口：{last_err}")


def main() -> None:
    ensure_assets()
    preferred_port = int(os.environ.get("VST_LAB_PORT", DEFAULT_PORT))
    no_browser = "--no-browser" in sys.argv

    cfg = load_config()
    server, actual_port = bind_server(preferred_port)
    url = f"http://127.0.0.1:{actual_port}"
    print("=" * 64)
    print("  VST Visual Perception Benchmark Lab (ISMAR 2026 1:1 Replica)")
    print(f"  URL       : {url}")
    print(f"  Recordings: {RECORDINGS_DIR}")
    print(f"  spotread  : {cfg.get('spotread_path') or '(未检测到，可在网页中指定或手工填数)'}")
    print("  Press Ctrl+C to stop.")
    print("=" * 64)

    if not no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[VST-Lab] Shutting down...")
        server.shutdown()


if __name__ == "__main__":
    main()
