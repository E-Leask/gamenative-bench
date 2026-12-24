#!/usr/bin/env python3
"""GameNative ADB Benchmark & Profiler Harness.

Supports two workflows:
  1. `bench.py run`    — Cooldown gate -> launch via app.gamenative.LAUNCH_GAME -> warmup -> full profiling capture.
  2. `bench.py attach` — Attach to an already-running GameNative session and capture a profiling window immediately.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import lib_adb as adb

ROOT = Path(__file__).resolve().parent
RUNS_DIR = ROOT / "runs"

KNOWN_GAMES = {
    "portal": {
        "app_id": 400,
        "source": "STEAM",
        "game_name": "Portal",
        "default_config": ROOT / "configs" / "portal_live_baseline.json",
    },
    "peak": {
        "app_id": 3527290,
        "source": "STEAM",
        "game_name": "PEAK",
        "default_config": ROOT / "configs" / "peak_baseline.json",
    },
    "valheim": {
        "app_id": 892970,
        "source": "STEAM",
        "game_name": "Valheim",
        "default_config": ROOT / "configs" / "valheim_baseline.json",
    },
    "stardew": {
        "app_id": 413150,
        "source": "STEAM",
        "game_name": "Stardew Valley",
        "default_config": ROOT / "configs" / "stardew_baseline.json",
    },
    "drg": {
        "app_id": 548430,
        "source": "STEAM",
        "game_name": "Deep Rock Galactic",
        "default_config": ROOT / "configs" / "drg_baseline.json",
    },
    "fvf": {
        "app_id": 1785150,
        "source": "STEAM",
        "game_name": "Friends vs Friends",
        "default_config": ROOT / "configs" / "fvf_baseline.json",
    },
    "cs2": {
        "app_id": 730,
        "source": "STEAM",
        "game_name": "Counter-Strike 2",
        "default_config": ROOT / "configs" / "cs2_baseline.json",
    },
}


def make_run_dir(game: str, label: str) -> Path:
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    safe_game = "".join(c if c.isalnum() or c in "-_" else "_" for c in game.lower())
    safe_label = "".join(c if c.isalnum() or c in "-_" else "_" for c in label.lower())
    run_dir = RUNS_DIR / f"{ts}_{safe_game}_{safe_label}"
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir


def capture_window(
    serial: str,
    run_dir: Path,
    duration_sec: int,
    capture_perfetto: bool = True,
    pre_powercontrol: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Capture Perfetto + CPU/thermal/SurfaceFlinger samples + 2 screenshots + logs over `duration_sec`."""
    meta: Dict[str, Any] = {
        "capture_start_ts": time.time(),
        "duration_sec": duration_sec,
        "surface_layer": None,
        "perfetto_enabled": capture_perfetto,
        "perfetto_pulled": False,
        "powercontrol_pulled": None,
        "screenshots": [],
    }

    # Clear SurfaceFlinger timestats so the dump covers only this measurement window
    adb.clear_timestats(serial)

    layer = adb.find_gamenative_surface_layer(serial)
    meta["surface_layer"] = layer
    print(f"[capture] SurfaceFlinger layer: {layer or '(not found yet)'}")

    remote_trace = "/data/misc/perfetto-traces/gn_bench.pftrace"
    perfetto_proc = None
    if capture_perfetto:
        print(f"[capture] Starting Perfetto trace ({duration_sec}s)...")
        perfetto_proc = adb.start_perfetto_background(
            serial, duration_ms=duration_sec * 1000, remote_trace=remote_trace
        )

    telemetry_samples: List[Dict[str, Any]] = []
    sf_latency_samples: List[Dict[str, Any]] = []

    shot1_time = max(2.0, duration_sec * 0.25)
    shot2_time = max(shot1_time + 3.0, duration_sec * 0.80)
    took_shot1 = False
    took_shot2 = False

    t0 = time.time()
    print(f"[capture] Sampling telemetry for {duration_sec}s...")
    while True:
        elapsed = time.time() - t0
        if elapsed >= duration_sec:
            break

        # Re-check surface layer if not found initially
        if not layer:
            layer = adb.find_gamenative_surface_layer(serial)
            if layer:
                meta["surface_layer"] = layer
                print(f"[capture] Detected SurfaceFlinger layer: {layer}")

        sample: Dict[str, Any] = {"elapsed_s": round(elapsed, 2)}
        try:
            sample["thermals"] = adb.read_thermals_and_battery(serial)
        except Exception as e:
            sample["thermals_error"] = str(e)
        try:
            sample["cpu"] = adb.read_cpu_freqs_and_top(serial)
        except Exception as e:
            sample["cpu_error"] = str(e)
        telemetry_samples.append(sample)

        if layer:
            try:
                sf_latency_samples.append(
                    {"elapsed_s": round(elapsed, 2), **adb.sample_surfaceflinger_latency(serial, layer)}
                )
            except Exception:
                pass

        if not took_shot1 and elapsed >= shot1_time:
            p1 = run_dir / "shot_t1.png"
            if adb.capture_screenshot(serial, p1):
                meta["screenshots"].append({"file": p1.name, "elapsed_s": round(elapsed, 2)})
                print(f"[capture] Saved {p1.name} at t={elapsed:.1f}s")
            took_shot1 = True

        if not took_shot2 and elapsed >= shot2_time:
            p2 = run_dir / "shot_t2.png"
            if adb.capture_screenshot(serial, p2):
                meta["screenshots"].append({"file": p2.name, "elapsed_s": round(elapsed, 2)})
                print(f"[capture] Saved {p2.name} at t={elapsed:.1f}s")
            took_shot2 = True

        # Target ~2s polling cadence so ADB overhead doesn't perturb the benchmark
        sleep_left = min(2.0, max(0.2, duration_sec - (time.time() - t0)))
        if sleep_left > 0:
            time.sleep(sleep_left)

    meta["capture_end_ts"] = time.time()

    # Wait for Perfetto to flush and pull trace
    if perfetto_proc is not None:
        print("[capture] Waiting for Perfetto trace to finish...")
        stdout, stderr = perfetto_proc.communicate(timeout=45)
        (run_dir / "perfetto_stderr.log").write_bytes(stderr or b"")
        local_trace = run_dir / "trace.pftrace"
        if adb.pull_file(serial, remote_trace, local_trace):
            meta["perfetto_pulled"] = True
            meta["perfetto_bytes"] = local_trace.stat().st_size
            print(f"[capture] Pulled trace.pftrace ({local_trace.stat().st_size / 1024:.1f} KiB)")
        else:
            print("[capture] Warning: failed to pull Perfetto trace")
        adb.adb_shell(f"rm -f {remote_trace}", serial=serial)

    # Dump SurfaceFlinger timestats
    timestats_txt = adb.dump_timestats(serial)
    (run_dir / "surfaceflinger_timestats.txt").write_text(timestats_txt, encoding="utf-8")

    # Save telemetry & latency samples
    (run_dir / "telemetry_samples.json").write_text(
        json.dumps(telemetry_samples, indent=2), encoding="utf-8"
    )
    (run_dir / "sf_latency_samples.json").write_text(
        json.dumps(sf_latency_samples, indent=2), encoding="utf-8"
    )

    # Pull latest GameNative PowerControl JSONL
    pc_files = adb.list_powercontrol_files(serial)
    chosen_pc = None
    if pre_powercontrol is not None:
        new_files = [f for f in pc_files if f not in pre_powercontrol]
        if new_files:
            chosen_pc = new_files[0]
    if not chosen_pc and pc_files:
        chosen_pc = pc_files[0]
    if chosen_pc:
        local_pc = run_dir / "powercontrol_metrics.jsonl"
        if adb.pull_file(serial, chosen_pc, local_pc):
            meta["powercontrol_pulled"] = chosen_pc
            print(f"[capture] Pulled {Path(chosen_pc).name}")

    # Dump logcat
    adb.dump_logcat(serial, run_dir / "logcat.txt")
    # Pull Unity/UE4 engine log from /sdcard/Download/ if present
    for cand in (f"{run_dir.name.split('_')[2]}_player.log", "peak_player.log", "valheim_player.log", "drg_ue4.log"):
        remote_ulog = f"/sdcard/Download/{cand}"
        if adb.adb_shell(f"[ -f '{remote_ulog}' ] && echo YES || true", serial=serial).strip() == "YES":
            dst_name = "ue4.log" if cand.endswith("ue4.log") else "unity_player.log"
            if adb.pull_file(serial, remote_ulog, run_dir / dst_name):
                meta["engine_log_pulled"] = remote_ulog
                print(f"[capture] Pulled {cand} ({(run_dir / dst_name).stat().st_size / 1024:.1f} KiB)")
                break
    meta["resumed_activity_end"] = adb.get_resumed_activity(serial)
    return meta


def cmd_run(args: argparse.Namespace) -> int:
    serial = adb.detect_device(args.serial)
    game_key = args.game.lower()
    known = KNOWN_GAMES.get(game_key, {})
    app_id = args.app_id if args.app_id is not None else known.get("app_id")
    source = args.source or known.get("source", "STEAM")
    if app_id is None:
        print(f"Error: unknown game '{args.game}'. Provide --app-id.", file=sys.stderr)
        return 2

    run_dir = make_run_dir(args.game, args.label)
    print(f"[bench] Run directory: {run_dir}")

    device_info = adb.get_device_info(serial)
    config_path = Path(args.config) if args.config else known.get("default_config")
    if config_path and Path(config_path).exists():
        shutil.copy2(config_path, run_dir / "config_snapshot.json")

    if args.auto_import:
        if not config_path or not Path(config_path).exists():
            print("Error: --auto-import requires a valid --config file.", file=sys.stderr)
            return 2
        import ui_config

        game_name = args.game_name or known.get("game_name") or args.game
        print(f"[bench] Auto-importing {Path(config_path).name} into '{game_name}' via uiautomator...")
        ui_config.import_config(serial, game_name, Path(config_path))

    if not args.skip_cooldown:
        print("[bench] Checking thermal cooldown gate...")
        cooldown_snap = adb.wait_for_cooldown(
            serial,
            max_thermal_status=args.max_thermal_status,
            max_soc_c=args.max_soc_c,
            max_battery_c=args.max_battery_c,
            timeout_sec=args.cooldown_timeout,
        )
    else:
        cooldown_snap = adb.read_thermals_and_battery(serial)

    pre_pc = adb.list_powercontrol_files(serial)
    adb.clear_logcat(serial)
    # Remove stale Unity player log before launch so we capture only this run
    adb.adb_shell(f"rm -f '/sdcard/Download/{game_key}_player.log'", serial=serial)

    print(
        f"[bench] Launching {source}_{app_id} via app.gamenative.LAUNCH_GAME"
        + (f" (exec_args={args.exec_args!r})" if args.exec_args else "")
    )
    launch_out = adb.launch_game(
        serial,
        app_id=app_id,
        game_source=source,
        exec_args=args.exec_args,
        force_stop_first=args.force_stop_before,
    )
    print(f"[bench] Launch output: {launch_out.strip()}")

    if args.warmup > 0:
        if args.wait_for_render:
            print(
                f"[bench] Waiting up to {args.max_wait}s for XServer + steady frames, "
                f"then {args.warmup}s scene settle..."
            )
            t_wait = time.time()
            active_pc = None
            steady_hits = 0
            while time.time() - t_wait < args.max_wait:
                pc_now = adb.list_powercontrol_files(serial)
                new_pc = [f for f in pc_now if f not in pre_pc]
                if new_pc:
                    active_pc = new_pc[0]
                    tail = adb.read_latest_powercontrol_tail(serial, active_pc, n=3)
                    good = [r for r in tail if (r.get("totalFrameCount") or 0) >= 8 and (r.get("fps") or 0) > 5]
                    if len(good) >= 2:
                        steady_hits += 1
                        if steady_hits >= 2:
                            print(
                                f"[warmup] Steady rendering detected at t={time.time()-t_wait:.1f}s "
                                f"(fps={good[-1]['fps']}, frames={good[-1]['totalFrameCount']}) — settling {args.warmup}s..."
                            )
                            break
                    else:
                        steady_hits = 0
                if int(time.time() - t_wait) % 10 == 0:
                    layer_now = adb.find_gamenative_surface_layer(serial)
                    print(
                        f"[warmup t={time.time()-t_wait:.0f}s] pc={'yes' if active_pc else 'no'} | "
                        f"layer={layer_now or 'none'}"
                    )
                time.sleep(2.0)
            time.sleep(args.warmup)
        else:
            print(f"[bench] Waiting {args.warmup}s for game boot & shader warmup...")
            for i in range(args.warmup):
                if i in (5, 15, 25, args.warmup - 1):
                    act = adb.get_resumed_activity(serial)
                    procs = adb.check_wine_running(serial)
                    print(
                        f"[warmup t={i}s] foreground: {act.splitlines()[0] if act else '(none)'} | "
                        f"wine/fex procs: {len(procs)}"
                    )
                time.sleep(1)

    capture_meta = capture_window(
        serial=serial,
        run_dir=run_dir,
        duration_sec=args.duration,
        capture_perfetto=not args.no_perfetto,
        pre_powercontrol=pre_pc,
    )

    if args.stop_after:
        print("[bench] Stopping GameNative after capture (--stop-after)")
        adb.stop_gamenative(serial)

    run_meta = {
        "mode": "run",
        "game": args.game,
        "app_id": app_id,
        "game_source": source,
        "label": args.label,
        "exec_args": args.exec_args,
        "warmup_sec": args.warmup,
        "duration_sec": args.duration,
        "config_file": str(config_path) if config_path else None,
        "device": device_info,
        "pre_run_thermal": cooldown_snap,
        "capture": capture_meta,
    }
    (run_dir / "run_meta.json").write_text(json.dumps(run_meta, indent=2), encoding="utf-8")

    if not args.no_analyze:
        import analyze

        print("\n" + "=" * 72)
        analyze.analyze_and_print(run_dir)
    return 0


def cmd_attach(args: argparse.Namespace) -> int:
    serial = adb.detect_device(args.serial)
    run_dir = make_run_dir(args.game, args.label)
    print(f"[attach] Run directory: {run_dir}")
    device_info = adb.get_device_info(serial)
    pre_thermal = adb.read_thermals_and_battery(serial)

    if args.config and Path(args.config).exists():
        shutil.copy2(args.config, run_dir / "config_snapshot.json")

    if args.delay > 0:
        print(f"[attach] Starting capture in {args.delay}s...")
        time.sleep(args.delay)

    capture_meta = capture_window(
        serial=serial,
        run_dir=run_dir,
        duration_sec=args.duration,
        capture_perfetto=not args.no_perfetto,
        pre_powercontrol=None,
    )

    run_meta = {
        "mode": "attach",
        "game": args.game,
        "label": args.label,
        "duration_sec": args.duration,
        "config_file": args.config,
        "device": device_info,
        "pre_run_thermal": pre_thermal,
        "capture": capture_meta,
    }
    (run_dir / "run_meta.json").write_text(json.dumps(run_meta, indent=2), encoding="utf-8")

    if not args.no_analyze:
        import analyze

        print("\n" + "=" * 72)
        analyze.analyze_and_print(run_dir)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="GameNative ADB Benchmark & Profiler Harness")
    p.add_argument("--serial", default=None, help="ADB device serial (auto-detects if omitted)")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="Launch a GameNative game via ADB and capture a full profile")
    r.add_argument("--game", default="portal", help="Game name (e.g. portal)")
    r.add_argument("--app-id", type=int, default=None, help="Store app ID (e.g. 400 for Portal)")
    r.add_argument("--source", default=None, help="Game source (STEAM, EPIC, GOG, AMAZON)")
    r.add_argument("--label", required=True, help="Run label (e.g. baseline, big_cores, dxvk_async)")
    r.add_argument("--config", default=None, help="Path to local JSON config snapshot used for this run")
    r.add_argument("--auto-import", action="store_true", help="Automatically push & import --config into GameNative via uiautomator before launching")
    r.add_argument("--game-name", default=None, help="Exact game title in GameNative UI for --auto-import (e.g. Portal)")
    r.add_argument("--exec-args", default=None, help="Optional --es exec_args override")
    r.add_argument("--warmup", type=int, default=12, help="Settle seconds after render starts (or total warmup if --no-wait-for-render)")
    r.add_argument("--wait-for-render", action=argparse.BooleanOptionalAction, default=True, help="Auto-detect when XServer/PowerControl begins steady rendering before warmup settle")
    r.add_argument("--max-wait", type=int, default=90, help="Max seconds to wait for render start when --wait-for-render is on")
    r.add_argument("--duration", type=int, default=25, help="Measurement window seconds (default 25)")
    r.add_argument("--force-stop-before", action="store_true", help="Force-stop GameNative before launching")
    r.add_argument("--stop-after", action="store_true", help="Force-stop GameNative after capture")
    r.add_argument("--skip-cooldown", action="store_true", help="Skip thermal cooldown gate")
    r.add_argument("--max-thermal-status", type=int, default=1, help="Max Android thermal status (default 1)")
    r.add_argument("--max-soc-c", type=float, default=42.0, help="Max soc_therm temp in C (default 42)")
    r.add_argument("--max-battery-c", type=float, default=38.0, help="Max battery temp in C (default 38)")
    r.add_argument("--cooldown-timeout", type=int, default=180, help="Cooldown wait timeout in s")
    r.add_argument("--no-perfetto", action="store_true", help="Disable Perfetto trace capture")
    r.add_argument("--no-analyze", action="store_true", help="Skip automatic post-run analysis")
    r.set_defaults(func=cmd_run)

    a = sub.add_parser("attach", help="Profile an already-running GameNative game immediately")
    a.add_argument("--game", default="portal", help="Game name")
    a.add_argument("--label", required=True, help="Run label")
    a.add_argument("--config", default=None, help="Path to local JSON config snapshot")
    a.add_argument("--delay", type=int, default=0, help="Delay seconds before capture starts")
    a.add_argument("--duration", type=int, default=25, help="Measurement window seconds (default 25)")
    a.add_argument("--no-perfetto", action="store_true", help="Disable Perfetto trace capture")
    a.add_argument("--no-analyze", action="store_true", help="Skip automatic post-run analysis")
    a.set_defaults(func=cmd_attach)

    s = sub.add_parser("sweep", help="Hands-free multi-config sweep with auto-import, cooldown gate, and comparison table")
    s.add_argument("--game", default="portal", help="Game key (e.g. portal)")
    s.add_argument("--game-name", default=None, help="Exact game title in GameNative UI (e.g. Portal)")
    s.add_argument("--app-id", type=int, default=None)
    s.add_argument("--source", default=None)
    s.add_argument("--configs", nargs="+", type=Path, required=True, help="List of JSON configs to test in sequence")
    s.add_argument("--prefix", default="sweep", help="Label prefix (e.g. escape02)")
    s.add_argument("--exec-args", default=None, help="Shared --es exec_args for repeatable scene")
    s.add_argument("--warmup", type=int, default=12)
    s.add_argument("--wait-for-render", action=argparse.BooleanOptionalAction, default=True)
    s.add_argument("--max-wait", type=int, default=90)
    s.add_argument("--duration", type=int, default=25)
    s.add_argument("--skip-cooldown", action="store_true")
    s.add_argument("--max-thermal-status", type=int, default=1)
    s.add_argument("--max-soc-c", type=float, default=42.0)
    s.add_argument("--max-battery-c", type=float, default=38.0)
    s.add_argument("--cooldown-timeout", type=int, default=180)
    s.add_argument("--no-perfetto", action="store_true")
    s.set_defaults(func=cmd_sweep)

    return p


def cmd_sweep(args: argparse.Namespace) -> int:
    import analyze

    completed_dirs: List[Path] = []
    for idx, cfg in enumerate(args.configs, 1):
        label = f"{args.prefix}_{cfg.stem}"
        print(f"\n{'#' * 72}\n[sweep {idx}/{len(args.configs)}] Config: {cfg.name} -> label={label}\n{'#' * 72}")
        run_args = argparse.Namespace(
            serial=args.serial,
            game=args.game,
            game_name=args.game_name,
            app_id=args.app_id,
            source=args.source,
            label=label,
            config=str(cfg),
            auto_import=True,
            exec_args=args.exec_args,
            warmup=args.warmup,
            wait_for_render=args.wait_for_render,
            max_wait=args.max_wait,
            duration=args.duration,
            force_stop_before=False,
            stop_after=True,
            skip_cooldown=args.skip_cooldown,
            max_thermal_status=args.max_thermal_status,
            max_soc_c=args.max_soc_c,
            max_battery_c=args.max_battery_c,
            cooldown_timeout=args.cooldown_timeout,
            no_perfetto=args.no_perfetto,
            no_analyze=False,
        )
        before = set(RUNS_DIR.glob("*")) if RUNS_DIR.exists() else set()
        rc = cmd_run(run_args)
        if rc != 0:
            print(f"[sweep] Run failed for {cfg.name} (rc={rc})")
        after = set(RUNS_DIR.glob("*")) if RUNS_DIR.exists() else set()
        new_dirs = sorted(after - before)
        if new_dirs:
            completed_dirs.append(new_dirs[-1])

    if completed_dirs:
        print(f"\n{'=' * 72}\nSWEEP COMPARISON ({len(completed_dirs)} runs)\n{'=' * 72}")
        analyze.compare_runs(completed_dirs)
    return 0


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
