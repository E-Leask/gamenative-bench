#!/usr/bin/env python3
"""ADB, telemetry, thermal, SurfaceFlinger, and pure-Python PNG helpers for GameNative benchmarking."""

from __future__ import annotations

import json
import math
import os
import re
import struct
import subprocess
import time
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


class AdbError(RuntimeError):
    pass


def run_adb(
    args: List[str],
    serial: Optional[str] = None,
    input_bytes: Optional[bytes] = None,
    timeout: float = 30.0,
    check: bool = True,
) -> subprocess.CompletedProcess:
    cmd = ["adb"]
    if serial:
        cmd += ["-s", serial]
    cmd += args
    proc = subprocess.run(
        cmd,
        input=input_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )
    if check and proc.returncode != 0:
        raise AdbError(
            f"adb command failed ({proc.returncode}): {' '.join(cmd)}\n"
            f"stderr: {proc.stderr.decode('utf-8', errors='replace')}"
        )
    return proc


def adb_shell(
    script: str,
    serial: Optional[str] = None,
    input_bytes: Optional[bytes] = None,
    timeout: float = 30.0,
    check: bool = False,
) -> str:
    proc = run_adb(
        ["shell", script],
        serial=serial,
        input_bytes=input_bytes,
        timeout=timeout,
        check=check,
    )
    return proc.stdout.decode("utf-8", errors="replace")


def detect_device(serial: Optional[str] = None) -> str:
    if serial:
        return serial
    out = run_adb(["devices"]).stdout.decode("utf-8", errors="replace")
    devices = []
    for line in out.splitlines()[1:]:
        parts = line.strip().split()
        if len(parts) >= 2 and parts[1] == "device":
            devices.append(parts[0])
    if not devices:
        raise AdbError("No connected ADB device found. Check `adb devices`.")
    return devices[0]


def get_device_info(serial: str) -> Dict[str, Any]:
    raw = adb_shell(
        """
echo "model=$(getprop ro.product.model)"
echo "device=$(getprop ro.product.device)"
echo "platform=$(getprop ro.board.platform)"
echo "android=$(getprop ro.build.version.release)"
echo "gamenative=$(dumpsys package app.gamenative | grep -m1 versionName | sed 's/.*versionName=//')"
for c in /sys/devices/system/cpu/cpu[0-9]*; do
  n=$(basename "$c")
  mx=$(cat "$c/cpufreq/cpuinfo_max_freq" 2>/dev/null || echo 0)
  cap=$(cat "$c/cpu_capacity" 2>/dev/null || echo 0)
  echo "cpu_${n}=${mx},${cap}"
done
""",
        serial=serial,
    )
    info: Dict[str, Any] = {"serial": serial, "cpus": {}}
    for line in raw.splitlines():
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if k.startswith("cpu_cpu"):
            cid = int(k.replace("cpu_cpu", ""))
            parts = v.split(",")
            info["cpus"][cid] = {
                "max_khz": int(parts[0]) if parts[0].isdigit() else 0,
                "capacity": int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0,
            }
        else:
            info[k] = v
    return info


def read_thermals_and_battery(serial: str) -> Dict[str, Any]:
    raw = adb_shell(
        "dumpsys thermalservice; echo '===BATT==='; dumpsys battery",
        serial=serial,
        timeout=15.0,
    )
    therm_part, _, batt_part = raw.partition("===BATT===")
    data: Dict[str, Any] = {
        "ts": time.time(),
        "thermal_status": None,
        "temps_c": {},
        "battery_level": None,
        "battery_temp_c": None,
        "battery_voltage_mv": None,
    }
    m = re.search(r"Thermal Status:\s*(\d+)", therm_part)
    if m:
        data["thermal_status"] = int(m.group(1))
    for match in re.finditer(
        r"Temperature\{mValue=([-0-9.]+),\s*mType=[-0-9]+,\s*mName=([^,]+),\s*mStatus=(\d+)\}",
        therm_part,
    ):
        val = float(match.group(1))
        name = match.group(2).strip()
        if name in (
            "LITTLE",
            "MID",
            "BIG",
            "soc_therm",
            "battery",
            "quiet_therm",
            "disp0_therm",
            "VIRTUAL-SKIN-LEGACY",
            "VIRTUAL-SKIN-SPEAKER-MODEL",
        ):
            data["temps_c"][name] = round(val, 2)

    for key, field, scale in [
        ("level", "battery_level", 1),
        ("temperature", "battery_temp_c", 0.1),
        ("voltage", "battery_voltage_mv", 1),
    ]:
        bm = re.search(rf"^\s*{key}:\s*(\d+)", batt_part, re.MULTILINE)
        if bm:
            val = int(bm.group(1))
            data[field] = round(val * scale, 1) if scale != 1 else val
    return data


def read_cpu_freqs_and_top(serial: str) -> Dict[str, Any]:
    raw = adb_shell(
        """
echo "===FREQ==="
for c in /sys/devices/system/cpu/cpu[0-9]*; do
  n=$(basename "$c")
  cur=$(cat "$c/cpufreq/scaling_cur_freq" 2>/dev/null || echo 0)
  echo "$n:$cur"
done
echo "===TOP==="
top -H -b -n 1 -o PID,TID,PSR,%CPU,S,ARGS 2>/dev/null | grep -iE "gamenative|wine|fex|box64|hl2|portal|dxvk|vkd3d|pulse|xserver|glthread|wrapper" | head -n 30 || true
""",
        serial=serial,
        timeout=15.0,
    )
    freqs: Dict[str, int] = {}
    threads: List[Dict[str, Any]] = []
    mode = None
    for line in raw.splitlines():
        s = line.strip()
        if s == "===FREQ===":
            mode = "freq"
            continue
        if s == "===TOP===":
            mode = "top"
            continue
        if mode == "freq" and ":" in s:
            k, v = s.split(":", 1)
            if v.isdigit():
                freqs[k] = int(v)
        elif mode == "top" and s:
            parts = s.split(None, 5)
            if len(parts) >= 6 and parts[0].isdigit():
                try:
                    threads.append(
                        {
                            "pid": int(parts[0]),
                            "tid": int(parts[1]),
                            "cpu": int(parts[2]),
                            "cpu_pct": float(parts[3]),
                            "state": parts[4],
                            "name": parts[5][:80],
                        }
                    )
                except ValueError:
                    pass
    return {"ts": time.time(), "freqs_khz": freqs, "threads": threads}


def wait_for_cooldown(
    serial: str,
    max_thermal_status: int = 1,
    max_soc_c: float = 40.0,
    max_battery_c: float = 38.0,
    timeout_sec: int = 180,
    poll_sec: float = 5.0,
) -> Dict[str, Any]:
    start = time.time()
    while True:
        snap = read_thermals_and_battery(serial)
        tstat = snap.get("thermal_status")
        soc = snap["temps_c"].get("soc_therm")
        batt = snap.get("battery_temp_c") or snap["temps_c"].get("battery")
        ok_stat = tstat is None or tstat <= max_thermal_status
        ok_soc = soc is None or soc <= max_soc_c
        ok_batt = batt is None or batt <= max_battery_c
        if ok_stat and ok_soc and ok_batt:
            return snap
        elapsed = time.time() - start
        if elapsed >= timeout_sec:
            print(
                f"[cooldown] timeout after {elapsed:.0f}s "
                f"(status={tstat}, soc={soc}C, batt={batt}C) — proceeding"
            )
            return snap
        print(
            f"[cooldown] waiting ({elapsed:.0f}s/{timeout_sec}s): "
            f"status={tstat} (<= {max_thermal_status}), "
            f"soc={soc}C (<= {max_soc_c}C), batt={batt}C (<= {max_battery_c}C)"
        )
        time.sleep(poll_sec)


def _unwrap_layer_name(raw_line: str) -> str:
    s = raw_line.strip()
    if s.startswith("RequestedLayerState{") and s.endswith("}"):
        inner = s[len("RequestedLayerState{") : -1]
        # Strip trailing metadata tokens like " parentId=4862 z=1 !handle"
        inner = re.split(r"\s+(?:parentId=|z=|!handle)", inner, maxsplit=1)[0].strip()
        # Strip leading SurfaceFlinger layer hash token like "75eace5 "
        inner = re.sub(r"^[0-9a-f]{6,10}\s+", "", inner)
        return inner.strip()
    return s


def read_latest_powercontrol_tail(serial: str, remote_path: str, n: int = 4) -> List[Dict[str, Any]]:
    out = adb_shell(f"tail -n {int(n)} '{remote_path}' 2>/dev/null || true", serial=serial, timeout=10.0)
    rows = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    return rows


def find_gamenative_surface_layer(serial: str) -> Optional[str]:
    out = adb_shell("dumpsys SurfaceFlinger --list", serial=serial, timeout=15.0)
    candidates = []
    for line in out.splitlines():
        name = _unwrap_layer_name(line)
        if "app.gamenative" in name or "XServer" in name:
            candidates.append(name)
    # Prefer SurfaceView layers (actual Vulkan/XServer swapchain), else MainActivity VRI
    for c in candidates:
        if "SurfaceView" in c and "Background" not in c:
            return c
    for c in candidates:
        if c.startswith("VRI-app.gamenative") or ("MainActivity" in c and "ActivityRecord" not in c and "InputSink" not in c):
            return c
    return candidates[0] if candidates else None


def clear_timestats(serial: str) -> None:
    adb_shell("dumpsys SurfaceFlinger --timestats -clear -enable", serial=serial, timeout=15.0)


def dump_timestats(serial: str) -> str:
    return adb_shell("dumpsys SurfaceFlinger --timestats -dump", serial=serial, timeout=20.0)


def sample_surfaceflinger_latency(serial: str, layer: str) -> Dict[str, Any]:
    out = adb_shell(f"dumpsys SurfaceFlinger --latency '{layer}'", serial=serial, timeout=15.0)
    lines = [l.strip() for l in out.splitlines() if l.strip()]
    if not lines:
        return {"layer": layer, "refresh_ns": None, "frames": []}
    refresh_ns = int(lines[0]) if lines[0].isdigit() else None
    frames = []
    for line in lines[1:]:
        parts = line.split()
        if len(parts) == 3 and all(p.isdigit() for p in parts):
            app_ns, vsync_ns, ready_ns = int(parts[0]), int(parts[1]), int(parts[2])
            if vsync_ns > 0 and vsync_ns < (1 << 62):
                frames.append((app_ns, vsync_ns, ready_ns))
    return {"layer": layer, "refresh_ns": refresh_ns, "frames": frames}


def list_powercontrol_files(serial: str) -> List[str]:
    out = adb_shell(
        "ls -1t /sdcard/Android/data/app.gamenative/files/powercontrol/metrics-*.jsonl 2>/dev/null || true",
        serial=serial,
    )
    return [l.strip() for l in out.splitlines() if l.strip().endswith(".jsonl")]


def pull_file(serial: str, remote_path: str, local_path: Path) -> bool:
    local_path.parent.mkdir(parents=True, exist_ok=True)
    proc = run_adb(["pull", remote_path, str(local_path)], serial=serial, check=False, timeout=60.0)
    return proc.returncode == 0 and local_path.exists()


def push_file(serial: str, local_path: Path, remote_path: str) -> bool:
    proc = run_adb(["push", str(local_path), remote_path], serial=serial, check=False, timeout=60.0)
    return proc.returncode == 0


def capture_screenshot(serial: str, out_path: Path) -> bool:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    proc = run_adb(["exec-out", "screencap", "-p"], serial=serial, check=False, timeout=20.0)
    if proc.returncode == 0 and proc.stdout.startswith(b"\x89PNG\r\n\x1a\n"):
        out_path.write_bytes(proc.stdout)
        return True
    return False


def get_resumed_activity(serial: str) -> str:
    out = adb_shell(
        "dumpsys activity activities | grep -E 'mResumedActivity|topResumedActivity' | head -n 4",
        serial=serial,
        timeout=15.0,
    )
    return out.strip()


def launch_game(
    serial: str,
    app_id: int,
    game_source: str = "STEAM",
    exec_args: Optional[str] = None,
    force_stop_first: bool = False,
    warm_start: bool = True,
) -> str:
    if force_stop_first:
        adb_shell("am force-stop app.gamenative", serial=serial, timeout=15.0)
        time.sleep(1.5)
    if warm_start:
        # Check if app.gamenative is already running; if not, cold-start MainActivity first
        # so SteamService initializes and LAUNCH_GAME arrives via onNewIntent().
        pid = adb_shell("pidof app.gamenative || true", serial=serial, timeout=10.0).strip()
        if not pid:
            adb_shell("am start -n app.gamenative/app.gamenative.MainActivity", serial=serial, timeout=15.0)
            time.sleep(6.0)
            # Dismiss any startup modal (e.g. membership prompt) if present
            adb_shell("input keyevent KEYCODE_BACK", serial=serial, timeout=10.0)
            time.sleep(1.0)
            # Re-foreground MainActivity in case BACK exited it
            adb_shell("am start -n app.gamenative/app.gamenative.MainActivity", serial=serial, timeout=15.0)
            time.sleep(2.0)
    cmd = (
        "am start -a app.gamenative.LAUNCH_GAME "
        "-n app.gamenative/app.gamenative.MainActivity "
        f"--ei app_id {int(app_id)} "
        f"--es game_source {game_source} "
        "-f 0x14000000"
    )
    if exec_args:
        escaped = exec_args.replace("'", "'\\''")
        cmd += f" --es exec_args '{escaped}'"
    return adb_shell(cmd, serial=serial, timeout=20.0)


def check_wine_running(serial: str) -> List[str]:
    out = adb_shell(
        "ps -A -o PID,NAME 2>/dev/null | grep -iE 'wine|fex|box64|hl2|wineserver|pulseaudio' || true",
        serial=serial,
        timeout=10.0,
    )
    return [l.strip() for l in out.splitlines() if l.strip()]


def stop_gamenative(serial: str) -> None:
    adb_shell("am force-stop app.gamenative", serial=serial, timeout=15.0)


def clear_logcat(serial: str) -> None:
    run_adb(["logcat", "-c"], serial=serial, check=False, timeout=10.0)


def dump_logcat(serial: str, out_path: Path) -> None:
    proc = run_adb(["logcat", "-d", "-v", "time"], serial=serial, check=False, timeout=30.0)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(proc.stdout)


def build_perfetto_config(duration_ms: int) -> str:
    return f"""duration_ms: {int(duration_ms)}
buffers {{
  size_kb: 32768
  fill_policy: RING_BUFFER
}}
data_sources {{
  config {{
    name: "linux.ftrace"
    ftrace_config {{
      ftrace_events: "sched/sched_switch"
      ftrace_events: "sched/sched_waking"
      ftrace_events: "sched/sched_process_exit"
      ftrace_events: "sched/sched_process_free"
      ftrace_events: "power/cpu_frequency"
      ftrace_events: "power/cpu_idle"
      ftrace_events: "power/gpu_frequency"
      ftrace_events: "gpu_mem/gpu_mem_total"
      atrace_categories: "gfx"
      atrace_categories: "freq"
      atrace_categories: "view"
      buffer_size_kb: 8192
    }}
  }}
}}
data_sources {{
  config {{
    name: "linux.process_stats"
    process_stats_config {{
      scan_all_processes_on_start: true
      proc_stats_poll_ms: 1000
    }}
  }}
}}
data_sources {{
  config {{
    name: "android.surfaceflinger.frametimeline"
  }}
}}
data_sources {{
  config {{
    name: "android.gpu.memory"
  }}
}}
"""


def start_perfetto_background(
    serial: str,
    duration_ms: int,
    remote_trace: str = "/data/misc/perfetto-traces/gn_bench.pftrace",
) -> subprocess.Popen:
    cfg = build_perfetto_config(duration_ms).encode("utf-8")
    cmd = ["adb"]
    if serial:
        cmd += ["-s", serial]
    cmd += ["shell", f"perfetto --txt -c - -o {remote_trace}"]
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdin is not None
    proc.stdin.write(cfg)
    proc.stdin.close()
    proc.stdin = None  # Avoid Python 3.13 subprocess.communicate() flushing a closed stdin
    return proc


# ---------------- Pure-Python PNG Decoder for Visual Health Checks ----------------

def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def decode_png_sampled_luma(png_path: Path, step: int = 8) -> Optional[Dict[str, Any]]:
    """Decode an 8-bit RGB/RGBA PNG and subsample luminance every `step` pixels."""
    try:
        data = png_path.read_bytes()
    except OSError:
        return None
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    pos = 8
    width = height = bit_depth = color_type = 0
    idat_chunks = []
    while pos + 8 <= len(data):
        length, ctype = struct.unpack(">I4s", data[pos : pos + 8])
        chunk = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _, _, interlace = struct.unpack(">IIBBBBB", chunk)
            if bit_depth != 8 or interlace != 0 or color_type not in (2, 6):
                return None
        elif ctype == b"IDAT":
            idat_chunks.append(chunk)
        elif ctype == b"IEND":
            break
    if not width or not height or not idat_chunks:
        return None
    bpp = 4 if color_type == 6 else 3
    stride = width * bpp
    raw = zlib.decompress(b"".join(idat_chunks))
    if len(raw) < height * (stride + 1):
        return None

    prev = bytearray(stride)
    samples: List[int] = []
    idx = 0
    for y in range(height):
        ftype = raw[idx]
        idx += 1
        row = bytearray(raw[idx : idx + stride])
        idx += stride
        if ftype == 1:
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                up = prev[i]
                ul = prev[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + _paeth(left, up, ul)) & 0xFF
        if y % step == 0:
            for x in range(0, width, step):
                o = x * bpp
                luma = (77 * row[o] + 150 * row[o + 1] + 29 * row[o + 2]) >> 8
                samples.append(luma)
        prev = row

    if not samples:
        return None
    mean = sum(samples) / len(samples)
    var = sum((v - mean) ** 2 for v in samples) / len(samples)
    return {
        "width": width,
        "height": height,
        "mean_luma": round(mean, 2),
        "std_luma": round(math.sqrt(var), 2),
        "samples": samples,
    }


def compare_screenshots(p1: Path, p2: Path) -> Dict[str, Any]:
    s1 = decode_png_sampled_luma(p1)
    s2 = decode_png_sampled_luma(p2)
    result: Dict[str, Any] = {"ok": False, "flags": []}
    if not s1 or not s2:
        result["flags"].append("DECODE_ERROR")
        return result
    result["ok"] = True
    result["shot1"] = {k: v for k, v in s1.items() if k != "samples"}
    result["shot2"] = {k: v for k, v in s2.items() if k != "samples"}
    n = min(len(s1["samples"]), len(s2["samples"]))
    if n > 0:
        mad = sum(abs(s1["samples"][i] - s2["samples"][i]) for i in range(n)) / n
        pct_changed = (
            sum(1 for i in range(n) if abs(s1["samples"][i] - s2["samples"][i]) > 3) / n * 100.0
        )
    else:
        mad = 0.0
        pct_changed = 0.0
    result["mean_abs_diff"] = round(mad, 2)
    result["pct_pixels_changed"] = round(pct_changed, 2)
    if s1["mean_luma"] < 5.0 and s1["std_luma"] < 5.0 and s2["mean_luma"] < 5.0 and s2["std_luma"] < 5.0:
        result["flags"].append("BLACK_SCREEN")
    elif s2["std_luma"] < 3.0:
        result["flags"].append("SOLID_SCREEN")
    if mad < 0.15 and pct_changed < 0.2:
        result["flags"].append("FROZEN_OR_STATIC")
    return result
