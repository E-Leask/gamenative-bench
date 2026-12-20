# GameNative Bench (`gamenative-bench`)

Automated ADB benchmarking, Spark-style Perfetto bottleneck profiling, and hands-free container config tuning for **[GameNative](https://github.com/utkarshdalal/GameNative)** on Android (built and tested on **Pixel 10 / Tensor G5 / PowerVR DXT-48-1536**).

## What It Does
Recreates an iterative **profile → diagnose → tweak config → re-benchmark** loop over ADB without root or rebuilding the APK:

1. **Hands-free config import/export (`ui_config.py`)** — Uses Android `uiautomator` XML selectors to push/import or export GameNative container JSONs on stock `v1.4.x` releases (working around the v1.4.2 `--es container_config` intent-override reload bug).
2. **Automated launch & dynamic warmup (`bench.py`)** — Enforces a thermal cooldown gate, launches via `app.gamenative.LAUNCH_GAME` (with optional repeatable `--exec-args`, e.g. Source engine `+map escape_02`), waits dynamically for XServer + steady PowerControl frames, then records:
   - **Perfetto trace** (`trace.pftrace`): CPU scheduling, thread states (`Running` / `Runnable` / `D` / `S`), LITTLE (`cpu0–1`) vs. MID (`cpu2–6`) vs. PRIME (`cpu7`) core residency, CPU clocks, GPU memory/counters, and SurfaceFlinger FrameTimeline.
   - **GameNative PowerControl JSONL** (`/sdcard/Android/data/app.gamenative/files/powercontrol/metrics-*.jsonl`).
   - **SurfaceFlinger** `--latency` & `--timestats`.
   - **Thermals & battery** (`dumpsys thermalservice` + `dumpsys battery`).
   - **Timed screenshots** (`shot_t1.png`, `shot_t2.png`) with pure-Python PNG visual health checks (`BLACK_SCREEN` / `FROZEN_OR_STATIC`) + full `logcat.txt`.
3. **Spark-style bottleneck analyzer (`analyze.py`)** — Queries `trace.pftrace` with Perfetto's `trace_processor_shell` (SQL) to pinpoint single-core caps, LITTLE-core spill, DXVK/swapchain runqueue contention, background CPU hogs, thermal throttling, and Vulkan/FEX/Wine errors — plus `analyze.py compare` side-by-side tables.
4. **Validated config generator (`config_gen.py`)** — Generates clean diffed GameNative container JSON variants (syncing top-level keys, `extraData`, `envVars`, `graphicsDriverConfig`, and `dxwrapperConfig`).

## Prerequisites
- Python 3.10+ (standard library only — zero `pip` packages required)
- `adb` connected to your Android device (`adb devices`)
- Perfetto `trace_processor_shell` (installed via `./setup.sh`)

```bash
./setup.sh
```

## Quick Start

### 1. Export a Game's Current Baseline Config Hands-Free
```bash
python3 ui_config.py export --game-name "Portal" --out configs/portal_live_baseline.json
```

### 2. Generate a Targeted Config Variant
```bash
python3 config_gen.py \
  --base configs/portal_live_baseline.json \
  --out configs/portal_v1_perf_cores.json \
  --cpu-list 2,3,4,5,6,7 \
  --show-fps true \
  --gfx-set bcnEmulationCache=1 \
  --dxvk-set asyncCache=1 \
  --strip-non-powervr-env
```

### 3. Run a Single Benchmark (with Auto-Import)
```bash
python3 bench.py run \
  --game portal --game-name "Portal" \
  --label escape02_v2_uncapped \
  --config configs/portal_v2_uncapped.json \
  --auto-import \
  --exec-args "-game portal -novid +map escape_02" \
  --warmup 10 --duration 25 --stop-after
```

### 4. Run a Hands-Free Multi-Config Sweep
```bash
python3 bench.py sweep \
  --game portal --game-name "Portal" \
  --prefix escape02 \
  --exec-args "-game portal -novid +map escape_02" \
  --configs configs/portal_v1_perf_cores.json configs/portal_v2_uncapped.json
```

### 5. Attach to Any Already-Running Game Scene
```bash
python3 bench.py attach --game mygame --label boss_fight --duration 25
```

### 6. Compare Runs Side-by-Side
```bash
python3 analyze.py compare
```
