(() => {
  "use strict";

  const DEFAULT_DEVICES = ["eyes", "Vision Pro", "Quest 3", "Pico Space Pro"];
  let DEVICES = DEFAULT_DEVICES.slice();
  const LIGHTS = ["Normal", "Low"];
  const TARGETS = { VA: 3, DVA: 3, CS: 3, CV: 2 };
  const DEFAULT_GRAY_LEVELS = [255, 254, 253, 252, 250, 248, 245, 240, 230, 220, 200, 170, 128, 64, 32, 0];
  const LS_CFG_KEY = "vst_lab_config_v1";
  const LS_REC_KEY = "vst_lab_recordings_v1";

  // Embedded IEEE ISMAR 2026 baseline medians (N=12 per light group) for offline/GitHub Pages comparison
  const ISMAR_BASELINES = {
    Normal: {
      logMAR: { eyes: -0.149, "Vision Pro": 0.301, "Quest 3": 0.341, "Quest Pro": 0.840 },
      logCS: { eyes: 1.877, "Vision Pro": 1.333, "Quest 3": 1.334, "Quest Pro": 0.092 },
      TES: { eyes: 13, "Vision Pro": 24, "Quest 3": 30, "Quest Pro": 62 },
    },
    Low: {
      logMAR: { eyes: -0.154, "Vision Pro": 0.444, "Quest 3": 0.614, "Quest Pro": 1.184 },
      logCS: { eyes: 1.800, "Vision Pro": 1.605, "Quest 3": 0.148, "Quest Pro": 0.0 },
      TES: { eyes: 8, "Vision Pro": 21, "Quest 3": 19, "Quest Pro": 64 },
    },
  };

  let isStaticMode = false;
  let lastSummaryData = null;

  let appConfig = null;
  let fmColors = null; // {"1": "#b2766f", ..., "88": "#b37673"}
  let sweepAbortFlag = false;

  // ---------- Utilities ----------
  const $ = (id) => document.getElementById(id);

  function showToast(msg, duration = 2600) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.add("show");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => el.classList.remove("show"), duration);
  }

  function nowTimestamp24h() {
    const d = new Date();
    const pad = (n, l = 2) => String(n).padStart(l, "0");
    return `${d.getFullYear()}_${pad(d.getMonth() + 1)}_${pad(d.getDate())}_${pad(d.getHours())}_${pad(d.getMinutes())}_${pad(d.getSeconds())}_${pad(d.getMilliseconds(), 3)}000`;
  }

  function safeFilePart(s) {
    return String(s || "").trim().replace(/[^A-Za-z0-9_\-\u4e00-\u9fff]+/g, "_");
  }

  function downloadTextFile(filename, content, mime = "text/csv;charset=utf-8") {
    const blob = new Blob(["\uFEFF" + content], { type: mime });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => {
      URL.revokeObjectURL(a.href);
      a.remove();
    }, 300);
  }

  function makeDefaultConfig() {
    return {
      participant_id: "1",
      eye_distance_m: 1.0,
      va_calibrated_e_height_cm: 2.4,
      va_calibrated_e_px: 91.0,
      cs_letter_height_cm: 4.9,
      spotread_path: "",
      display_mode_flag: "l",
      default_cs_curve: "srgb",
      custom_devices: [],
      ambient: {
        Normal: { target_lux: 572.0, measured_lux: null, cct_k: null, timestamp: null },
        Low: { target_lux: 117.0, measured_lux: null, cct_k: null, timestamp: null },
      },
      devices_meta: {
        eyes: { notes: "Naked eyes (BCVA)" },
        "Vision Pro": { firmware: "", notes: "" },
        "Quest 3": { firmware: "", notes: "" },
        "Pico Space Pro": { firmware: "", notes: "" },
      },
      monitor_meta: {
        model: "",
        icc_profile: "",
        brightness_setting: "100%",
        white_luminance_cdm2: null,
      },
      grayscale_calibration: DEFAULT_GRAY_LEVELS.map((g) => ({
        gray: g,
        virtual_contrast: Number((1.0 - g / 255.0).toFixed(6)),
        luminance_cdm2: null,
        cct_k: null,
      })),
    };
  }

  function lsLoadConfig() {
    try {
      const raw = localStorage.getItem(LS_CFG_KEY);
      if (raw) {
        return { ...makeDefaultConfig(), ...JSON.parse(raw) };
      }
    } catch (_) {}
    const def = makeDefaultConfig();
    try { localStorage.setItem(LS_CFG_KEY, JSON.stringify(def)); } catch (_) {}
    return def;
  }

  function lsSaveConfig(patch) {
    const merged = { ...lsLoadConfig(), ...patch };
    try { localStorage.setItem(LS_CFG_KEY, JSON.stringify(merged)); } catch (_) {}
    return merged;
  }

  function lsLoadRecordings() {
    try {
      const raw = localStorage.getItem(LS_REC_KEY);
      return raw ? JSON.parse(raw) : [];
    } catch (_) {
      return [];
    }
  }

  function lsSaveRecordings(list) {
    try { localStorage.setItem(LS_REC_KEY, JSON.stringify(list)); } catch (_) {}
  }

  function buildCsvFromPayload(payload, cfg) {
    const pid = String(payload.participant_id || cfg.participant_id || "1");
    const dev = String(payload.device || "eyes");
    const light = String(payload.light || "Normal");
    const ts = nowTimestamp24h();
    const ambInfo = cfg?.ambient?.[light] || {};
    const ambLux = ambInfo.measured_lux != null ? Number(ambInfo.measured_lux).toFixed(1) : "";
    const ambCct = ambInfo.cct_k != null ? Number(ambInfo.cct_k).toFixed(1) : "";
    const dSafe = safeFilePart(dev);
    const lSafe = safeFilePart(light);

    if (payload.test_type === "VA" || payload.test_type === "DVA") {
      const isDva = payload.test_type === "DVA";
      const spd = Number(payload.speed_deg_s || 15);
      const fname = isDva
        ? `DVA_ID_${pid}_Device_${dSafe}_Light_${lSafe}_Speed_${spd}dps_Trail_Both_${ts}.csv`
        : `VA_ID_${pid}_Device_${dSafe}_Light_${lSafe}_Trail_Both_${ts}.csv`;
      const header = isDva
        ? ["Timestamp", "ID", "Device", "Light", "Ambient_Lux", "Ambient_CCT", "Speed_deg_s", "trail", "time interval", "scale", "currentMinScale", "currentMaxScale", "Width", "Height", "Correct Button", "Pressed Button", "Is Correct", "VA", "logMAR"]
        : ["Timestamp", "ID", "Device", "Light", "Ambient_Lux", "Ambient_CCT", "trail", "time interval", "scale", "currentMinScale", "currentMaxScale", "Width", "Height", "Correct Button", "Pressed Button", "Is Correct", "VA", "logMAR"];
      const lines = [header.join(",")];
      for (const r of payload.trials || []) {
        const cols = [
          r.timestamp || ts, pid, dev, light, ambLux, ambCct,
          ...(isDva ? [spd.toFixed(2)] : []),
          "Both", Number(r.interval || 0).toFixed(4),
          Number(r.scale || 0).toFixed(6), Number(r.minScale || 0).toFixed(6), Number(r.maxScale || 0).toFixed(6),
          Number(r.widthPx || 0).toFixed(2), Number(r.heightPx || 0).toFixed(2),
          r.correctButton || "", r.pressedButton || "", Boolean(r.isCorrect),
          Number(r.va || 0).toFixed(6), Number(r.logMAR || 0).toFixed(6),
        ];
        lines.push(cols.join(","));
      }
      const lm = Number(payload.final_logmar || 0);
      return {
        fname,
        csv: lines.join("\n") + "\n",
        value: lm,
        label: isDva ? `DVA ${lm.toFixed(3)} @${spd}°/s` : `logMAR ${lm.toFixed(3)}`,
        summary: { va: Number(payload.final_va || 0), logMAR: lm, ...(isDva ? { speed_deg_s: spd } : {}) },
      };
    }

    if (payload.test_type === "CS") {
      const fname = `VCS_ID_${pid}_Device_${dSafe}_Light_${lSafe}_Trail_Both_${ts}.csv`;
      const header = ["Timestamp", "ID", "Device", "Light", "Ambient_Lux", "Ambient_CCT", "trail", "time interval", "Virtual contrast", "currentMinContrast", "currentMaxContrast", "Correct letter", "Pressed letter", "Is Correct", "Virtual contrast sensitivity", "Weber contrast", "logCS"];
      const lines = [header.join(",")];
      for (const r of payload.trials || []) {
        const vc = Number(r.virtualContrast ?? 1);
        const vcs = vc > 1e-9 ? 1 / vc : 0;
        const cal = interpolateWeberLogCS(vc, cfg.grayscale_calibration, cfg.default_cs_curve);
        const { weber, logCS } = cal;
        lines.push([
          r.timestamp || ts, pid, dev, light, ambLux, ambCct, "Both",
          Number(r.interval || 0).toFixed(4), vc.toFixed(6),
          Number(r.minContrast || 0).toFixed(6), Number(r.maxContrast || 1).toFixed(6),
          r.correctLetters || "", r.pressedLetters || "", Boolean(r.isCorrect),
          vcs.toFixed(6), weber == null ? "" : weber.toFixed(6), logCS == null ? "" : logCS.toFixed(6),
        ].join(","));
      }
      const fvc = Number(payload.final_virtual_contrast ?? 1);
      const floored = Boolean(payload.floored);
      const cal = floored ? { weber: 1.0, logCS: 0.0, source: "floored" } : interpolateWeberLogCS(fvc, cfg.grayscale_calibration, cfg.default_cs_curve);
      const val = cal.logCS != null ? cal.logCS : (fvc > 1e-9 ? Math.log10(1 / fvc) : 0);
      const srcTag = cal.source === "measured" ? "" : (cal.source === "floored" ? " (触底)" : ` (${cal.curveLabel || "sRGB估算"})`);
      return {
        fname,
        csv: lines.join("\n") + "\n",
        value: val,
        label: `logCS ${val.toFixed(3)}${srcTag}`,
        summary: { virtual_contrast: fvc, weber_contrast: cal.weber, logCS: cal.logCS, floored, source: cal.source, curve_label: cal.curveLabel },
      };
    }

    // CV
    const fname = `VC_ID_${pid}_Device_${dSafe}_Light_${lSafe}_Trail_Both_${ts}.csv`;
    const rowsArr = payload.rows || [[], [], [], []];
    const rowErr = payload.row_errors || [0, 0, 0, 0];
    const tes = Number(payload.errorScore || 0);
    const tTime = Number(payload.test_time || 0);
    const header = ["id", "currentDevice", "Light", "Ambient_Lux", "Ambient_CCT", "currentTrail", "row1", "row2", "row3", "row4", "errorScore", "row1_err", "row2_err", "row3_err", "row4_err", "test_time"];
    const line = [pid, dev, light, ambLux, ambCct, "Both", ...rowsArr.map((r) => r.join(";")), tes, ...rowErr, tTime.toFixed(3)];
    return {
      fname,
      csv: header.join(",") + "\n" + line.join(",") + "\n",
      value: tes,
      label: `TES ${Math.round(tes)}`,
      summary: { errorScore: tes, row_errors: rowErr, test_time: tTime },
    };
  }

  function buildStaticSummary(cfg) {
    const list = lsLoadRecordings();
    const counts = {};
    for (const light of LIGHTS) {
      counts[light] = {};
      for (const dev of DEVICES) {
        counts[light][dev] = { VA: [], DVA: [], CS: [], CV: [] };
      }
    }
    const recent = list.map((item) => {
      // Re-evaluate CS logCS live if grayscale calibration was updated later
      let val = item.value;
      let label = item.label;
      if (item.type === "CS" && item.final_virtual_contrast != null) {
        const cal = item.floored ? { logCS: 0.0, source: "floored" } : interpolateWeberLogCS(item.final_virtual_contrast, cfg.grayscale_calibration, cfg.default_cs_curve);
        if (cal.logCS != null) {
          val = cal.logCS;
          const srcTag = cal.source === "measured" ? "" : (cal.source === "floored" ? " (触底)" : ` (${cal.curveLabel || "sRGB估算"})`);
          label = `logCS ${cal.logCS.toFixed(3)}${srcTag}`;
        }
      }
      const entry = { ...item, value: val, label };
      if (counts[item.light]) {
        if (!counts[item.light][item.device]) {
          counts[item.light][item.device] = { VA: [], DVA: [], CS: [], CV: [] };
        }
        counts[item.light][item.device][item.type].push(entry);
      }
      return entry;
    });
    return { ok: true, counts, recent: recent.slice(0, 50), total_files: recent.length };
  }

  async function detectRuntimeMode() {
    try {
      const r = await fetch("/api/meter/status", { cache: "no-store" });
      const ct = r.headers.get("content-type") || "";
      if (r.ok && ct.includes("application/json")) {
        const j = await r.json();
        if (j && j.ok === true) {
          isStaticMode = false;
          return;
        }
      }
    } catch (_) {}
    isStaticMode = true;
  }

  async function apiGet(url) {
    if (!isStaticMode) {
      const r = await fetch(url, { cache: "no-store" });
      return r.json();
    }
    const path = url.split("?")[0];
    if (path === "/api/config") return { ok: true, config: lsLoadConfig() };
    if (path === "/api/colors") {
      const r = await fetch("./colors.json", { cache: "no-store" });
      return { ok: true, colors: await r.json() };
    }
    if (path === "/api/meter/status") return { ok: true, available: false, static_mode: true, spotread_path: "" };
    if (path === "/api/displays") {
      const w = Math.round(window.screen.width * (window.devicePixelRatio || 1));
      const h = Math.round(window.screen.height * (window.devicePixelRatio || 1));
      return { ok: true, displays: [], current: { label: `浏览器屏幕 (${w}×${h})`, width_cm: null, height_cm: null } };
    }
    if (path === "/api/recordings/summary") return buildStaticSummary(lsLoadConfig());
    return { ok: false, error: `Static mode unsupported GET: ${path}` };
  }

  async function apiPost(url, data) {
    if (!isStaticMode) {
      const r = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      });
      return r.json();
    }
    const path = url.split("?")[0];
    if (path === "/api/config") return { ok: true, config: lsSaveConfig(data) };
    if (path === "/api/meter/read") {
      return {
        ok: false,
        error: "在线静态网页版无法直接读取本机 USB 校色仪，请手工填入读数；如需自动驱动 i1Display Pro，请克隆仓库运行本地 start_lab.py。",
      };
    }
    if (path === "/api/recordings/save") {
      const cfg = lsLoadConfig();
      const built = buildCsvFromPayload(data, cfg);
      const list = lsLoadRecordings();
      const d = new Date();
      const pad = (n) => String(n).padStart(2, "0");
      const mtime = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
      list.unshift({
        file: built.fname,
        type: data.test_type,
        device: data.device,
        light: data.light,
        value: built.value,
        label: built.label,
        mtime,
        csv: built.csv,
        final_virtual_contrast: data.final_virtual_contrast ?? null,
        floored: Boolean(data.floored),
      });
      lsSaveRecordings(list);
      return { ok: true, filename: built.fname, summary: built.summary };
    }
    if (path === "/api/recordings/delete") {
      const list = lsLoadRecordings().filter((x) => x.file !== data.filename);
      lsSaveRecordings(list);
      return { ok: true, deleted: data.filename };
    }
    if (path === "/api/analyze") {
      return { ok: true, static_mode: true };
    }
    return { ok: false, error: `Static mode unsupported POST: ${path}` };
  }

  function computeVisualAcuity(pxSize, calibratedPx, calibratedMeters = 0.024, eyeDistM = 1.0) {
    // Exact formula matching VisionTestE.cs (lines 172-183 & 544-579)
    const metersPerPx = calibratedMeters / calibratedPx;
    const newESize = pxSize * metersPerPx;
    const newEGapSize = 0.2 * newESize;
    const angleDeg = 2 * Math.atan(newEGapSize / (2 * eyeDistM)) * (180 / Math.PI);
    const marArcmin = angleDeg * 60.0;
    const vaDecimal = 1.0 / marArcmin;
    const logMAR = Math.log10(marArcmin);
    return { vaDecimal, logMAR, marArcmin, physicalHeightMm: newESize * 1000 };
  }

  function evalDefaultEOTF(u, preset = "srgb") {
    const x = Math.max(0, Math.min(1, u));
    if (preset === "gamma22") {
      // Typical desktop IPS/LCD (1000:1 contrast floor + Gamma 2.2)
      return 0.001 + 0.999 * Math.pow(x, 2.2);
    }
    if (preset === "gamma24") {
      // Dark-room OLED / BT.1886
      return Math.pow(x, 2.4);
    }
    // Default: IEC 61966-2-1 standard sRGB EOTF (matches calibrated IPS within ±0.03 logCS!)
    return x <= 0.04045 ? x / 12.92 : Math.pow((x + 0.055) / 1.055, 2.4);
  }

  function curvePresetLabel(preset = "srgb") {
    if (preset === "gamma22") return "Gamma 2.2估算";
    if (preset === "gamma24") return "Gamma 2.4估算";
    return "sRGB默认估算";
  }

  function interpolateWeberLogCS(virtualContrast, grayRows, curvePreset = "srgb") {
    const pts = (grayRows || [])
      .filter((r) => r.luminance_cdm2 !== null && r.luminance_cdm2 !== "" && !isNaN(Number(r.luminance_cdm2)))
      .map((r) => ({ vc: Number(r.virtual_contrast), lum: Number(r.luminance_cdm2) }))
      .sort((a, b) => a.vc - b.vc);

    const vc = Math.max(0, Math.min(1, Number(virtualContrast)));

    if (pts.length >= 2 && pts[0].lum > 0) {
      const lBg = pts[0].lum;
      let lTarget = pts[pts.length - 1].lum;
      if (vc <= pts[0].vc) {
        lTarget = pts[0].lum;
      } else if (vc < pts[pts.length - 1].vc) {
        for (let i = 0; i < pts.length - 1; i++) {
          if (vc >= pts[i].vc && vc <= pts[i + 1].vc) {
            const span = pts[i + 1].vc - pts[i].vc;
            const t = span > 1e-9 ? (vc - pts[i].vc) / span : 0;
            lTarget = pts[i].lum + t * (pts[i + 1].lum - pts[i].lum);
            break;
          }
        }
      }
      const weber = Math.max(0, (lBg - lTarget) / lBg);
      if (weber <= 1e-9) return { weber: 0, logCS: null, source: "measured", curveLabel: "实测标定" };
      return { weber, logCS: Math.log10(1 / weber), source: "measured", curveLabel: "实测标定" };
    }

    // Non-colorimeter fallback: standard display EOTF (IEC 61966-2-1 sRGB by default)
    const preset = curvePreset || appConfig?.default_cs_curve || "srgb";
    const u = 1.0 - vc;
    const relBg = evalDefaultEOTF(1.0, preset);
    const relTarget = evalDefaultEOTF(u, preset);
    const weber = Math.max(0, (relBg - relTarget) / relBg);
    if (weber <= 1e-9) return { weber: 0, logCS: null, source: "default_curve", curveLabel: curvePresetLabel(preset) };
    return { weber, logCS: Math.log10(1 / weber), source: "default_curve", curveLabel: curvePresetLabel(preset) };
  }

  function enterFullscreen() {
    if (!document.fullscreenElement && document.documentElement.requestFullscreen) {
      document.documentElement.requestFullscreen().catch(() => {});
    }
  }

  function exitFullscreenIfAny() {
    if (document.fullscreenElement && document.exitFullscreen) {
      document.exitFullscreen().catch(() => {});
    }
  }

  // ---------- Navigation ----------
  function switchTab(tabName) {
    document.querySelectorAll(".tab-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tabName);
    });
    document.querySelectorAll(".view").forEach((v) => {
      v.classList.toggle("active", v.id === `view-${tabName}`);
    });
    if (tabName === "hub") refreshHub();
    if (tabName === "calibration") renderCalibrationUI();
    syncLightSelectors();
  }

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  $("btn-fullscreen-toggle").addEventListener("click", () => {
    if (document.fullscreenElement) exitFullscreenIfAny();
    else enterFullscreen();
  });

  // ---------- Meter Status ----------
  async function checkMeterStatus() {
    const pill = $("meter-status-pill");
    const res = await apiGet("/api/meter/status");
    if (res.static_mode) {
      pill.className = "pill ok";
      pill.innerHTML = `<span class="dot"></span>在线静态版 · 浏览器本地存储`;
      pill.title = "数据自动保存在当前浏览器 localStorage，支持导出 CSV";
      const recTitle = $("recent-recordings-title");
      if (recTitle) recTitle.innerHTML = `最近记录（保存在当前浏览器本地，支持一键导出 CSV）`;
      const ambMsg = $("ambient-meter-msg");
      if (ambMsg) ambMsg.textContent = "在线静态版请手工填入照度计 / DisplayCAL 读数并保存（本地 Python 版支持 USB 自动读数）";
    } else if (res.available) {
      pill.className = "pill ok";
      pill.innerHTML = `<span class="dot"></span>Argyll spotread 已就绪`;
      pill.title = res.spotread_path;
    } else {
      pill.className = "pill warn";
      pill.innerHTML = `<span class="dot"></span>未找到 spotread (可手工填数)`;
    }
    return res;
  }

  function syncDeviceSelectors() {
    const customs = Array.isArray(appConfig?.custom_devices) ? appConfig.custom_devices : [];
    DEVICES = [...DEFAULT_DEVICES, ...customs.filter((d) => d && !DEFAULT_DEVICES.includes(d))];
    for (const selId of ["va-device", "dva-device", "cs-device", "cv-device"]) {
      const sel = $(selId);
      if (!sel) continue;
      const cur = sel.value;
      sel.innerHTML = DEVICES.map((d) => `<option value="${d}">${d === "eyes" ? "eyes (裸眼)" : d}</option>`).join("");
      if (DEVICES.includes(cur)) sel.value = cur;
    }
  }

  // ---------- Light Label Formatting (User-Measured First) ----------
  function formatLightLabel(light, includeRef = false) {
    const info = appConfig?.ambient?.[light] || {};
    const name = light === "Normal" ? "Normal 正常光" : "Low 低光";
    const refLux = light === "Normal" ? 572 : 117;
    if (info.measured_lux != null && info.measured_lux !== "") {
      const cctPart = info.cct_k != null ? `, ${Math.round(info.cct_k)}K` : "";
      const refPart = includeRef ? ` ｜ 论文参考 ${refLux} lux` : "";
      return `${name}（实测 ${Number(info.measured_lux).toFixed(1)} lux${cctPart}${refPart}）`;
    }
    return includeRef
      ? `${name}（尚未测照度 ｜ 论文参考 ${refLux} lux）`
      : `${name}（尚未测照度）`;
  }

  function syncLightSelectors() {
    for (const selId of ["va-light", "dva-light", "cs-light", "cv-light"]) {
      const sel = $(selId);
      if (!sel) continue;
      Array.from(sel.options).forEach((opt) => {
        opt.textContent = formatLightLabel(opt.value, false);
      });
    }
    const sub = $("hub-subtitle");
    if (sub) {
      const nInfo = appConfig?.ambient?.Normal?.measured_lux;
      const lInfo = appConfig?.ambient?.Low?.measured_lux;
      const nTxt = nInfo != null ? `${Number(nInfo).toFixed(1)} lux` : "待测";
      const lTxt = lInfo != null ? `${Number(lInfo).toFixed(1)} lux` : "待测";
      sub.innerHTML = `设备：<code>eyes</code> / <code>Vision Pro</code> / <code>Quest 3</code> / <code>Pico Space Pro</code> · 实测光照：<code>Normal ${nTxt}</code> & <code>Low ${lTxt}</code>（论文参考 572 / 117 lux）· 双眼 <code>Both</code>`;
    }
  }

  // ---------- Hub & Progress Matrix ----------
  async function refreshHub() {
    syncDeviceSelectors();
    syncLightSelectors();
    const summary = await apiGet("/api/recordings/summary");
    const container = $("hub-matrix-container");
    if (!summary.ok) return;
    lastSummaryData = summary;

    let html = "";
    for (const light of LIGHTS) {
      const lightLabel = formatLightLabel(light, true);
      html += `<h3 style="margin:12px 0 6px;">${lightLabel}</h3>`;
      html += `<table><thead><tr><th>设备</th><th>VA 静态视敏度 (3)</th><th>DVA 动态拖影 (3)</th><th>CS 对比度 (3)</th><th>CV 色觉 (2)</th></tr></thead><tbody>`;
      for (const dev of DEVICES) {
        const rec = summary.counts[light][dev];
        html += `<tr><td><b>${dev}</b></td>`;
        for (const ttype of ["VA", "DVA", "CS", "CV"]) {
          const arr = rec[ttype] || [];
          const n = arr.length;
          const target = TARGETS[ttype];
          const cls = n >= target ? "done" : n > 0 ? "partial" : "";
          let medStr = "";
          if (n > 0) {
            const vals = arr.map((x) => x.value).filter((v) => !isNaN(v)).sort((a, b) => a - b);
            if (vals.length) {
              const mid = vals[Math.floor(vals.length / 2)];
              medStr = ttype === "CV" ? ` · 中位 ${Math.round(mid)}` : ` · 中位 ${mid.toFixed(2)}`;
            }
          }
          html += `<td><button class="matrix-cell ${cls}" data-jump-type="${ttype}" data-jump-light="${light}" data-jump-device="${dev}">${n} / ${target}${medStr}</button></td>`;
        }
        html += `</tr>`;
      }
      html += `</tbody></table>`;
    }
    container.innerHTML = html;

    container.querySelectorAll(".matrix-cell").forEach((btn) => {
      btn.addEventListener("click", () => {
        const t = btn.dataset.jumpType.toLowerCase();
        $(`${t}-light`).value = btn.dataset.jumpLight;
        $(`${t}-device`).value = btn.dataset.jumpDevice;
        switchTab(t);
        showToast(`已选中 ${btn.dataset.jumpLight} · ${btn.dataset.jumpDevice}`);
      });
    });

    // Recent table
    $("recent-count-label").textContent = `共 ${summary.total_files} 条`;
    const tbody = $("recent-recordings-body");
    if (!summary.recent.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="muted" style="text-align:center;">暂无测试记录。请先在「2. 仪器与尺寸标定」完成校准后开始测试。</td></tr>`;
    } else {
      tbody.innerHTML = summary.recent
        .map(
          (r) => `<tr>
            <td>${r.mtime}</td>
            <td><b>${r.type}</b></td>
            <td>${r.light}</td>
            <td>${r.device}</td>
            <td><code>${r.label}</code></td>
            <td class="muted" style="font-size:11.5px;">${r.file}</td>
            <td style="white-space:nowrap;">
              ${r.csv ? `<button class="btn btn-sm" data-dl-file="${r.file}">下载 CSV</button> ` : ""}
              <button class="btn btn-sm btn-danger" data-del-file="${r.file}">删除</button>
            </td>
          </tr>`
        )
        .join("");
      tbody.querySelectorAll("[data-dl-file]").forEach((b) => {
        b.addEventListener("click", () => {
          const item = summary.recent.find((x) => x.file === b.dataset.dlFile);
          if (item && item.csv) downloadTextFile(item.file, item.csv);
        });
      });
      tbody.querySelectorAll("[data-del-file]").forEach((b) => {
        b.addEventListener("click", async () => {
          const fname = b.dataset.delFile;
          if (!confirm(`确认删除这条记录？\n${fname}`)) return;
          const resp = await apiPost("/api/recordings/delete", { filename: fname });
          if (resp.ok) {
            showToast("已删除记录");
            refreshHub();
          }
        });
      });
    }

    // Metadata summary
    if (appConfig) {
      const nLux = appConfig.ambient?.Normal?.measured_lux;
      const lLux = appConfig.ambient?.Low?.measured_lux;
      $("hub-lux-normal").textContent = nLux != null ? `${nLux} lux` : "未测";
      $("hub-lux-low").textContent = lLux != null ? `${lLux} lux` : "未测";
      const rows = appConfig.grayscale_calibration || [];
      const filledGray = rows.filter((r) => r.luminance_cdm2 != null).length;
      $("hub-gray-status").textContent = filledGray >= 16 ? "已完成 (16/16)" : `已测 ${filledGray}/16 档`;

      const row255 = rows.find((r) => r.gray === 255);
      const whiteNits = row255?.luminance_cdm2 ?? appConfig.monitor_meta?.white_luminance_cdm2 ?? null;
      $("hub-white-nits").textContent = whiteNits != null ? `${Number(whiteNits).toFixed(1)} cd/m²` : "未测";

      $("meta-vp-fw").value = appConfig.devices_meta?.["Vision Pro"]?.firmware || "";
      $("meta-q3-fw").value = appConfig.devices_meta?.["Quest 3"]?.firmware || "";
      $("meta-pico-fw").value = appConfig.devices_meta?.["Pico Space Pro"]?.firmware || "";
      $("meta-monitor").value = appConfig.monitor_meta?.model || "";
      $("meta-monitor-pct").value = appConfig.monitor_meta?.brightness_setting || "";
      $("meta-monitor-nits").value = whiteNits != null ? Number(whiteNits).toFixed(1) : "";
    }
  }

  $("btn-refresh-hub").addEventListener("click", refreshHub);

  $("btn-add-device").addEventListener("click", async () => {
    const inp = $("custom-device-input");
    const name = inp.value.trim();
    if (!name) return;
    if (DEVICES.includes(name)) {
      showToast(`设备 ${name} 已在列表中`);
      return;
    }
    appConfig.custom_devices = [...(appConfig.custom_devices || []), name];
    await apiPost("/api/config", { custom_devices: appConfig.custom_devices });
    inp.value = "";
    refreshHub();
    showToast(`已添加自定义设备：${name}`);
  });

  function buildSummaryCsvText(summary) {
    const lines = ["Light,Metric,Device,N_runs,Median,Min,Max,ISMAR26_Ref_Median"];
    const mapType = { VA: "logMAR", DVA: "DVA_logMAR", CS: "logCS", CV: "TES" };
    for (const light of LIGHTS) {
      for (const ttype of ["VA", "DVA", "CS", "CV"]) {
        const mKey = mapType[ttype];
        for (const dev of DEVICES) {
          const arr = (summary?.counts?.[light]?.[dev]?.[ttype] || []).map((x) => x.value).filter((v) => !isNaN(v)).sort((a, b) => a - b);
          if (!arr.length) continue;
          const mid = arr[Math.floor(arr.length / 2)];
          const ref = ISMAR_BASELINES[light]?.[mKey]?.[dev];
          lines.push([light, mKey, dev, arr.length, mid.toFixed(4), arr[0].toFixed(4), arr[arr.length - 1].toFixed(4), ref ?? ""].join(","));
        }
      }
    }
    return lines.join("\n") + "\n";
  }

  $("btn-export-summary-csv").addEventListener("click", async () => {
    const summary = lastSummaryData || (await apiGet("/api/recordings/summary"));
    downloadTextFile(`vst_benchmark_summary_${nowTimestamp24h().slice(0, 10)}.csv`, buildSummaryCsvText(summary));
    showToast("已导出汇总 CSV");
  });

  $("btn-save-meta").addEventListener("click", async () => {
    appConfig.devices_meta = appConfig.devices_meta || {};
    appConfig.devices_meta["Vision Pro"] = { ...(appConfig.devices_meta["Vision Pro"] || {}), firmware: $("meta-vp-fw").value.trim() };
    appConfig.devices_meta["Quest 3"] = { ...(appConfig.devices_meta["Quest 3"] || {}), firmware: $("meta-q3-fw").value.trim() };
    appConfig.devices_meta["Pico Space Pro"] = { ...(appConfig.devices_meta["Pico Space Pro"] || {}), firmware: $("meta-pico-fw").value.trim() };
    const nitsRaw = $("meta-monitor-nits").value.trim();
    const nitsVal = nitsRaw === "" ? null : Number(nitsRaw);
    appConfig.monitor_meta = {
      ...(appConfig.monitor_meta || {}),
      model: $("meta-monitor").value.trim(),
      brightness_setting: $("meta-monitor-pct").value.trim(),
      white_luminance_cdm2: nitsVal,
    };
    // Sync white peak luminance to Grayscale RGB 255 if entered
    const row255 = (appConfig.grayscale_calibration || []).find((r) => r.gray === 255);
    if (row255 && nitsVal != null && !isNaN(nitsVal)) {
      row255.luminance_cdm2 = nitsVal;
    }
    await apiPost("/api/config", {
      devices_meta: appConfig.devices_meta,
      monitor_meta: appConfig.monitor_meta,
      grayscale_calibration: appConfig.grayscale_calibration,
    });
    refreshHub();
    showToast("设备与显示器元数据（含白场亮度）已保存");
  });

  $("btn-measure-white-nits").addEventListener("click", () => {
    const idx255 = (appConfig.grayscale_calibration || []).findIndex((r) => r.gray === 255);
    if (idx255 >= 0) runMeterSweep([idx255]);
  });

  let detectedDisplayInfo = null;

  async function detectCurrentDisplay(forceFill = false) {
    const cx = Math.round((window.screenX ?? window.screenLeft ?? 0) + (window.outerWidth || window.innerWidth) / 2);
    const cy = Math.round((window.screenY ?? window.screenTop ?? 0) + (window.outerHeight || window.innerHeight) / 2);
    const res = await apiGet(`/api/displays?cx=${cx}&cy=${cy}`);
    if (!res.ok || !res.current) return null;
    const d = res.current;
    detectedDisplayInfo = d;
    const sizeStr = d.width_mm && d.height_mm
      ? ` · EDID ${d.width_mm}×${d.height_mm} mm (约 ${d.diag_in || "?"} 英寸)`
      : (d.width_cm && d.height_cm ? ` · EDID ${d.width_cm}×${d.height_cm} cm` : "");
    const hint = $("detected-display-hint");
    if (hint) {
      hint.textContent = `当前网页所在屏幕：${d.label}${sizeStr}（如厂商 EDID 未写入零售后缀，可直接在上方输入框手工修改）`;
    }
    const existing = (appConfig?.monitor_meta?.model || "").trim();
    if (forceFill || !existing) {
      $("meta-monitor").value = d.label;
      appConfig.monitor_meta = { ...(appConfig.monitor_meta || {}), model: d.label };
      await apiPost("/api/config", { monitor_meta: appConfig.monitor_meta });
      if (forceFill) showToast(`已识别当前屏幕：${d.label}`);
    }
    return d;
  }

  $("btn-detect-display").addEventListener("click", () => detectCurrentDisplay(true));

  $("btn-run-analyze").addEventListener("click", async () => {
    const out = $("analyze-output");
    out.style.display = "block";
    if (isStaticMode) {
      const summary = await apiGet("/api/recordings/summary");
      const mapType = { VA: "logMAR ↓", DVA: "DVA 拖影 ↓", CS: "logCS ↑", CV: "TES ↓" };
      const refKey = { VA: "logMAR", DVA: "DVA_logMAR", CS: "logCS", CV: "TES" };
      let rowsHtml = "";
      for (const light of LIGHTS) {
        for (const ttype of ["VA", "DVA", "CS", "CV"]) {
          for (const dev of DEVICES) {
            const arr = (summary?.counts?.[light]?.[dev]?.[ttype] || []).map((x) => x.value).filter((v) => !isNaN(v)).sort((a, b) => a - b);
            if (!arr.length) continue;
            const med = arr[Math.floor(arr.length / 2)];
            const fmt = (v) => (ttype === "CV" ? Math.round(v) : v.toFixed(3));
            const ref = ISMAR_BASELINES[light]?.[refKey[ttype]]?.[dev];
            rowsHtml += `<tr><td>${light}</td><td>${mapType[ttype]}</td><td><b>${dev}</b></td><td>${arr.length}</td><td><b>${fmt(med)}</b></td><td>[${fmt(arr[0])}, ${fmt(arr[arr.length - 1])}]</td><td>${ref != null ? ref : "—"}</td></tr>`;
          }
        }
      }
      if (!rowsHtml) {
        out.innerHTML = `<span class="muted">暂无测试记录。完成任意测试后即可在此一键汇总对比 ISMAR 2026 基线，并导出 CSV。</span>`;
      } else {
        out.innerHTML = `
          <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:8px;">
            <b>在线汇总报告（对照 IEEE ISMAR 2026 基线中位数）</b>
            <button class="btn btn-sm btn-primary" id="btn-inline-dl-summary">下载汇总 CSV</button>
          </div>
          <table>
            <thead><tr><th>光照</th><th>指标</th><th>设备</th><th>次数</th><th>中位数</th><th>范围 [Min, Max]</th><th>ISMAR 2026 参考</th></tr></thead>
            <tbody>${rowsHtml}</tbody>
          </table>
          <p class="muted" style="margin:8px 0 0;">提示：如需生成 300 DPI 学术对比图与 9:16 瑞士杂志风手机海报，可从 GitHub 克隆仓库运行本地 <code>python analyze.py</code>。</p>`;
        $("btn-inline-dl-summary").addEventListener("click", () => {
          downloadTextFile(`vst_benchmark_summary_${nowTimestamp24h().slice(0, 10)}.csv`, buildSummaryCsvText(summary));
        });
      }
      showToast("在线汇总表已生成");
      return;
    }

    out.innerHTML = `<span class="muted">正在运行 analyze.py 生成报告与对比图...</span>`;
    const res = await apiPost("/api/analyze", {});
    if (res.ok) {
      out.innerHTML = `<b>分析完成！</b> 输出目录：<code>${res.results_dir}</code><pre style="white-space:pre-wrap; font-size:12px; margin:8px 0 0;">${res.stdout || ""}</pre>`;
      showToast("对比报告与图表已生成");
    } else {
      out.innerHTML = `<b style="color:var(--danger);">分析失败</b><pre style="white-space:pre-wrap; font-size:12px;">${res.stderr || res.error || ""}</pre>`;
    }
  });

  // ---------- Calibration Tab ----------
  function renderCalibrationUI() {
    if (!appConfig) return;
    $("cal-spotread-path").value = appConfig.spotread_path || "";
    $("cal-display-flag").value = appConfig.display_mode_flag || "l";
    if ($("cal-default-curve")) {
      $("cal-default-curve").value = appConfig.default_cs_curve || "srgb";
    }

    $("lux-normal-input").value = appConfig.ambient?.Normal?.measured_lux ?? "";
    $("cct-normal-input").value = appConfig.ambient?.Normal?.cct_k ?? "";
    $("lux-low-input").value = appConfig.ambient?.Low?.measured_lux ?? "";
    $("cct-low-input").value = appConfig.ambient?.Low?.cct_k ?? "";

    const px = Number(appConfig.va_calibrated_e_px || 91);
    updateZoomBanner();
    updateVACalPreview(px);
    renderGrayscaleTable();
    renderGrayscaleChart();
  }

  const CARD_WIDTH_MM = 85.6;
  const CARD_HEIGHT_MM = 53.98;
  const CARD_RADIUS_MM = 3.18;
  const E_TARGET_MM = 24.0;

  function setCalMode(mode) {
    const isCard = mode === "card";
    $("btn-cal-mode-card").classList.toggle("active", isCard);
    $("btn-cal-mode-ruler").classList.toggle("active", !isCard);
    $("cal-card-panel").style.display = isCard ? "block" : "none";
    $("cal-ruler-panel").style.display = isCard ? "none" : "block";
    const dpr = (window.devicePixelRatio || 1).toFixed(2);
    $("cal-size-desc").innerHTML = isCard
      ? `拿出一张标准<b>银行卡 / 身份证</b>（ISO 7810 标准尺寸 <b>85.60 × 53.98 mm</b>）贴在屏幕上，拖动下方滑块让卡片边框与实体卡完全重合，即自动同步 2.40 cm 视标像素。当前 <code>devicePixelRatio = <span id="cal-dpr">${dpr}</span></code>。`
      : `严格对齐原论文：观距锁定 <b>1.00 m</b>，用直尺贴屏幕测量下方 <b>E 视标高度 = 2.40 cm</b>。当前 <code>devicePixelRatio = <span id="cal-dpr">${dpr}</span></code>。`;
  }

  $("btn-cal-mode-card").addEventListener("click", () => setCalMode("card"));
  $("btn-cal-mode-ruler").addEventListener("click", () => setCalMode("ruler"));

  function updateVACalPreview(ePx) {
    const clampedE = Math.max(20, Math.min(350, Number(ePx)));
    const pxPerMm = clampedE / E_TARGET_MM;
    const cardW = pxPerMm * CARD_WIDTH_MM;
    const cardH = pxPerMm * CARD_HEIGHT_MM;
    const cardR = pxPerMm * CARD_RADIUS_MM;

    // Sync Ruler E controls
    $("cal-e-slider").value = clampedE.toFixed(1);
    $("cal-e-px-input").value = clampedE.toFixed(1);
    const svg = $("cal-e-svg");
    svg.setAttribute("width", clampedE.toFixed(1));
    svg.setAttribute("height", clampedE.toFixed(1));

    // Sync Bank Card controls (bidirectional!)
    $("cal-card-slider").value = cardW.toFixed(1);
    $("cal-card-px-input").value = cardW.toFixed(1);
    const cardEl = $("cal-bank-card");
    if (cardEl) {
      cardEl.style.width = `${cardW.toFixed(1)}px`;
      cardEl.style.height = `${cardH.toFixed(1)}px`;
      cardEl.style.borderRadius = `${cardR.toFixed(1)}px`;
    }

    const dpr = window.devicePixelRatio || 1;
    const dprEl = $("cal-dpr");
    if (dprEl) dprEl.textContent = dpr.toFixed(2);
    const physPx = clampedE * dpr;
    const physPpi = pxPerMm * dpr * 25.4;
    $("cal-e-info").textContent = `实测比例 ${pxPerMm.toFixed(2)} CSS px/mm（等效物理 ${physPpi.toFixed(0)} PPI）｜ 2.40 cm E = ${clampedE.toFixed(1)} CSS px（物理 ${physPx.toFixed(1)} px），VA=1.0 对应约 ${(clampedE * 0.0606 * dpr).toFixed(1)} 物理像素。`;
  }

  function updateFromCardWidthPx(cardW) {
    const ePx = Number(cardW) * (E_TARGET_MM / CARD_WIDTH_MM);
    updateVACalPreview(ePx);
  }

  function estimateBrowserZoom() {
    // In Chromium/Edge, outerWidth is in OS DIPs while innerWidth is in zoomed CSS px.
    // Subtract typical ~16px window chrome border when not fullscreen.
    if (!window.outerWidth || !window.innerWidth) return 1.0;
    const isFs = Boolean(document.fullscreenElement);
    const chromeW = isFs ? 0 : 16;
    const raw = (window.outerWidth - chromeW) / window.innerWidth;
    if (!isFinite(raw) || raw < 0.25 || raw > 5.0) return 1.0;
    // Ignore huge discrepancies caused by docked DevTools sidebar
    if (window.outerHeight && window.innerHeight) {
      const rawH = window.outerHeight / window.innerHeight;
      if (Math.abs(raw - rawH) > 0.35 && raw > rawH + 0.3) return Math.max(0.25, Math.min(5.0, rawH));
    }
    return raw;
  }

  function updateZoomBanner() {
    const banner = $("cal-zoom-banner");
    const textEl = $("cal-zoom-text");
    const badgeEl = $("cal-zoom-badge");
    if (!banner || !badgeEl) return;
    const z = estimateBrowserZoom();
    const zPct = Math.round(z * 100);
    const dpr = (window.devicePixelRatio || 1).toFixed(2);
    const isNormal = Math.abs(z - 1.0) <= 0.06;
    banner.classList.toggle("ok", isNormal);
    if (isNormal) {
      textEl.innerHTML = `✓ <b>浏览器缩放已处于 100%</b>（请保持 <code>Ctrl + 0</code> 100% 缩放完成校准与测试，避免视标重采样模糊）`;
      badgeEl.textContent = `浏览器 ~100% · 总 DPR ${dpr}×`;
    } else {
      textEl.innerHTML = `⚠️ 检测到<b>浏览器缩放约 ${zPct}%</b>！请先按 <code>Ctrl + 0</code>（macOS <code>⌘ + 0</code>）将<b>浏览器缩放调回 100%</b> 再校准与测试`;
      badgeEl.textContent = `当前 ~${zPct}% · 总 DPR ${dpr}×`;
    }
  }

  window.addEventListener("resize", () => {
    updateZoomBanner();
    const curE = Number($("cal-e-px-input")?.value || appConfig?.va_calibrated_e_px || 91);
    if (curE) updateVACalPreview(curE);
  });

  function guessDefaultDiagonalInches(physW, physH) {
    const aspect = physW / Math.max(1, physH);
    if (aspect > 2.1) return 34.0; // Ultrawide
    if (physW >= 3800) return 27.0; // 4K desktop
    if (physW >= 2800 && physW < 3600) return 14.2; // High-DPI laptop / MacBook
    if (physW >= 2500) return 27.0; // QHD desktop
    if (physW <= 1600) return 14.0;
    return 24.0;
  }

  async function autoEstimateScreenScale(showMsg = true) {
    const dpr = window.devicePixelRatio || 1;
    const browserZoom = estimateBrowserZoom();
    const selVal = $("cal-diag-select")?.value || "auto";
    updateZoomBanner();

    // 1. If "auto" and running Local Mode with real EDID physical mm dimensions -> exact EDID calc!
    if (selVal === "auto" && !isStaticMode) {
      const d = detectedDisplayInfo || (await detectCurrentDisplay(false));
      if (d && d.width_mm && d.height_mm && d.native_w && d.native_h) {
        const physPxPerMmX = d.native_w / d.width_mm;
        const physPxPerMmY = d.native_h / d.height_mm;
        const cssPxPerMm = ((physPxPerMmX + physPxPerMmY) / 2) / dpr;
        const estE = cssPxPerMm * E_TARGET_MM;
        updateVACalPreview(estE);
        if (showMsg) {
          showToast(`已按 EDID (${d.native_w}×${d.native_h}, ${d.width_mm}×${d.height_mm}mm, DPR ${dpr.toFixed(2)}×) 自动估算：E = ${estE.toFixed(1)} px`, 3600);
        }
        return estE;
      }
    }

    // 2. Browser-only / user-selected diagonal inches:
    //    screen.width/height are in OS DIPs (invariant to browser zoom), so divide DIP/mm by browserZoom!
    const osScale = dpr / browserZoom;
    const physW = Math.round(window.screen.width * osScale);
    const physH = Math.round(window.screen.height * osScale);
    let diagIn;
    if (selVal === "custom") {
      diagIn = Number($("cal-diag-custom")?.value || 27);
    } else if (selVal === "auto") {
      diagIn = guessDefaultDiagonalInches(physW, physH);
    } else {
      diagIn = Number(selVal);
    }
    if (!diagIn || diagIn < 8 || diagIn > 120) diagIn = 27.0;

    const dipPerMm = Math.hypot(window.screen.width, window.screen.height) / (diagIn * 25.4);
    const cssPxPerMm = dipPerMm / browserZoom;
    const estE = cssPxPerMm * E_TARGET_MM;
    updateVACalPreview(estE);
    if (showMsg) {
      const zoomNote = Math.abs(browserZoom - 1) > 0.06 ? `（已按 ~${Math.round(browserZoom * 100)}% 缩放补偿，仍建议按 Ctrl+0 切回 100%）` : "（浏览器 100%）";
      showToast(`已按 ${diagIn}" 屏幕估算：E = ${estE.toFixed(1)} px ${zoomNote}`, 4000);
    }
    return estE;
  }

  $("cal-diag-select").addEventListener("change", () => {
    const isCustom = $("cal-diag-select").value === "custom";
    $("cal-diag-custom").style.display = isCustom ? "inline-block" : "none";
    if (!isCustom) autoEstimateScreenScale(true);
  });
  $("btn-auto-estimate-dpi").addEventListener("click", () => autoEstimateScreenScale(true));

  $("cal-e-slider").addEventListener("input", (e) => updateVACalPreview(e.target.value));
  $("cal-e-px-input").addEventListener("input", (e) => updateVACalPreview(e.target.value));
  $("cal-e-minus").addEventListener("click", () => updateVACalPreview(Number($("cal-e-px-input").value) - 0.5));
  $("cal-e-plus").addEventListener("click", () => updateVACalPreview(Number($("cal-e-px-input").value) + 0.5));

  $("cal-card-slider").addEventListener("input", (e) => updateFromCardWidthPx(e.target.value));
  $("cal-card-px-input").addEventListener("input", (e) => updateFromCardWidthPx(e.target.value));
  $("cal-card-minus").addEventListener("click", () => updateFromCardWidthPx(Number($("cal-card-px-input").value) - 1));
  $("cal-card-plus").addEventListener("click", () => updateFromCardWidthPx(Number($("cal-card-px-input").value) + 1));

  $("btn-save-va-cal").addEventListener("click", async () => {
    const px = Number(Number($("cal-e-px-input").value).toFixed(2));
    appConfig.va_calibrated_e_px = px;
    appConfig.va_cal_user_saved = true;
    await apiPost("/api/config", { va_calibrated_e_px: px, va_cal_user_saved: true });
    showToast(`尺寸校准已保存（2.40 cm = ${px} CSS px，银行卡宽 ${(px * CARD_WIDTH_MM / E_TARGET_MM).toFixed(1)} px）`);
  });

  $("btn-check-meter").addEventListener("click", checkMeterStatus);
  $("btn-save-spotread").addEventListener("click", async () => {
    appConfig.spotread_path = $("cal-spotread-path").value.trim();
    appConfig.display_mode_flag = $("cal-display-flag").value;
    await apiPost("/api/config", {
      spotread_path: appConfig.spotread_path,
      display_mode_flag: appConfig.display_mode_flag,
    });
    await checkMeterStatus();
    showToast("spotread 配置已保存");
  });

  async function measureAmbient(lightKey) {
    const msg = $("ambient-meter-msg");
    msg.textContent = `正在调用 i1Display Pro 测量 ${lightKey} 环境照度...（请确保已扣上柔光罩）`;
    const res = await apiPost("/api/meter/read", {
      mode: "ambient",
      spotread_path: $("cal-spotread-path").value.trim(),
    });
    if (!res.ok) {
      msg.textContent = `测量失败：${res.error}`;
      showToast(res.error, 4000);
      return;
    }
    const prefix = lightKey === "Normal" ? "normal" : "low";
    $(`lux-${prefix}-input`).value = res.lux.toFixed(1);
    if (res.cct_k != null) $(`cct-${prefix}-input`).value = Math.round(res.cct_k);
    appConfig.ambient[lightKey] = {
      ...appConfig.ambient[lightKey],
      measured_lux: Number(res.lux.toFixed(1)),
      cct_k: res.cct_k,
      timestamp: new Date().toISOString(),
    };
    await apiPost("/api/config", { ambient: appConfig.ambient });
    syncLightSelectors();
    msg.textContent = `${lightKey} 测量成功：${res.lux.toFixed(1)} lux${res.cct_k ? ` · ${Math.round(res.cct_k)} K` : ""}`;
    showToast(`${lightKey} 照度已自动填入：${res.lux.toFixed(1)} lux`);
  }

  $("btn-read-lux-normal").addEventListener("click", () => measureAmbient("Normal"));
  $("btn-read-lux-low").addEventListener("click", () => measureAmbient("Low"));

  $("btn-save-ambient").addEventListener("click", async () => {
    const parseOpt = (v) => (v === "" ? null : Number(v));
    appConfig.ambient.Normal.measured_lux = parseOpt($("lux-normal-input").value);
    appConfig.ambient.Normal.cct_k = parseOpt($("cct-normal-input").value);
    appConfig.ambient.Low.measured_lux = parseOpt($("lux-low-input").value);
    appConfig.ambient.Low.cct_k = parseOpt($("cct-low-input").value);
    await apiPost("/api/config", { ambient: appConfig.ambient });
    syncLightSelectors();
    showToast("环境照度已保存，各测试页标签已更新");
  });

  function renderGrayscaleTable() {
    const tbody = $("gray-cal-tbody");
    const rows = appConfig.grayscale_calibration || [];
    const bgRow = rows.find((r) => r.gray === 255);
    const lBg = bgRow && bgRow.luminance_cdm2 != null ? Number(bgRow.luminance_cdm2) : null;
    const preset = appConfig.default_cs_curve || "srgb";

    tbody.innerHTML = rows
      .map((r, idx) => {
        const g = r.gray;
        const lum = r.luminance_cdm2;
        let weberStr = "—";
        let logCsStr = "—";
        if (lBg && lBg > 0 && lum != null && lum !== "") {
          const w = Math.max(0, (lBg - Number(lum)) / lBg);
          weberStr = w.toFixed(4);
          logCsStr = w > 1e-9 ? Math.log10(1 / w).toFixed(3) : "∞";
        } else {
          // Preview standard EOTF default curve when unmeasured
          const wEst = Math.max(0, 1.0 - evalDefaultEOTF(g / 255.0, preset));
          weberStr = `<span class="muted">${wEst.toFixed(4)}*</span>`;
          logCsStr = wEst > 1e-9 ? `<span class="muted">${Math.log10(1 / wEst).toFixed(3)}*</span>` : `<span class="muted">∞</span>`;
        }
        return `<tr>
          <td><span class="swatch" style="background:rgb(${g},${g},${g});"></span></td>
          <td><b>${g}</b></td>
          <td>${Number(r.virtual_contrast).toFixed(4)}</td>
          <td><input type="number" step="0.01" data-gray-idx="${idx}" value="${lum ?? ""}" style="width:92px;" placeholder="cd/m²" /></td>
          <td>${weberStr}</td>
          <td><b>${logCsStr}</b></td>
          <td><button class="btn btn-sm" data-measure-idx="${idx}">单测</button></td>
        </tr>`;
      })
      .join("");

    tbody.querySelectorAll("input[data-gray-idx]").forEach((inp) => {
      inp.addEventListener("change", () => {
        const i = Number(inp.dataset.grayIdx);
        const val = inp.value === "" ? null : Number(inp.value);
        appConfig.grayscale_calibration[i].luminance_cdm2 = val;
        if (appConfig.grayscale_calibration[i].gray === 255) {
          appConfig.monitor_meta = { ...(appConfig.monitor_meta || {}), white_luminance_cdm2: val };
        }
        renderGrayscaleTable();
        renderGrayscaleChart();
      });
    });

    tbody.querySelectorAll("button[data-measure-idx]").forEach((btn) => {
      btn.addEventListener("click", () => runMeterSweep([Number(btn.dataset.measureIdx)]));
    });
  }

  function renderGrayscaleChart() {
    const svg = $("gray-cal-chart");
    const rows = (appConfig.grayscale_calibration || []).filter((r) => r.luminance_cdm2 != null);
    const preset = appConfig.default_cs_curve || "srgb";
    const padL = 52, padR = 24, padT = 20, padB = 42;
    const W = 520 - padL - padR;
    const H = 300 - padT - padB;
    const xOf = (vc) => padL + vc * W;

    if (rows.length < 2) {
      // Draw default standard EOTF curve (normalized relative luminance 0..100%)
      const samples = [];
      for (let i = 0; i <= 40; i++) {
        const vc = i / 40;
        const rel = evalDefaultEOTF(1 - vc, preset);
        samples.push(`${xOf(vc).toFixed(1)},${(padT + H - rel * H).toFixed(1)}`);
      }
      svg.innerHTML = `
        <line x1="${padL}" y1="${padT}" x2="${padL}" y2="${padT + H}" stroke="#cbd5e1" />
        <line x1="${padL}" y1="${padT + H}" x2="${padL + W}" y2="${padT + H}" stroke="#cbd5e1" />
        <text x="${padL - 8}" y="${padT + 5}" text-anchor="end" font-size="11" fill="#64748b">100%</text>
        <text x="${padL - 8}" y="${padT + H}" text-anchor="end" font-size="11" fill="#64748b">0%</text>
        <text x="${padL}" y="${padT + H + 18}" text-anchor="start" font-size="11" fill="#64748b">0.0 (白 RGB 255)</text>
        <text x="${padL + W}" y="${padT + H + 18}" text-anchor="end" font-size="11" fill="#64748b">1.0 (黑 RGB 0)</text>
        <text x="${padL + W / 2}" y="292" text-anchor="middle" font-size="11.5" fill="#475569">当前启用默认曲线：${curvePresetLabel(preset)}（实测 ≥2 档后自动切为仪器标定）</text>
        <polyline fill="none" stroke="#64748b" stroke-width="2" stroke-dasharray="6 4" points="${samples.join(" ")}" />
      `;
      return;
    }
    const pts = rows
      .map((r) => ({ vc: Number(r.virtual_contrast), lum: Number(r.luminance_cdm2) }))
      .sort((a, b) => a.vc - b.vc);
    const maxLum = Math.max(...pts.map((p) => p.lum), 1);
    const yOf = (lum) => padT + H - (lum / maxLum) * H;

    const poly = pts.map((p) => `${xOf(p.vc).toFixed(1)},${yOf(p.lum).toFixed(1)}`).join(" ");
    const circles = pts
      .map((p) => `<circle cx="${xOf(p.vc).toFixed(1)}" cy="${yOf(p.lum).toFixed(1)}" r="3.5" fill="#2563eb" />`)
      .join("");

    svg.innerHTML = `
      <line x1="${padL}" y1="${padT}" x2="${padL}" y2="${padT + H}" stroke="#cbd5e1" />
      <line x1="${padL}" y1="${padT + H}" x2="${padL + W}" y2="${padT + H}" stroke="#cbd5e1" />
      <text x="${padL - 8}" y="${padT + 5}" text-anchor="end" font-size="11" fill="#64748b">${maxLum.toFixed(0)} cd/m²</text>
      <text x="${padL - 8}" y="${padT + H}" text-anchor="end" font-size="11" fill="#64748b">0</text>
      <text x="${padL}" y="${padT + H + 18}" text-anchor="start" font-size="11" fill="#64748b">0.0 (白 RGB 255)</text>
      <text x="${padL + W}" y="${padT + H + 18}" text-anchor="end" font-size="11" fill="#64748b">1.0 (黑 RGB 0)</text>
      <text x="${padL + W / 2}" y="292" text-anchor="middle" font-size="12" fill="#475569">Virtual Contrast (1 - RGB/255)</text>
      <polyline fill="none" stroke="#2563eb" stroke-width="2" points="${poly}" />
      ${circles}
    `;
  }

  async function runMeterSweep(indices) {
    const overlay = $("meter-overlay");
    const patch = $("meter-patch-box");
    const status = $("meter-overlay-text");
    sweepAbortFlag = false;
    overlay.classList.add("open");

    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
    const srPath = $("cal-spotread-path").value.trim();
    const dispFlag = $("cal-display-flag").value;

    // Initial countdown if full sweep so user can verify probe placement
    if (indices.length > 1) {
      patch.style.background = "rgb(255,255,255)";
      for (let s = 3; s >= 1; s--) {
        if (sweepAbortFlag) break;
        status.textContent = `请确认 i1Display Pro 柔光罩已拨开并紧贴中央色块，${s} 秒后开始自动连测 (${indices.length} 档)...`;
        await sleep(1000);
      }
    }

    let okCount = 0;
    for (let k = 0; k < indices.length; k++) {
      if (sweepAbortFlag) break;
      const idx = indices[k];
      const row = appConfig.grayscale_calibration[idx];
      const g = row.gray;
      patch.style.background = `rgb(${g},${g},${g})`;
      status.textContent = `[${k + 1}/${indices.length}] 正在测量 RGB ${g} (Virtual Contrast ${row.virtual_contrast})...`;
      await sleep(400); // wait for LCD pixel response settle

      const res = await apiPost("/api/meter/read", {
        mode: "emissive",
        spotread_path: srPath,
        display_mode_flag: dispFlag,
      });
      if (!res.ok) {
        status.textContent = `测量失败：${res.error}`;
        showToast(res.error, 4500);
        await sleep(1800);
        break;
      }
      row.luminance_cdm2 = Number(res.luminance_cdm2.toFixed(3));
      row.cct_k = res.cct_k;
      okCount++;
      status.textContent = `[${k + 1}/${indices.length}] RGB ${g} = ${row.luminance_cdm2} cd/m²`;
    }

    overlay.classList.remove("open");
    if (okCount > 0) {
      const row255 = (appConfig.grayscale_calibration || []).find((r) => r.gray === 255);
      if (row255 && row255.luminance_cdm2 != null) {
        appConfig.monitor_meta = {
          ...(appConfig.monitor_meta || {}),
          white_luminance_cdm2: row255.luminance_cdm2,
        };
      }
      await apiPost("/api/config", {
        grayscale_calibration: appConfig.grayscale_calibration,
        monitor_meta: appConfig.monitor_meta,
      });
      renderGrayscaleTable();
      renderGrayscaleChart();
      refreshHub();
      showToast(`已完成 ${okCount}/${indices.length} 档灰阶亮度自动测量并同步白场亮度！`);
    }
  }

  $("btn-abort-sweep").addEventListener("click", () => {
    sweepAbortFlag = true;
    $("meter-overlay-text").textContent = "正在中止（等待当前单次读数返回）...";
  });

  $("btn-auto-sweep").addEventListener("click", () => {
    const allIdx = (appConfig.grayscale_calibration || []).map((_, i) => i);
    runMeterSweep(allIdx);
  });

  $("cal-default-curve")?.addEventListener("change", async () => {
    appConfig.default_cs_curve = $("cal-default-curve").value;
    await apiPost("/api/config", { default_cs_curve: appConfig.default_cs_curve });
    renderGrayscaleTable();
    renderGrayscaleChart();
    showToast(`无校色仪默认曲线已切换为：${curvePresetLabel(appConfig.default_cs_curve)}`);
  });

  $("btn-save-gray-cal").addEventListener("click", async () => {
    const row255 = (appConfig.grayscale_calibration || []).find((r) => r.gray === 255);
    if (row255 && row255.luminance_cdm2 != null) {
      appConfig.monitor_meta = {
        ...(appConfig.monitor_meta || {}),
        white_luminance_cdm2: row255.luminance_cdm2,
      };
    }
    await apiPost("/api/config", {
      grayscale_calibration: appConfig.grayscale_calibration,
      monitor_meta: appConfig.monitor_meta,
    });
    refreshHub();
    showToast("灰阶亮度标定表与白场亮度已保存");
  });

  // ---------- TEST 1: VISUAL ACUITY (Tumbling E) ----------
  const vaState = {
    active: false,
    minScale: 0,
    maxScale: 2,
    currentScale: 1,
    correctStreak: 0,
    currentDir: 1, // 1=right, 2=down, 3=left, 4=up
    lastTimeMs: 0,
    trials: [],
    calibratedPx: 91,
    eyeDistM: 1.0,
    device: "eyes",
    light: "Normal",
  };

  const DIR_NAMES = { 1: "right", 2: "down", 3: "left", 4: "up" };
  const KEY_TO_DIR = { ArrowRight: 1, ArrowDown: 2, ArrowLeft: 3, ArrowUp: 4 };

  function renderVAStimulus() {
    const px = Math.max(0.5, vaState.currentScale * vaState.calibratedPx);
    const svg = $("va-e-svg");
    svg.setAttribute("width", px.toFixed(3));
    svg.setAttribute("height", px.toFixed(3));
    const deg = (vaState.currentDir - 1) * 90;
    svg.style.transform = `rotate(${deg}deg)`;
    const metrics = computeVisualAcuity(px, vaState.calibratedPx, 0.024, vaState.eyeDistM);
    $("va-hud-right").textContent = `连续正确 ${vaState.correctStreak}/8 · 当前范围 [${vaState.minScale.toFixed(4)}, ${vaState.maxScale.toFixed(4)}] · 试次 ${vaState.trials.length}`;
    $("va-hud-bottom").textContent = `按方向键 ↑ ↓ ← → 作答 · 当前 logMAR ≈ ${metrics.logMAR.toFixed(3)}`;
  }

  function nextVARandomDir() {
    vaState.currentDir = 1 + Math.floor(Math.random() * 4);
    renderVAStimulus();
  }

  function startVATest() {
    vaState.active = true;
    vaState.calibratedPx = Number(appConfig.va_calibrated_e_px || 91);
    vaState.eyeDistM = Number($("va-distance").value || 1.0);
    vaState.device = $("va-device").value;
    vaState.light = $("va-light").value;
    vaState.minScale = 0;
    vaState.maxScale = 2.0;
    vaState.currentScale = 1.0;
    vaState.correctStreak = 0;
    vaState.scaleMisses = 0;
    vaState.consecutiveDownSteps = 0;
    vaState.minScaleHistory = [0];
    vaState.trials = [];
    vaState.lastTimeMs = performance.now();

    if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
    $("va-hud-left").textContent = `VA · ${formatLightLabel(vaState.light, false)} · ${vaState.device} · ${vaState.eyeDistM}m`;
    $("va-stage").classList.add("open");
    enterFullscreen();
    nextVARandomDir();
  }

  async function finishVATest(aborted = false) {
    vaState.active = false;
    $("va-stage").classList.remove("open");
    exitFullscreenIfAny();
    if (aborted) {
      showToast("已中止 VA 测试（未保存）");
      return;
    }
    const finalPx = Math.max(0.5, vaState.currentScale * vaState.calibratedPx);
    const finalMetrics = computeVisualAcuity(finalPx, vaState.calibratedPx, 0.024, vaState.eyeDistM);
    const res = await apiPost("/api/recordings/save", {
      test_type: "VA",
      participant_id: appConfig.participant_id || "1",
      device: vaState.device,
      light: vaState.light,
      trials: vaState.trials,
      final_va: finalMetrics.vaDecimal,
      final_logmar: finalMetrics.logMAR,
    });
    const box = $("va-last-result");
    box.style.display = "block";
    box.innerHTML = `
      <b>VA 测试完成并已保存：</b><code>${res.filename}</code>
      <div class="result-kpi">
        <div class="kpi-item"><span class="kpi-label">logMAR（越低越好）</span><span class="kpi-val">${finalMetrics.logMAR.toFixed(3)}</span></div>
        <div class="kpi-item"><span class="kpi-label">Decimal VA</span><span class="kpi-val">${finalMetrics.vaDecimal.toFixed(3)}</span></div>
        <div class="kpi-item"><span class="kpi-label">Snellen 等效</span><span class="kpi-val">20/${Math.round(20 / finalMetrics.vaDecimal)}</span></div>
        <div class="kpi-item"><span class="kpi-label">最小可辨 E 高</span><span class="kpi-val">${finalMetrics.physicalHeightMm.toFixed(2)} mm</span></div>
        <div class="kpi-item"><span class="kpi-label">总试次</span><span class="kpi-val">${vaState.trials.length}</span></div>
      </div>`;
    showToast(`VA 保存成功：logMAR = ${finalMetrics.logMAR.toFixed(3)}`);
  }

  $("btn-va-start").addEventListener("click", startVATest);
  $("btn-va-abort").addEventListener("click", () => finishVATest(true));

  // ---------- TEST 1B: DYNAMIC VISUAL ACUITY (DVA — Motion Blur / Smearing) ----------
  const dvaState = {
    active: false,
    minScale: 0,
    maxScale: 2,
    currentScale: 1,
    correctStreak: 0,
    streakTarget: 8,
    currentDir: 1,
    lastTimeMs: 0,
    trials: [],
    calibratedPx: 91,
    eyeDistM: 1.0,
    speedDegS: 15,
    speedPxS: 990,
    posX: 0,
    moveDir: 1, // +1 left->right, -1 right->left
    rafId: null,
    lastFrameTs: 0,
    device: "eyes",
    light: "Normal",
  };

  function renderDVAStimulus() {
    const px = Math.max(0.5, dvaState.currentScale * dvaState.calibratedPx);
    const svg = $("dva-e-svg");
    svg.setAttribute("width", px.toFixed(3));
    svg.setAttribute("height", px.toFixed(3));
    const deg = (dvaState.currentDir - 1) * 90;
    svg.style.transform = `rotate(${deg}deg)`;
    const metrics = computeVisualAcuity(px, dvaState.calibratedPx, 0.024, dvaState.eyeDistM);
    $("dva-hud-right").textContent = `连续正确 ${dvaState.correctStreak}/${dvaState.streakTarget} · 速度 ${dvaState.speedDegS}°/s · 试次 ${dvaState.trials.length}`;
    $("dva-hud-bottom").textContent = `追视移动的 E 并按 ↑ ↓ ← → · 当前动态 logMAR ≈ ${metrics.logMAR.toFixed(3)}`;
  }

  function nextDVARandomDir() {
    dvaState.currentDir = 1 + Math.floor(Math.random() * 4);
    // Alternate travel direction each trial so there is no directional gaze bias
    dvaState.moveDir = Math.random() < 0.5 ? 1 : -1;
    const ap = $("dva-track-aperture");
    const w = ap ? ap.clientWidth : window.innerWidth * 0.72;
    const px = Math.max(0.5, dvaState.currentScale * dvaState.calibratedPx);
    dvaState.posX = dvaState.moveDir > 0 ? -px : w;
    renderDVAStimulus();
  }

  function dvaAnimationLoop(ts) {
    if (!dvaState.active) return;
    if (!dvaState.lastFrameTs) dvaState.lastFrameTs = ts;
    const dt = Math.min(0.05, (ts - dvaState.lastFrameTs) / 1000);
    dvaState.lastFrameTs = ts;

    const ap = $("dva-track-aperture");
    const w = ap ? ap.clientWidth : window.innerWidth * 0.72;
    const px = Math.max(0.5, dvaState.currentScale * dvaState.calibratedPx);

    dvaState.posX += dvaState.moveDir * dvaState.speedPxS * dt;
    // Constant-velocity seamless wrap-around (zero edge deceleration)
    if (dvaState.moveDir > 0 && dvaState.posX > w + px * 0.25) {
      dvaState.posX = -px;
    } else if (dvaState.moveDir < 0 && dvaState.posX < -px * 1.25) {
      dvaState.posX = w;
    }

    const carrier = $("dva-e-carrier");
    if (carrier) {
      carrier.style.transform = `translate3d(${dvaState.posX.toFixed(2)}px, -50%, 0)`;
    }
    dvaState.rafId = requestAnimationFrame(dvaAnimationLoop);
  }

  function startDVATest() {
    if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
    dvaState.active = true;
    dvaState.calibratedPx = Number(appConfig.va_calibrated_e_px || 91);
    dvaState.eyeDistM = Number($("dva-distance").value || 1.0);
    dvaState.speedDegS = Number($("dva-speed").value || 15);
    dvaState.streakTarget = Number($("dva-streak").value || 8);
    dvaState.device = $("dva-device").value;
    dvaState.light = $("dva-light").value;
    dvaState.minScale = 0;
    dvaState.maxScale = 2.0;
    dvaState.currentScale = 1.0;
    dvaState.correctStreak = 0;
    dvaState.scaleMisses = 0;
    dvaState.consecutiveDownSteps = 0;
    dvaState.minScaleHistory = [0];
    dvaState.trials = [];
    dvaState.lastTimeMs = performance.now();
    dvaState.lastFrameTs = 0;

    // Exact calibrated physical speed: v_m_s = d * (omega * pi/180), converted to CSS px/s
    const linearMPerS = dvaState.eyeDistM * (dvaState.speedDegS * Math.PI / 180.0);
    const metersPerPx = 0.024 / dvaState.calibratedPx;
    dvaState.speedPxS = linearMPerS / metersPerPx;

    $("dva-hud-left").textContent = `DVA · ${formatLightLabel(dvaState.light, false)} · ${dvaState.device} · ${dvaState.speedDegS}°/s (${(linearMPerS * 100).toFixed(1)} cm/s)`;
    $("dva-stage").classList.add("open");
    enterFullscreen();
    nextDVARandomDir();
    cancelAnimationFrame(dvaState.rafId);
    dvaState.rafId = requestAnimationFrame(dvaAnimationLoop);
  }

  async function finishDVATest(aborted = false) {
    dvaState.active = false;
    cancelAnimationFrame(dvaState.rafId);
    $("dva-stage").classList.remove("open");
    exitFullscreenIfAny();
    if (aborted) {
      showToast("已中止动态 VA 测试（未保存）");
      return;
    }
    const finalPx = Math.max(0.5, dvaState.currentScale * dvaState.calibratedPx);
    const finalMetrics = computeVisualAcuity(finalPx, dvaState.calibratedPx, 0.024, dvaState.eyeDistM);
    const res = await apiPost("/api/recordings/save", {
      test_type: "DVA",
      participant_id: appConfig.participant_id || "1",
      device: dvaState.device,
      light: dvaState.light,
      speed_deg_s: dvaState.speedDegS,
      trials: dvaState.trials,
      final_va: finalMetrics.vaDecimal,
      final_logmar: finalMetrics.logMAR,
    });

    // Compare against Static VA median for the same (light, device) if available
    let deltaHtml = `<div class="kpi-item"><span class="kpi-label">运动模糊损耗 Δ (vs 静态VA)</span><span class="kpi-val">—</span></div>`;
    const staticArr = lastSummaryData?.counts?.[dvaState.light]?.[dvaState.device]?.VA || [];
    if (staticArr.length > 0) {
      const sVals = staticArr.map((x) => x.value).filter((v) => !isNaN(v)).sort((a, b) => a - b);
      if (sVals.length) {
        const sMed = sVals[Math.floor(sVals.length / 2)];
        const delta = finalMetrics.logMAR - sMed;
        deltaHtml = `<div class="kpi-item"><span class="kpi-label">运动模糊损耗 Δ (vs 静态VA)</span><span class="kpi-val">${delta >= 0 ? "+" : ""}${delta.toFixed(3)}</span></div>`;
      }
    }

    const box = $("dva-last-result");
    box.style.display = "block";
    box.innerHTML = `
      <b>动态视敏度 (DVA) 测试完成并已保存：</b><code>${res.filename}</code>
      <div class="result-kpi">
        <div class="kpi-item"><span class="kpi-label">动态 logMAR（越低越好）</span><span class="kpi-val">${finalMetrics.logMAR.toFixed(3)}</span></div>
        <div class="kpi-item"><span class="kpi-label">等效动态视力</span><span class="kpi-val">${finalMetrics.vaDecimal.toFixed(2)}</span></div>
        ${deltaHtml}
        <div class="kpi-item"><span class="kpi-label">角速度</span><span class="kpi-val">${dvaState.speedDegS} °/s</span></div>
        <div class="kpi-item"><span class="kpi-label">总试次</span><span class="kpi-val">${dvaState.trials.length}</span></div>
      </div>`;
    showToast(`DVA 保存成功：动态 logMAR = ${finalMetrics.logMAR.toFixed(3)}`);
  }

  $("btn-dva-start").addEventListener("click", startDVATest);
  $("btn-dva-abort").addEventListener("click", () => finishDVATest(true));

  // ---------- TEST 2: CONTRAST SENSITIVITY (Pelli-Robson) ----------
  const csState = {
    active: false,
    minC: 0,
    maxC: 1.0,
    currentC: 1.0,
    floorStrikes: 0,
    firstLetter: "A",
    secondLetter: "B",
    typed: "",
    confirmMode: true,
    lastTimeMs: 0,
    trials: [],
    device: "eyes",
    light: "Normal",
  };

  function generateCSLetters() {
    const a = String.fromCharCode(65 + Math.floor(Math.random() * 26));
    let b = a;
    while (b === a) {
      b = String.fromCharCode(65 + Math.floor(Math.random() * 26));
    }
    csState.firstLetter = a;
    csState.secondLetter = b;
    csState.typed = "";
    renderCSStimulus();
  }

  function renderCSStimulus() {
    const el = $("cs-letters");
    // Scale letter height relative to calibrated 2.4 cm E -> ~4.9 cm standard Pelli-Robson height
    const calPx = Number(appConfig.va_calibrated_e_px || 91);
    const fontPx = Math.round(calPx * (4.9 / 2.4));
    el.style.fontSize = `${fontPx}px`;
    const g = Math.max(0, Math.min(255, Math.round(255 * (1 - csState.currentC))));
    el.style.color = `rgb(${g},${g},${g})`;
    el.textContent = `${csState.firstLetter} ${csState.secondLetter}`;

    $("cs-input-echo").textContent = `${csState.typed[0] || "_"} ${csState.typed[1] || "_"}`;
    $("cs-hud-right").textContent = `对比度 ${csState.currentC.toFixed(4)} (RGB ${g}) · 试次 ${csState.trials.length}`;
    $("cs-hud-hint").textContent = csState.confirmMode
      ? "输入 2 个字母后按 Enter / Space 提交（Backspace 修改）；若看不清，直接按 Space 跳过进入下一级"
      : "即时模式：敲满 2 个字母立即提交；若看不清，直接按 Space 跳过进入下一级";
  }

  function startCSTest() {
    if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
    csState.active = true;
    csState.minC = 0;
    csState.maxC = 1.0;
    csState.currentC = 1.0;
    csState.floorStrikes = 0;
    csState.trials = [];
    csState.typed = "";
    csState.device = $("cs-device").value;
    csState.light = $("cs-light").value;
    csState.confirmMode = $("cs-confirm-mode").value === "confirm";
    csState.lastTimeMs = performance.now();

    $("cs-hud-left").textContent = `CS · ${formatLightLabel(csState.light, false)} · ${csState.device} · 1.00m`;
    $("cs-stage").classList.add("open");
    enterFullscreen();
    generateCSLetters();
  }

  function submitCSTrial(forcedSkip = false) {
    const now = performance.now();
    const interval = (now - csState.lastTimeMs) / 1000;
    csState.lastTimeMs = now;

    const correctLetters = csState.firstLetter + csState.secondLetter;
    const pressedLetters = forcedSkip
      ? (csState.typed.length > 0 ? `${csState.typed}-` : "SKIP")
      : csState.typed;
    const isCorrect = !forcedSkip && pressedLetters === correctLetters;

    csState.trials.push({
      timestamp: nowTimestamp24h(),
      interval,
      virtualContrast: csState.currentC,
      minContrast: csState.minC,
      maxContrast: csState.maxC,
      correctLetters,
      pressedLetters,
      isCorrect,
    });

    // Special floor check: if user cannot read even pure black (contrast == 1.0) twice, floor at logCS = 0
    if (!isCorrect && csState.currentC >= 0.9999) {
      csState.floorStrikes++;
      if (csState.floorStrikes >= 2) {
        finishCSTest(false, true);
        return;
      }
      generateCSLetters();
      return;
    }

    if (isCorrect) {
      csState.maxC = csState.currentC;
    } else {
      csState.minC = csState.currentC;
    }

    if (Math.abs(csState.maxC - csState.minC) < 0.0005) {
      csState.currentC = (csState.maxC + csState.minC) / 2;
      finishCSTest(false, false);
    } else {
      csState.currentC = (csState.maxC + csState.minC) / 2;
      generateCSLetters();
    }
  }

  async function finishCSTest(aborted = false, floored = false) {
    csState.active = false;
    $("cs-stage").classList.remove("open");
    exitFullscreenIfAny();
    if (aborted) {
      showToast("已中止 CS 测试（未保存）");
      return;
    }

    const res = await apiPost("/api/recordings/save", {
      test_type: "CS",
      participant_id: appConfig.participant_id || "1",
      device: csState.device,
      light: csState.light,
      trials: csState.trials,
      final_virtual_contrast: floored ? 1.0 : csState.currentC,
      floored,
    });

    const s = res.summary || {};
    const srcLabel = s.source === "measured" ? "物理标定 logCS（实测）" : `估算 logCS（${s.curve_label || curvePresetLabel(appConfig.default_cs_curve)}）`;
    const logCsText = s.logCS != null ? s.logCS.toFixed(3) : "—";
    const weberText = s.weber_contrast != null ? s.weber_contrast.toFixed(4) : "—";
    const virtLogCs = csState.currentC > 0 ? Math.log10(1 / csState.currentC).toFixed(3) : "0.000";

    const box = $("cs-last-result");
    box.style.display = "block";
    box.innerHTML = `
      <b>CS 测试完成并已保存：</b><code>${res.filename}</code>
      <div class="result-kpi">
        <div class="kpi-item"><span class="kpi-label">${srcLabel}</span><span class="kpi-val">${logCsText}</span></div>
        <div class="kpi-item"><span class="kpi-label">Weber Contrast</span><span class="kpi-val">${weberText}</span></div>
        <div class="kpi-item"><span class="kpi-label">Virtual Contrast</span><span class="kpi-val">${(floored ? 1.0 : csState.currentC).toFixed(4)}</span></div>
        <div class="kpi-item"><span class="kpi-label">线性 Virtual logCS</span><span class="kpi-val">${virtLogCs}</span></div>
        <div class="kpi-item"><span class="kpi-label">总试次</span><span class="kpi-val">${csState.trials.length}</span></div>
      </div>`;
    showToast(`CS 保存成功：logCS = ${logCsText}`);
  }

  $("btn-cs-start").addEventListener("click", startCSTest);
  $("btn-cs-abort").addEventListener("click", () => finishCSTest(true));

  // ---------- Global Keyboard Handler for VA & CS ----------
  window.addEventListener("keydown", (e) => {
    if (vaState.active) {
      if (e.key === "Escape") {
        e.preventDefault();
        finishVATest(true);
        return;
      }
      const pressedDir = KEY_TO_DIR[e.key];
      if (!pressedDir) return;
      e.preventDefault();

      const now = performance.now();
      const interval = (now - vaState.lastTimeMs) / 1000;
      vaState.lastTimeMs = now;

      const px = Math.max(0.5, vaState.currentScale * vaState.calibratedPx);
      const metrics = computeVisualAcuity(px, vaState.calibratedPx, 0.024, vaState.eyeDistM);
      const isCorrect = pressedDir === vaState.currentDir;

      // Exact 8-down 1-up bisection with Early-Lapse Protection & Boundary Unstick
      // (Preserves 100% identical psychometric threshold when no early finger-slip occurs)
      let shouldAdjust = false;
      let lapseHint = "";
      if (isCorrect) {
        vaState.correctStreak++;
        if (vaState.correctStreak >= 8) {
          vaState.maxScale = vaState.currentScale;
          vaState.correctStreak = 0;
          vaState.scaleMisses = 0;
          vaState.consecutiveDownSteps = (vaState.consecutiveDownSteps || 0) + 1;
          // If 2 consecutive 8-right shrink levels (16 straight correct, p_guess = 2.3e-10) push against a non-zero minScale,
          // that minScale was an accidental slip -> relax back to previous minScale cleanly!
          if (vaState.minScale > 0 && vaState.consecutiveDownSteps >= 2) {
            const hist = vaState.minScaleHistory || [0];
            vaState.minScale = hist.length > 1 ? hist.pop() : vaState.minScale * 0.5;
            vaState.consecutiveDownSteps = 0;
            lapseHint = " · 已自动回退早期误触下界";
          }
          shouldAdjust = true;
        }
      } else {
        vaState.correctStreak = 0;
        vaState.consecutiveDownSteps = 0;
        vaState.scaleMisses = (vaState.scaleMisses || 0) + 1;
        // Early-lapse guard: on large optotypes (>0.35, >8.4mm) or very first miss (minScale===0),
        // require 2 misses at this same scale before locking minScale upward.
        const isEarlyGuard = (vaState.currentScale > 0.35 || vaState.minScale === 0) && vaState.scaleMisses < 2;
        if (isEarlyGuard) {
          lapseHint = " · 早期单次误按不锁死下界，同字号复核";
        } else {
          vaState.minScaleHistory = vaState.minScaleHistory || [0];
          vaState.minScaleHistory.push(vaState.minScale);
          vaState.minScale = vaState.currentScale;
          vaState.scaleMisses = 0;
          shouldAdjust = true;
        }
      }

      vaState.trials.push({
        timestamp: nowTimestamp24h(),
        interval,
        scale: vaState.currentScale,
        minScale: vaState.minScale,
        maxScale: vaState.maxScale,
        widthPx: px,
        heightPx: px,
        correctButton: DIR_NAMES[vaState.currentDir],
        pressedButton: DIR_NAMES[pressedDir],
        isCorrect,
        va: metrics.vaDecimal,
        logMAR: metrics.logMAR,
      });

      if (shouldAdjust) {
        vaState.currentScale = (vaState.minScale + vaState.maxScale) / 2;
        if (Math.abs(vaState.maxScale - vaState.minScale) < 0.0005) {
          finishVATest(false);
          return;
        }
      }
      nextVARandomDir();
      if (lapseHint) $("va-hud-bottom").textContent += lapseHint;
      return;
    }

    if (dvaState.active) {
      if (e.key === "Escape") {
        e.preventDefault();
        finishDVATest(true);
        return;
      }
      const pressedDir = KEY_TO_DIR[e.key];
      if (!pressedDir) return;
      e.preventDefault();

      const now = performance.now();
      const interval = (now - dvaState.lastTimeMs) / 1000;
      dvaState.lastTimeMs = now;

      const px = Math.max(0.5, dvaState.currentScale * dvaState.calibratedPx);
      const metrics = computeVisualAcuity(px, dvaState.calibratedPx, 0.024, dvaState.eyeDistM);
      const isCorrect = pressedDir === dvaState.currentDir;

      let shouldAdjust = false;
      let lapseHint = "";
      if (isCorrect) {
        dvaState.correctStreak++;
        if (dvaState.correctStreak >= dvaState.streakTarget) {
          dvaState.maxScale = dvaState.currentScale;
          dvaState.correctStreak = 0;
          dvaState.scaleMisses = 0;
          dvaState.consecutiveDownSteps = (dvaState.consecutiveDownSteps || 0) + 1;
          if (dvaState.minScale > 0 && dvaState.consecutiveDownSteps >= 2) {
            const hist = dvaState.minScaleHistory || [0];
            dvaState.minScale = hist.length > 1 ? hist.pop() : dvaState.minScale * 0.5;
            dvaState.consecutiveDownSteps = 0;
            lapseHint = " · 已自动回退早期误触下界";
          }
          shouldAdjust = true;
        }
      } else {
        dvaState.correctStreak = 0;
        dvaState.consecutiveDownSteps = 0;
        dvaState.scaleMisses = (dvaState.scaleMisses || 0) + 1;
        const isEarlyGuard = (dvaState.currentScale > 0.35 || dvaState.minScale === 0) && dvaState.scaleMisses < 2;
        if (isEarlyGuard) {
          lapseHint = " · 早期单次误按不锁死下界，同字号复核";
        } else {
          dvaState.minScaleHistory = dvaState.minScaleHistory || [0];
          dvaState.minScaleHistory.push(dvaState.minScale);
          dvaState.minScale = dvaState.currentScale;
          dvaState.scaleMisses = 0;
          shouldAdjust = true;
        }
      }

      dvaState.trials.push({
        timestamp: nowTimestamp24h(),
        interval,
        scale: dvaState.currentScale,
        minScale: dvaState.minScale,
        maxScale: dvaState.maxScale,
        widthPx: px,
        heightPx: px,
        correctButton: DIR_NAMES[dvaState.currentDir],
        pressedButton: DIR_NAMES[pressedDir],
        isCorrect,
        va: metrics.vaDecimal,
        logMAR: metrics.logMAR,
      });

      if (shouldAdjust) {
        dvaState.currentScale = (dvaState.minScale + dvaState.maxScale) / 2;
        if (Math.abs(dvaState.maxScale - dvaState.minScale) < 0.0005) {
          finishDVATest(false);
          return;
        }
      }
      nextDVARandomDir();
      if (lapseHint) $("dva-hud-bottom").textContent += lapseHint;
      return;
    }

    if (csState.active) {
      if (e.key === "Escape") {
        e.preventDefault();
        finishCSTest(true);
        return;
      }
      if (e.key === "Backspace") {
        e.preventDefault();
        csState.typed = csState.typed.slice(0, -1);
        renderCSStimulus();
        return;
      }
      if (e.key === " ") {
        e.preventDefault();
        if (csState.confirmMode && csState.typed.length === 2) {
          submitCSTrial(false);
        } else if (csState.typed.length < 2) {
          // User cannot distinguish the letters -> Space skips and counts as incorrect, advancing bisection
          submitCSTrial(true);
        }
        return;
      }
      if (e.key === "Enter") {
        e.preventDefault();
        if (csState.confirmMode && csState.typed.length === 2) {
          submitCSTrial(false);
        }
        return;
      }
      if (/^[a-zA-Z]$/.test(e.key)) {
        e.preventDefault();
        if (csState.typed.length < 2) {
          csState.typed += e.key.toUpperCase();
          renderCSStimulus();
          if (!csState.confirmMode && csState.typed.length === 2) {
            submitCSTrial();
          }
        }
      }
    }
  });

  // ---------- TEST 3: COLOR VISION (FM-100) ----------
  const cvState = {
    active: false,
    rows: [[], [], [], []], // each row: array of 22 cap indices (1..88)
    startMs: 0,
    timerId: null,
    selected: null, // { rowIdx, posIdx } for click-to-swap
    dragSrc: null,  // { rowIdx, posIdx }
    device: "eyes",
    light: "Normal",
  };

  function shuffleMiddle(arr) {
    const out = arr.slice();
    for (let i = 1; i < out.length - 1; i++) {
      const j = i + Math.floor(Math.random() * (out.length - 1 - i));
      [out[i], out[j]] = [out[j], out[i]];
    }
    return out;
  }

  function computeRowError(row) {
    // Exact formula matching GridGenerator.cs ComputeErrorScore (lines 289-314)
    let err = 0;
    for (let i = 1; i < row.length - 1; i++) {
      err += Math.abs(row[i] - row[i - 1]) + Math.abs(row[i] - row[i + 1]) - 2;
    }
    return err;
  }

  function renderCVGrid() {
    const container = $("cv-rows-container");
    const rowLabels = [
      "第 1 行 (红 → 黄 · Caps 1–22)",
      "第 2 行 (黄 → 绿 · Caps 23–44)",
      "第 3 行 (绿 → 蓝 · Caps 45–66)",
      "第 4 行 (蓝 → 紫红 · Caps 67–88)",
    ];

    container.innerHTML = "";
    cvState.rows.forEach((row, rowIdx) => {
      const wrap = document.createElement("div");
      wrap.className = "cv-row-wrap";

      const label = document.createElement("div");
      label.className = "cv-row-label";
      label.textContent = rowLabels[rowIdx];
      wrap.appendChild(label);

      const rowEl = document.createElement("div");
      rowEl.className = "cv-row";

      row.forEach((capId, posIdx) => {
        const isLocked = posIdx === 0 || posIdx === row.length - 1;
        const cap = document.createElement("div");
        cap.className = "cv-cap" + (isLocked ? " locked" : "");
        cap.style.backgroundColor = fmColors[String(capId)];

        if (cvState.selected && cvState.selected.rowIdx === rowIdx && cvState.selected.posIdx === posIdx) {
          cap.classList.add("selected");
        }

        if (!isLocked) {
          cap.draggable = true;
          cap.addEventListener("dragstart", (e) => {
            cvState.dragSrc = { rowIdx, posIdx };
            e.dataTransfer.effectAllowed = "move";
            e.dataTransfer.setData("text/plain", `${rowIdx}:${posIdx}`);
          });
          cap.addEventListener("dragover", (e) => {
            if (cvState.dragSrc && cvState.dragSrc.rowIdx === rowIdx) {
              e.preventDefault();
              cap.classList.add("drag-over");
            }
          });
          cap.addEventListener("dragleave", () => cap.classList.remove("drag-over"));
          cap.addEventListener("drop", (e) => {
            e.preventDefault();
            cap.classList.remove("drag-over");
            if (!cvState.dragSrc || cvState.dragSrc.rowIdx !== rowIdx) return;
            const from = cvState.dragSrc.posIdx;
            const to = posIdx;
            if (from !== to) {
              const r = cvState.rows[rowIdx];
              const [moved] = r.splice(from, 1);
              r.splice(to, 0, moved);
              cvState.selected = null;
              renderCVGrid();
            }
            cvState.dragSrc = null;
          });
          cap.addEventListener("click", () => {
            if (!cvState.selected) {
              cvState.selected = { rowIdx, posIdx };
              renderCVGrid();
            } else if (cvState.selected.rowIdx === rowIdx && cvState.selected.posIdx === posIdx) {
              cvState.selected = null;
              renderCVGrid();
            } else if (cvState.selected.rowIdx === rowIdx) {
              const r = cvState.rows[rowIdx];
              const a = cvState.selected.posIdx;
              const b = posIdx;
              [r[a], r[b]] = [r[b], r[a]];
              cvState.selected = null;
              renderCVGrid();
            } else {
              cvState.selected = { rowIdx, posIdx };
              renderCVGrid();
            }
          });
        }

        rowEl.appendChild(cap);
      });

      wrap.appendChild(rowEl);
      container.appendChild(wrap);
    });
  }

  function startCVTest() {
    if (!fmColors) {
      showToast("色表尚未加载完成");
      return;
    }
    cvState.active = true;
    cvState.device = $("cv-device").value;
    cvState.light = $("cv-light").value;
    cvState.selected = null;
    cvState.rows = [0, 1, 2, 3].map((r) => {
      const base = [];
      for (let i = 1; i <= 22; i++) base.push(r * 22 + i);
      return shuffleMiddle(base);
    });
    cvState.startMs = performance.now();

    $("cv-stage-meta").textContent = `FM-100 色觉排序 · ${formatLightLabel(cvState.light, false)} · ${cvState.device} · 观距 50 cm`;
    const stage = $("cv-stage");
    stage.style.display = "flex";
    stage.classList.add("fullscreen-cv");
    enterFullscreen();
    renderCVGrid();

    clearInterval(cvState.timerId);
    cvState.timerId = setInterval(() => {
      const sec = Math.floor((performance.now() - cvState.startMs) / 1000);
      const m = String(Math.floor(sec / 60)).padStart(2, "0");
      const s = String(sec % 60).padStart(2, "0");
      $("cv-timer").textContent = `${m}:${s}`;
    }, 500);
  }

  function closeCVStage() {
    cvState.active = false;
    clearInterval(cvState.timerId);
    const stage = $("cv-stage");
    stage.style.display = "none";
    stage.classList.remove("fullscreen-cv");
    exitFullscreenIfAny();
  }

  async function submitCVTest() {
    const durationSec = (performance.now() - cvState.startMs) / 1000;
    const rowErrors = cvState.rows.map(computeRowError);
    const totalError = rowErrors.reduce((a, b) => a + b, 0);
    closeCVStage();

    const res = await apiPost("/api/recordings/save", {
      test_type: "CV",
      participant_id: appConfig.participant_id || "1",
      device: cvState.device,
      light: cvState.light,
      rows: cvState.rows,
      row_errors: rowErrors,
      errorScore: totalError,
      test_time: durationSec,
    });

    const box = $("cv-last-result");
    box.style.display = "block";
    box.innerHTML = `
      <b>CV (FM-100) 测试完成并已保存：</b><code>${res.filename}</code>
      <div class="result-kpi">
        <div class="kpi-item"><span class="kpi-label">总误差分 TES（越低越好）</span><span class="kpi-val">${totalError}</span></div>
        <div class="kpi-item"><span class="kpi-label">第 1–4 行分项误差</span><span class="kpi-val" style="font-size:16px;">${rowErrors.join(" / ")}</span></div>
        <div class="kpi-item"><span class="kpi-label">完成耗时</span><span class="kpi-val">${durationSec.toFixed(1)} s</span></div>
      </div>`;
    showToast(`CV 保存成功：TES = ${totalError}`);
  }

  $("btn-cv-start").addEventListener("click", startCVTest);
  $("btn-cv-cancel").addEventListener("click", () => {
    if (confirm("确认取消当前色觉排序？进度将不会保存。")) closeCVStage();
  });
  $("btn-cv-submit").addEventListener("click", submitCVTest);

  // ---------- Boot ----------
  async function init() {
    await detectRuntimeMode();
    const [cfgRes, colRes] = await Promise.all([apiGet("/api/config"), apiGet("/api/colors"), checkMeterStatus()]);
    if (cfgRes.ok) appConfig = cfgRes.config;
    if (colRes.ok) fmColors = colRes.colors;
    await refreshHub();
    if (!isStaticMode) {
      detectCurrentDisplay(false);
    } else {
      const hint = $("detected-display-hint");
      if (hint) {
        const w = Math.round(window.screen.width * (window.devicePixelRatio || 1));
        const h = Math.round(window.screen.height * (window.devicePixelRatio || 1));
        hint.textContent = `当前浏览器屏幕物理分辨率约 ${w}×${h}（在线静态版请手工填写显示器型号）`;
      }
      if (!appConfig?.va_cal_user_saved) {
        const est = await autoEstimateScreenScale(false);
        if (est && appConfig) {
          appConfig.va_calibrated_e_px = Number(est.toFixed(1));
        }
      }
    }
  }

  init();
})();
