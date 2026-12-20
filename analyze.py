#!/usr/bin/env python3
"""Spark-style Bottleneck Analyzer & Run Comparator for GameNative Benchmarks."""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import statistics
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import lib_adb as adb

ROOT = Path(__file__).resolve().parent
TP_BIN = ROOT / "bin" / "trace_processor_shell"


def run_tp_query(trace_path: Path, sql: str) -> List[Dict[str, str]]:
    if not TP_BIN.exists() or not trace_path.exists():
        return []
    proc = subprocess.run(
        [str(TP_BIN), "query", "--quiet", "--no-agent", "--format", "csv", str(trace_path), sql],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=60,
    )
    if proc.returncode != 0:
        return []
    text = proc.stdout.decode("utf-8", errors="replace").strip()
    if not text:
        return []
    reader = csv.DictReader(io.StringIO(text))
    return list(reader)


def percentile(values: List[float], p: float) -> Optional[float]:
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * (p / 100.0)
    f = int(k)
    c = min(f + 1, len(s) - 1)
    if f == c:
        return s[f]
    return s[f] + (s[c] - s[f]) * (k - f)


def parse_perfetto(run_dir: Path) -> Dict[str, Any]:
    trace = run_dir / "trace.pftrace"
    if not trace.exists():
        return {"available": False}
    if not TP_BIN.exists():
        return {"available": False, "error": f"Missing {TP_BIN}"}

    bounds = run_tp_query(
        trace,
        "SELECT (end_ts - start_ts) / 1e6 AS dur_ms FROM trace_bounds;",
    )
    dur_ms = float(bounds[0]["dur_ms"]) if bounds and bounds[0].get("dur_ms") else 0.0

    # Top threads by CPU time + Pixel 10 cluster split (LITTLE=0,1; MID=2..6; PRIME=7)
    top_threads_sql = """
    SELECT
      COALESCE(p.name, '<unknown>') AS proc_name,
      COALESCE(t.name, '<unnamed>') AS thread_name,
      t.tid AS tid,
      ROUND(SUM(s.dur) / 1e6, 2) AS cpu_ms,
      ROUND(SUM(CASE WHEN s.cpu IN (0, 1) THEN s.dur ELSE 0 END) * 100.0 / SUM(s.dur), 1) AS little_pct,
      ROUND(SUM(CASE WHEN s.cpu IN (2, 3, 4, 5, 6) THEN s.dur ELSE 0 END) * 100.0 / SUM(s.dur), 1) AS mid_pct,
      ROUND(SUM(CASE WHEN s.cpu = 7 THEN s.dur ELSE 0 END) * 100.0 / SUM(s.dur), 1) AS prime_pct
    FROM sched_slice s
    JOIN thread t USING (utid)
    LEFT JOIN process p USING (upid)
    WHERE t.utid != 0
    GROUP BY t.utid
    ORDER BY SUM(s.dur) DESC
    LIMIT 20;
    """
    top_threads_raw = run_tp_query(trace, top_threads_sql)
    top_threads = []
    for row in top_threads_raw:
        cpu_ms = float(row.get("cpu_ms") or 0)
        top_threads.append(
            {
                "proc": row.get("proc_name", ""),
                "thread": row.get("thread_name", ""),
                "tid": int(row["tid"]) if (row.get("tid") or "").isdigit() else 0,
                "cpu_ms": cpu_ms,
                "wall_pct": round((cpu_ms / dur_ms) * 100.0, 1) if dur_ms > 0 else 0.0,
                "little_pct": float(row.get("little_pct") or 0),
                "mid_pct": float(row.get("mid_pct") or 0),
                "prime_pct": float(row.get("prime_pct") or 0),
            }
        )

    # Thread state breakdown (Running / Runnable / Uninterruptible / Sleeping) for top 10 threads
    thread_states_sql = """
    WITH top_utids AS (
      SELECT utid FROM sched_slice WHERE utid != 0 GROUP BY utid ORDER BY SUM(dur) DESC LIMIT 10
    )
    SELECT
      COALESCE(p.name, '<unknown>') AS proc_name,
      COALESCE(t.name, '<unnamed>') AS thread_name,
      t.tid AS tid,
      ROUND(SUM(CASE WHEN ts.state = 'Running' THEN ts.dur ELSE 0 END) / 1e6, 1) AS run_ms,
      ROUND(SUM(CASE WHEN ts.state IN ('R', 'R+') THEN ts.dur ELSE 0 END) / 1e6, 1) AS runnable_ms,
      ROUND(SUM(CASE WHEN ts.state = 'D' THEN ts.dur ELSE 0 END) / 1e6, 1) AS unint_ms,
      ROUND(SUM(CASE WHEN ts.state = 'S' THEN ts.dur ELSE 0 END) / 1e6, 1) AS sleep_ms
    FROM thread_state ts
    JOIN top_utids u USING (utid)
    JOIN thread t USING (utid)
    LEFT JOIN process p USING (upid)
    GROUP BY ts.utid
    ORDER BY run_ms DESC;
    """
    thread_states = run_tp_query(trace, thread_states_sql)

    # CPU cluster frequency summary
    cpufreq_sql = """
    SELECT
      CASE
        WHEN cct.cpu IN (0, 1) THEN 'LITTLE (0-1)'
        WHEN cct.cpu IN (2, 3, 4, 5, 6) THEN 'MID (2-6)'
        ELSE 'PRIME (7)'
      END AS cluster,
      ROUND(MIN(c.value) / 1000.0, 0) AS min_mhz,
      ROUND(AVG(c.value) / 1000.0, 0) AS avg_mhz,
      ROUND(MAX(c.value) / 1000.0, 0) AS max_mhz
    FROM counter c
    JOIN cpu_counter_track cct ON c.track_id = cct.id
    WHERE cct.name = 'cpufreq' AND c.value > 0
    GROUP BY cluster;
    """
    cpufreqs = run_tp_query(trace, cpufreq_sql)

    # GPU frequency & memory counters (if emitted by PowerVR / Android)
    gpu_sql = """
    SELECT
      ct.name AS track_name,
      ROUND(MIN(c.value), 1) AS min_val,
      ROUND(AVG(c.value), 1) AS avg_val,
      ROUND(MAX(c.value), 1) AS max_val,
      COUNT(*) AS samples
    FROM counter c
    JOIN counter_track ct ON c.track_id = ct.id
    WHERE LOWER(ct.name) LIKE '%gpu%'
    GROUP BY ct.name
    LIMIT 15;
    """
    gpu_counters = run_tp_query(trace, gpu_sql)

    # SurfaceFlinger Actual Frame Timeline jank breakdown for GameNative
    frame_tl_sql = """
    SELECT
      p.name AS proc_name,
      COALESCE(a.jank_type, 'None') AS jank_type,
      COUNT(*) AS frames,
      ROUND(AVG(a.dur) / 1e6, 2) AS avg_dur_ms,
      ROUND(MAX(a.dur) / 1e6, 2) AS max_dur_ms
    FROM actual_frame_timeline_slice a
    JOIN process p USING (upid)
    WHERE p.name LIKE '%gamenative%'
    GROUP BY p.name, a.jank_type
    ORDER BY frames DESC;
    """
    frame_timeline = run_tp_query(trace, frame_tl_sql)

    return {
        "available": True,
        "duration_ms": round(dur_ms, 1),
        "top_threads": top_threads,
        "thread_states": thread_states,
        "cpu_cluster_freqs": cpufreqs,
        "gpu_counters": gpu_counters,
        "frame_timeline": frame_timeline,
    }


def parse_powercontrol(run_dir: Path, run_meta: Dict[str, Any]) -> Dict[str, Any]:
    path = run_dir / "powercontrol_metrics.jsonl"
    if not path.exists():
        return {"available": False}

    cap = run_meta.get("capture", {})
    start_ms = cap.get("capture_start_ts", 0) * 1000.0
    end_ms = cap.get("capture_end_ts", 0) * 1000.0

    all_rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            all_rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue

    if not all_rows:
        return {"available": False}

    # Filter to capture window if timestamps overlap; otherwise mark stale
    window_rows = [
        r for r in all_rows if start_ms <= r.get("timestampMs", 0) <= end_ms + 2000
    ]
    used_window = bool(window_rows)
    if not used_window and start_ms > 0:
        return {
            "available": False,
            "stale": True,
            "note": "No PowerControl telemetry recorded during this capture window (game likely did not enter XServer).",
        }
    rows = window_rows if used_window else all_rows

    nonzero = [r for r in rows if (r.get("fps") or 0) > 0 and (r.get("totalFrameCount") or 0) > 0]
    fps_vals = [float(r["fps"]) for r in nonzero]
    p50_vals = [float(r["frameTimeP50Ms"]) for r in nonzero if (r.get("frameTimeP50Ms") or 0) > 0]
    p95_vals = [float(r["frameTimeP95Ms"]) for r in nonzero if (r.get("frameTimeP95Ms") or 0) > 0]
    max_vals = [float(r["frameTimeMaxMs"]) for r in nonzero if (r.get("frameTimeMaxMs") or 0) > 0]
    cpu_vals = [float(r["cpuUsagePercent"]) for r in rows if r.get("cpuUsagePercent") is not None]
    total_frames = sum(int(r.get("totalFrameCount") or 0) for r in nonzero)
    slow_frames = sum(int(r.get("slowFrameCount") or 0) for r in nonzero)

    return {
        "available": True,
        "used_capture_window": used_window,
        "total_samples": len(rows),
        "active_fps_samples": len(nonzero),
        "avg_fps": round(statistics.mean(fps_vals), 2) if fps_vals else 0.0,
        "median_fps": round(statistics.median(fps_vals), 2) if fps_vals else 0.0,
        "p5_low_fps": round(percentile(fps_vals, 5) or 0.0, 2) if fps_vals else 0.0,
        "p1_low_fps": round(percentile(fps_vals, 1) or 0.0, 2) if fps_vals else 0.0,
        "ft_p50_ms": round(statistics.median(p50_vals), 2) if p50_vals else None,
        "ft_p95_ms": round(statistics.median(p95_vals), 2) if p95_vals else None,
        "ft_max_ms": round(max(max_vals), 2) if max_vals else None,
        "total_frames": total_frames,
        "slow_frames": slow_frames,
        "slow_frame_pct": round(slow_frames / total_frames * 100.0, 2) if total_frames > 0 else 0.0,
        "avg_cpu_pct": round(statistics.mean(cpu_vals), 1) if cpu_vals else None,
    }


def parse_surfaceflinger(run_dir: Path) -> Dict[str, Any]:
    result: Dict[str, Any] = {"available": False}

    # 1. Deduplicated SurfaceFlinger --latency frames
    lat_path = run_dir / "sf_latency_samples.json"
    if lat_path.exists():
        try:
            samples = json.loads(lat_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            samples = []
        vsyncs = sorted({f[1] for s in samples for f in s.get("frames", []) if len(f) == 3})
        if len(vsyncs) >= 2:
            deltas_ms = [
                (vsyncs[i] - vsyncs[i - 1]) / 1e6
                for i in range(1, len(vsyncs))
                if 1.0 <= (vsyncs[i] - vsyncs[i - 1]) / 1e6 <= 2000.0
            ]
            if deltas_ms:
                mean_ms = statistics.mean(deltas_ms)
                p99_ms = percentile(deltas_ms, 99) or mean_ms
                result["available"] = True
                result["latency_frames"] = len(deltas_ms)
                result["sf_avg_fps"] = round(1000.0 / mean_ms, 2)
                result["sf_ft_p50_ms"] = round(statistics.median(deltas_ms), 2)
                result["sf_ft_p95_ms"] = round(percentile(deltas_ms, 95) or 0.0, 2)
                result["sf_ft_p99_ms"] = round(p99_ms, 2)
                result["sf_1pct_low_fps"] = round(1000.0 / p99_ms, 2) if p99_ms > 0 else 0.0

    # 2. SurfaceFlinger --timestats summary (global + GameNative layer)
    ts_path = run_dir / "surfaceflinger_timestats.txt"
    if ts_path.exists():
        txt = ts_path.read_text(encoding="utf-8", errors="replace")
        m_tot = re.search(r"totalFrames\s*=\s*(\d+)", txt)
        m_miss = re.search(r"missedFrames\s*=\s*(\d+)", txt)
        m_avg = re.search(r"averageFrameDuration\s*=\s*([0-9.]+)\s*ms", txt)
        if m_tot:
            result["available"] = True
            result["timestats_total_frames"] = int(m_tot.group(1))
        if m_miss:
            result["timestats_missed_frames"] = int(m_miss.group(1))
        if m_avg:
            result["timestats_avg_frame_dur_ms"] = float(m_avg.group(1))

        # Look for GameNative layer block in timestats
        gn_blocks = re.findall(
            r"(layerName\s*=\s*[^\n]*gamenative[^\n]*\n(?:(?!layerName\s*=).*\n){0,25})",
            txt,
            re.IGNORECASE,
        )
        if gn_blocks:
            best = max(gn_blocks, key=len)
            m_fps = re.search(r"averageFPS\s*=\s*([0-9.]+)", best)
            m_lf = re.search(r"totalFrames\s*=\s*(\d+)", best)
            m_ld = re.search(r"lateAcquireFrames\s*=\s*(\d+)", best)
            m_name = re.search(r"layerName\s*=\s*(.+)", best)
            result["gn_layer_timestats"] = {
                "layer": m_name.group(1).strip() if m_name else "",
                "average_fps": float(m_fps.group(1)) if m_fps else None,
                "total_frames": int(m_lf.group(1)) if m_lf else None,
                "late_acquire_frames": int(m_ld.group(1)) if m_ld else None,
            }
    return result


def parse_thermals(run_dir: Path) -> Dict[str, Any]:
    path = run_dir / "telemetry_samples.json"
    if not path.exists():
        return {"available": False}
    samples = json.loads(path.read_text(encoding="utf-8"))
    statuses = []
    temp_series: Dict[str, List[float]] = {}
    batt_levels = []
    freq_series: Dict[str, List[int]] = {}
    for s in samples:
        th = s.get("thermals") or {}
        if th.get("thermal_status") is not None:
            statuses.append(th["thermal_status"])
        if th.get("battery_level") is not None:
            batt_levels.append(th["battery_level"])
        for k, v in (th.get("temps_c") or {}).items():
            temp_series.setdefault(k, []).append(v)
        cpu = s.get("cpu") or {}
        for k, v in (cpu.get("freqs_khz") or {}).items():
            freq_series.setdefault(k, []).append(v)

    temp_summary = {}
    for k, vals in temp_series.items():
        temp_summary[k] = {
            "start_c": vals[0],
            "peak_c": max(vals),
            "end_c": vals[-1],
        }
    return {
        "available": True,
        "samples": len(samples),
        "peak_thermal_status": max(statuses) if statuses else None,
        "battery_start_pct": batt_levels[0] if batt_levels else None,
        "battery_end_pct": batt_levels[-1] if batt_levels else None,
        "temps": temp_summary,
    }


def parse_screenshots(run_dir: Path) -> Dict[str, Any]:
    p1 = run_dir / "shot_t1.png"
    p2 = run_dir / "shot_t2.png"
    if p1.exists() and p2.exists():
        return adb.compare_screenshots(p1, p2)
    return {"ok": False, "flags": ["MISSING_SCREENSHOTS"]}


def parse_logcat(run_dir: Path) -> Dict[str, Any]:
    path = run_dir / "logcat.txt"
    if not path.exists():
        return {"available": False}
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    patterns = {
        "crash": re.compile(r"SIGSEGV|SIGABRT|SIGBUS|Fatal signal|FATAL EXCEPTION|ANR in app\.gamenative", re.I),
        "vulkan_error": re.compile(r"VK_ERROR_|err:vulkan|vkCreate|vkQueueSubmit|Failed to create Vulkan|pvr.*err|powervr.*err", re.I),
        "dxvk_d3d": re.compile(r"err:d3d|dxvk|vkd3d|wined3d|shader.*fail|bcn", re.I),
        "fex_box_wine": re.compile(r"FEXCore|Box64|Box86|wine:.*err|ntdll.*err|unimplemented", re.I),
        "gamenative_cfg": re.compile(r"IntentLaunchManager|ContainerUtils|XServerScreen|graphicsDriver|dxwrapper|screenSize|cpuList", re.I),
    }
    hits: Dict[str, List[str]] = {k: [] for k in patterns}
    for line in lines:
        for k, rx in patterns.items():
            if rx.search(line):
                if len(hits[k]) < 20:
                    hits[k].append(line[:220])
    return {
        "available": True,
        "total_lines": len(lines),
        "counts": {k: len(v) for k, v in hits.items()},
        "samples": hits,
    }


def synthesize_diagnosis(
    run_meta: Dict[str, Any],
    pc: Dict[str, Any],
    sf: Dict[str, Any],
    pf: Dict[str, Any],
    th: Dict[str, Any],
    vis: Dict[str, Any],
    logs: Dict[str, Any],
    config_snap: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    findings: List[str] = []
    recommendations: List[str] = []
    verdicts: List[str] = []

    # 1. Crash / visual failures first
    if logs.get("counts", {}).get("crash", 0) > 0:
        verdicts.append("CRASH_DETECTED")
        findings.append(f"Crash signatures found in logcat ({logs['counts']['crash']} matches).")
    for flag in vis.get("flags", []):
        if flag in ("BLACK_SCREEN", "SOLID_SCREEN", "FROZEN_OR_STATIC"):
            verdicts.append(flag)
            findings.append(f"Visual health check flagged: {flag} (diff={vis.get('mean_abs_diff')}, changed={vis.get('pct_pixels_changed')}%).")

    if logs.get("counts", {}).get("vulkan_error", 0) > 0:
        findings.append(f"Vulkan/PowerVR error lines in logcat ({logs['counts']['vulkan_error']}).")

    # 2. Effective FPS check
    eff_fps = pc.get("avg_fps") or sf.get("sf_avg_fps") or (sf.get("gn_layer_timestats") or {}).get("average_fps") or 0.0
    if config_snap:
        extra = config_snap.get("extraData") or {}
        if extra.get("fpsLimiterEnabled") and extra.get("fpsLimiterTarget"):
            target = float(extra["fpsLimiterTarget"])
            if eff_fps >= target * 0.90:
                verdicts.append("FPS_LIMITER_CAP")
                findings.append(f"Average FPS ({eff_fps:.1f}) is sitting near GameNative's FPS limiter target ({target:.0f}).")
                recommendations.append(
                    "Disable fpsLimiterEnabled (or raise fpsLimiterTarget to 60/0) during benchmarking to measure true uncapped headroom."
                )

    # 3. Perfetto CPU / core-cluster analysis (Spark-style)
    if pf.get("available"):
        game_keywords = (
            "gamenative", "wine", "fex", "box64", "hl2", "dxvk", "vkd3d",
            "wrapper", "xserver", "pulse", "glthread", "d3d", "steam", "proton",
            "peak", "valheim", "unity", "gfxdevice", "worker", "mono", "il2cpp", "rgx",
            "stardew", "zfq", "fsd", "unreal", "rhi", "gamethread",
        )
        game_threads = [
            t for t in pf.get("top_threads", [])
            if any(k in (t["proc"] + " " + t["thread"]).lower() for k in game_keywords)
        ]
        bg_hogs: Dict[str, float] = {}
        for t in pf.get("top_threads", []):
            if t not in game_threads and t["proc"] not in ("<unknown>", "surfaceflinger", "system_server"):
                bg_hogs[t["proc"]] = bg_hogs.get(t["proc"], 0.0) + t["wall_pct"]
        for proc, total_pct in sorted(bg_hogs.items(), key=lambda x: -x[1]):
            if total_pct >= 25.0:
                verdicts.append("BACKGROUND_CPU_HOG")
                findings.append(
                    f"Background process `{proc}` burned ~{total_pct:.0f}% total CPU ({total_pct/100:.1f} cores) during capture!"
                )
                recommendations.append(
                    f"Pause/bypass or force-stop background CPU hog `{proc}` before benchmarking — it is starving game cores and heating the SoC."
                )

        hot_threads = game_threads[:8]

        if not hot_threads and not pc.get("available"):
            verdicts.append("GAME_NOT_RUNNING")
            findings.append("No active Wine/FEX/DXVK/XServer threads or PowerControl frame samples were detected during capture.")

        if hot_threads:
            hottest = hot_threads[0]
            if hottest["wall_pct"] >= 80.0:
                verdicts.append("SINGLE_CORE_CPU_BOUND")
                findings.append(
                    f"Primary hot thread `{hottest['proc']}:{hottest['thread']}` consumed {hottest['wall_pct']}% of wall time (single-core cap)."
                )
                recommendations.append(
                    "Single-core CPU bottleneck: try FEXCore PERFORMANCE/FAST presets, check CSMT/threading, or reduce CPU-heavy game settings (physics/shadows/entities)."
                )

            little_offenders = [t for t in hot_threads if t["wall_pct"] >= 10.0 and t["little_pct"] >= 15.0]
            if little_offenders:
                verdicts.append("LITTLE_CORE_SCHEDULING")
                names = ", ".join(f"{t['thread']} ({t['little_pct']}% LITTLE)" for t in little_offenders[:3])
                findings.append(f"Hot threads are landing on slow LITTLE cores (cpu0-1, cap=207): {names}.")
                recommendations.append(
                    'Pin container cpuList & cpuListWoW64 to performance cores: `"2,3,4,5,6,7"` (exclude cpu0,cpu1).'
                )

        # Check runnable starvation on game threads
        for ts in pf.get("thread_states", [])[:8]:
            if not any(k in (ts["proc_name"] + " " + ts["thread_name"]).lower() for k in game_keywords):
                continue
            run_ms = float(ts.get("run_ms") or 0)
            runnable_ms = float(ts.get("runnable_ms") or 0)
            if run_ms > 200 and runnable_ms / (run_ms + runnable_ms) > 0.18:
                verdicts.append("CPU_CONTENTION")
                findings.append(
                    f"Thread `{ts['proc_name']}:{ts['thread_name']}` spent {runnable_ms:.0f}ms Runnable vs {run_ms:.0f}ms Running (CPU contention)."
                )
                break

        # Frame timeline jank check
        tl = pf.get("frame_timeline") or []
        total_tl = sum(int(r.get("frames") or 0) for r in tl)
        app_missed = sum(int(r.get("frames") or 0) for r in tl if "App Deadline Missed" in (r.get("jank_type") or ""))
        if total_tl > 20 and app_missed / total_tl > 0.25:
            findings.append(f"SurfaceFlinger FrameTimeline: {app_missed}/{total_tl} frames ({app_missed/total_tl*100:.0f}%) missed app deadline.")

    # 4. Thermal throttling check
    peak_tstat = th.get("peak_thermal_status")
    peak_soc = (th.get("temps", {}).get("soc_therm") or {}).get("peak_c")
    peak_big = (th.get("temps", {}).get("BIG") or {}).get("peak_c")
    if (peak_tstat is not None and peak_tstat >= 2) or (peak_soc is not None and peak_soc >= 46.0):
        verdicts.append("THERMAL_THROTTLED")
        findings.append(f"Thermal throttling active (ThermalStatus={peak_tstat}, peak soc_therm={peak_soc}C, peak BIG={peak_big}C).")
        recommendations.append("Wait for cooldown before next A/B run, or test lower resolution / tighter FPS cap to stay below thermal throttle.")

    # 5. Config hygiene checks on PowerVR (Pixel 10)
    if config_snap:
        cpu_list = config_snap.get("cpuList", "")
        if "0" in cpu_list.split(",") or "1" in cpu_list.split(","):
            if not any("cpuList" in r for r in recommendations):
                recommendations.append(
                    'Config includes LITTLE cores (`cpuList="0,1,..."`). Test `"2,3,4,5,6,7"` to keep Wine/FEXCore off 207-capacity cores.'
                )
        gcfg = config_snap.get("graphicsDriverConfig", "")
        if "bcnEmulationCache=0" in gcfg and "bcnEmulation=auto" in gcfg:
            recommendations.append(
                "PowerVR uses compute BCn texture emulation (`bcnEmulationCache=0`). Try enabling `bcnEmulationCache=1` to cut texture upload stutters."
            )
        dcfg = config_snap.get("dxwrapperConfig", "")
        if "async=1" in dcfg and "asyncCache=0" in dcfg:
            recommendations.append(
                "DXVK async is enabled with `asyncCache=0`; try `asyncCache=1` so shader pipelines persist across runs."
            )
        env = config_snap.get("envVars", "")
        if "TU_DEBUG=" in env:
            recommendations.append(
                "Env contains Qualcomm Turnip flag (`TU_DEBUG=noconform`) which is a no-op on Pixel 10 PowerVR — safe to strip for clean configs."
            )

    if not verdicts:
        verdicts.append("HEALTHY_OR_GPU_BALANCED")

    return {
        "verdicts": verdicts,
        "findings": findings,
        "recommendations": recommendations,
    }


def parse_unity_log(run_dir: Path) -> Dict[str, Any]:
    path = run_dir / "unity_player.log"
    if not path.exists():
        return {"available": False}
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    info: Dict[str, Any] = {"available": True, "total_lines": len(lines), "renderer": None, "gpu": None, "errors": []}
    err_rx = re.compile(r"error|exception|crash|failed|vk_|d3d11|abort|fallback|unsupported|nullreference", re.I)
    for line in lines:
        s = line.strip()
        if not info["renderer"] and ("Direct3D:" in s or "Initialize engine version:" in s or "Vulkan:" in s or "OpenGL:" in s):
            info["renderer"] = (info["renderer"] + " | " if info["renderer"] else "") + s[:140]
        if not info["gpu"] and s.startswith("Renderer:"):
            info["gpu"] = s[:140]
        if err_rx.search(s) and len(info["errors"]) < 15:
            info["errors"].append(s[:200])
    return info


def analyze_run(run_dir: Path) -> Dict[str, Any]:
    meta_path = run_dir / "run_meta.json"
    run_meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    cfg_path = run_dir / "config_snapshot.json"
    config_snap = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else None

    pc = parse_powercontrol(run_dir, run_meta)
    sf = parse_surfaceflinger(run_dir)
    pf = parse_perfetto(run_dir)
    th = parse_thermals(run_dir)
    vis = parse_screenshots(run_dir)
    logs = parse_logcat(run_dir)
    ulog = parse_unity_log(run_dir)
    diag = synthesize_diagnosis(run_meta, pc, sf, pf, th, vis, logs, config_snap)

    report = {
        "run_dir": str(run_dir),
        "label": run_meta.get("label", run_dir.name),
        "game": run_meta.get("game", "unknown"),
        "powercontrol": pc,
        "surfaceflinger": sf,
        "perfetto": pf,
        "thermals": th,
        "visual": vis,
        "logcat": logs,
        "unity_log": ulog,
        "diagnosis": diag,
    }
    (run_dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    md = format_markdown_report(report)
    (run_dir / "report.md").write_text(md, encoding="utf-8")
    return report


def format_markdown_report(r: Dict[str, Any]) -> str:
    lines: List[str] = []
    lines.append(f"# GameNative Benchmark Report: `{r['game']}` — `{r['label']}`")
    lines.append(f"- **Run dir:** `{r['run_dir']}`")
    lines.append(f"- **Verdicts:** `{'`, `'.join(r['diagnosis']['verdicts'])}`")
    lines.append("")

    # Frame performance
    pc = r["powercontrol"]
    sf = r["surfaceflinger"]
    lines.append("## 1. Frame Rate & Pacing")
    if pc.get("available"):
        lines.append(
            f"- **PowerControl JSONL** ({pc['active_fps_samples']}/{pc['total_samples']} active samples): "
            f"**Avg {pc['avg_fps']} FPS** | Median {pc['median_fps']} | 5% Low {pc['p5_low_fps']} | 1% Low {pc['p1_low_fps']}"
        )
        lines.append(
            f"- **Frame Times:** p50 `{pc['ft_p50_ms']} ms` | p95 `{pc['ft_p95_ms']} ms` | max `{pc['ft_max_ms']} ms` | "
            f"Slow frames `{pc['slow_frames']}/{pc['total_frames']} ({pc['slow_frame_pct']}%)` | CPU `{pc['avg_cpu_pct']}%`"
        )
    else:
        lines.append("- **PowerControl JSONL:** not available")
    if sf.get("available"):
        parts = []
        if "sf_avg_fps" in sf:
            parts.append(
                f"Latency Avg **{sf['sf_avg_fps']} FPS** (1% Low {sf['sf_1pct_low_fps']}, "
                f"p50 {sf['sf_ft_p50_ms']}ms, p99 {sf['sf_ft_p99_ms']}ms, n={sf['latency_frames']})"
            )
        if sf.get("gn_layer_timestats"):
            g = sf["gn_layer_timestats"]
            parts.append(f"TimeStats layer avgFPS={g.get('average_fps')} frames={g.get('total_frames')}")
        if "timestats_missed_frames" in sf:
            parts.append(
                f"Global SF missed={sf.get('timestats_missed_frames')}/{sf.get('timestats_total_frames')} "
                f"(avgDur={sf.get('timestats_avg_frame_dur_ms')}ms)"
            )
        lines.append("- **SurfaceFlinger:** " + " | ".join(parts))
    lines.append("")

    # Perfetto Spark-style thread breakdown
    pf = r["perfetto"]
    lines.append("## 2. CPU, Thread & Core-Cluster Breakdown (Perfetto)")
    if pf.get("available"):
        lines.append(f"- **Trace duration:** `{pf['duration_ms']} ms`")
        if pf.get("cpu_cluster_freqs"):
            fstr = " | ".join(
                f"{c['cluster']}: avg {float(c['avg_mhz']):.0f} MHz "
                f"(min {float(c['min_mhz']):.0f} / max {float(c['max_mhz']):.0f})"
                for c in pf["cpu_cluster_freqs"]
            )
            lines.append(f"- **CPU Clocks:** {fstr}")
        if pf.get("gpu_counters"):
            gparts = []
            for g in pf["gpu_counters"][:4]:
                name = g["track_name"]
                avg_v, max_v = float(g["avg_val"]), float(g["max_val"])
                if "mem" in name.lower() or "bytes" in name.lower():
                    gparts.append(f"{name}: avg {avg_v/1e6:.1f} MB (max {max_v/1e6:.1f} MB)")
                else:
                    gparts.append(f"{name}: avg {avg_v:.1f} (max {max_v:.1f})")
            lines.append("- **GPU Counters:** " + " | ".join(gparts))
        lines.append("")
        lines.append("| Process | Thread | CPU ms | % Wall | LITTLE (0-1) | MID (2-6) | PRIME (7) |")
        lines.append("|---|---|---:|---:|---:|---:|---:|")
        for t in pf.get("top_threads", [])[:12]:
            lines.append(
                f"| `{t['proc']}` | `{t['thread']}` | {t['cpu_ms']} | {t['wall_pct']}% | "
                f"{t['little_pct']}% | {t['mid_pct']}% | {t['prime_pct']}% |"
            )
        if pf.get("thread_states"):
            lines.append("")
            lines.append("| Top Thread States | Running ms | Runnable ms | Unint (D) ms | Sleep (S) ms |")
            lines.append("|---|---:|---:|---:|---:|")
            for ts in pf["thread_states"][:8]:
                lines.append(
                    f"| `{ts['proc_name']}:{ts['thread_name']}` | {float(ts['run_ms']):.1f} | "
                    f"{float(ts['runnable_ms']):.1f} | {float(ts['unint_ms']):.1f} | {float(ts['sleep_ms']):.1f} |"
                )
        if pf.get("frame_timeline"):
            lines.append("")
            tl_str = ", ".join(
                f"{x['jank_type']}={x['frames']} (avg {x['avg_dur_ms']}ms)"
                for x in pf["frame_timeline"][:6]
            )
            lines.append(f"- **FrameTimeline (GameNative):** {tl_str}")
    else:
        lines.append("- Perfetto trace not available.")
    lines.append("")

    # Thermals & Visual & Logs
    th = r["thermals"]
    vis = r["visual"]
    logs = r["logcat"]
    lines.append("## 3. Thermals, Visual Health & Logs")
    if th.get("available"):
        tparts = []
        for k in ("soc_therm", "BIG", "MID", "LITTLE", "battery"):
            if k in th.get("temps", {}):
                v = th["temps"][k]
                tparts.append(f"{k}: {v['start_c']}→{v['peak_c']}C")
        lines.append(
            f"- **Thermals:** peak status `{th.get('peak_thermal_status')}` | "
            f"battery `{th.get('battery_start_pct')}%→{th.get('battery_end_pct')}%` | " + ", ".join(tparts)
        )
    if vis.get("ok"):
        flags = ", ".join(vis["flags"]) if vis["flags"] else "OK"
        lines.append(
            f"- **Screenshots:** `{flags}` | luma t1={vis['shot1']['mean_luma']} (std {vis['shot1']['std_luma']}), "
            f"t2={vis['shot2']['mean_luma']} (std {vis['shot2']['std_luma']}) | "
            f"diff={vis['mean_abs_diff']} ({vis['pct_pixels_changed']}% pixels changed)"
        )
    else:
        lines.append(f"- **Screenshots:** {vis.get('flags')}")
    if logs.get("available"):
        c = logs["counts"]
        lines.append(
            f"- **Logcat ({logs['total_lines']} lines):** crashes={c['crash']}, vulkan_err={c['vulkan_error']}, "
            f"dxvk/d3d={c['dxvk_d3d']}, fex/box/wine={c['fex_box_wine']}"
        )
        for cat in ("crash", "vulkan_error"):
            for sample in logs["samples"].get(cat, [])[:3]:
                lines.append(f"  - `[{cat}]` `{sample}`")
    ulog = r.get("unity_log") or {}
    if ulog.get("available"):
        lines.append(
            f"- **Unity Player.log ({ulog['total_lines']} lines):** "
            f"gpu=`{ulog.get('gpu')}` | engine=`{ulog.get('renderer')}` | errors={len(ulog.get('errors', []))}"
        )
        for err in ulog.get("errors", [])[:5]:
            lines.append(f"  - `[unity]` `{err}`")
    lines.append("")

    # Diagnosis
    lines.append("## 4. Diagnosis & Next Config Recommendations")
    for f in r["diagnosis"]["findings"]:
        lines.append(f"- **Finding:** {f}")
    for rec in r["diagnosis"]["recommendations"]:
        lines.append(f"- **Next step:** {rec}")
    return "\n".join(lines) + "\n"


def analyze_and_print(run_dir: Path) -> Dict[str, Any]:
    report = analyze_run(run_dir)
    print((run_dir / "report.md").read_text(encoding="utf-8"))
    return report


def compare_runs(run_dirs: List[Path]) -> None:
    rows = []
    for d in run_dirs:
        rep_path = d / "report.json"
        rep = json.loads(rep_path.read_text(encoding="utf-8")) if rep_path.exists() else analyze_run(d)
        pc = rep.get("powercontrol", {})
        sf = rep.get("surfaceflinger", {})
        th = rep.get("thermals", {})
        vis = rep.get("visual", {})
        soc_peak = (th.get("temps", {}).get("soc_therm") or {}).get("peak_c")
        rows.append(
            {
                "label": rep.get("label", d.name),
                "pc_fps": pc.get("avg_fps", "-"),
                "pc_p95": pc.get("ft_p95_ms", "-"),
                "sf_fps": sf.get("sf_avg_fps") or (sf.get("gn_layer_timestats") or {}).get("average_fps") or "-",
                "slow_pct": pc.get("slow_frame_pct", "-"),
                "soc_c": soc_peak if soc_peak is not None else "-",
                "tstat": th.get("peak_thermal_status", "-"),
                "visual": ",".join(vis.get("flags") or []) or "OK",
                "verdict": ",".join(rep.get("diagnosis", {}).get("verdicts", [])),
            }
        )
    print("| Label | PC Avg FPS | PC p95 ms | SF FPS | Slow % | Peak SoC C | Therm | Visual | Verdict |")
    print("|---|---:|---:|---:|---:|---:|---:|---|---|")
    for r in rows:
        print(
            f"| `{r['label']}` | {r['pc_fps']} | {r['pc_p95']} | {r['sf_fps']} | "
            f"{r['slow_pct']} | {r['soc_c']} | {r['tstat']} | {r['visual']} | `{r['verdict']}` |"
        )


def main() -> int:
    p = argparse.ArgumentParser(description="Analyze or compare GameNative benchmark runs")
    sub = p.add_subparsers(dest="cmd", required=True)

    s1 = sub.add_parser("run", help="Analyze a single run directory")
    s1.add_argument("run_dir", type=Path)

    s2 = sub.add_parser("compare", help="Compare multiple run directories (or all under runs/)")
    s2.add_argument("run_dirs", nargs="*", type=Path)

    args = p.parse_args()
    if args.cmd == "run":
        analyze_and_print(args.run_dir)
    elif args.cmd == "compare":
        dirs = args.run_dirs if args.run_dirs else sorted((ROOT / "runs").glob("*"))
        dirs = [d for d in dirs if d.is_dir()]
        if not dirs:
            print("No runs found.")
            return 1
        compare_runs(dirs)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
