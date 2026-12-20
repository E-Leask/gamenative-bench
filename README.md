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

---

## Portal (`STEAM_400`) Benchmark Results & Recommended Config (Pixel 10)

**Test Environment:** Google Pixel 10 (`frankel`, Tensor G5 — 2× LITTLE `cpu0–1` cap `207`, 5× MID `cpu2–6` cap `824`, 1× PRIME `cpu7` cap `1024`), PowerVR D-Series DXT-48-1536, Android 17, GameNative `v1.4.2` (`proton-11.0-3-arm64ec-2`, FEXCore `2611-gn-13`, `wrapper-gamenative`, `dxvk-async-1.10.3`).

### Tested Config Progression
| Run | Config | Map / Stress | Avg FPS | p95 ms | Max Spike | Slow Frames | Peak SoC |
|---|---|---|---:|---:|---:|---:|---:|
| `chamber00_baseline` | [`portal_live_baseline.json`](configs/portal_live_baseline.json) (`cpuList=0..7`, `fifo`, 720p) | `testchmb_a_00` | 60.00 | 24.08 | 35.26 ms | **2.85%** | 36.5°C |
| `chamber00_v1_perf_cores` | [`portal_v1_perf_cores.json`](configs/portal_v1_perf_cores.json) (`cpuList=2..7`, BCn+async cache, 720p) | `testchmb_a_00` | 60.01 | 21.58 | 29.59 ms | **0.28%** | 33.9°C |
| `escape02_v2_immediate` | [`portal_v2_uncapped.json`](configs/portal_v2_uncapped.json) (`presentMode=immediate`, `fifo`, 720p) | `escape_02` (`+mat_vsync 0 +fps_max 0`) | 60.00 | 20.63 | 49.79 ms | **0.31%** | 38.4°C |
| `escape02_v2_mailbox` | [`portal_v2_uncapped.json`](configs/portal_v2_uncapped.json) (`rendererPresentMode=mailbox`, 720p) | `escape_02` (`+mat_vsync 0 +fps_max 0`) | 60.01 | 20.74 | **28.85 ms** | **0.27%** | 38.9°C |
| `ch19_v4_1080p_120hz_msaa4` | [`portal_v4_1080p_hud_uncapped.json`](configs/portal_v4_1080p_hud_uncapped.json) (1080p, `mailbox`, `DXVK_HUD`) | `testchmb_a_15` (`+mat_antialias 4 +mat_forceaniso 16 +mat_hdr_level 2`, 120 Hz) | 59.99 | **20.29** | 31.20 ms | **0.14%** | 40.0°C |

### Key Bottleneck Findings (Perfetto + `DXVK_HUD`)
- **Primary stutter source fixed (`2.85% → 0.14%–0.28%` slow frames):** On the default GameNative preset (auto-matched to `Mali-G715` with `cpuList=0,1,2,3,4,5,6,7`), DXVK worker threads (`dxvk-submit`, `dxvk-cs`, `dxvk-queue`, `WSI swapchain q`) spilled **21%–31%** of their runtime onto the slow LITTLE cores (`cpu0–1`), causing `dxvk-queue` to spend ~47% of active time queued in `Runnable`. Pinning `cpuList` & `cpuListWoW64` to **`2,3,4,5,6,7`** dropped DXVK LITTLE-core residency to **`0.0%`**, cut DXVK CPU time by **16%–27%**, reduced overall CPU usage (`48.6% → 44.4%`), and ran **2.6°C cooler**.
- **GPU headroom at 1080p:** `DXVK_HUD=fps,frametimes,gpuload` confirmed PowerVR DXT-48-1536 sat at only **64% GPU load** at `1920x1080` + 4× MSAA + 16× AF + HDR (`Thermal Status: 0`, `40.0°C` SoC).
- **FIFO vs. Mailbox:** Switching `rendererPresentMode` to `mailbox` + `presentMode=immediate` + `disablePresentWait=1` cut worst-case frame spikes nearly in half (`49.8 ms → 28.9 ms`). GameNative's `PresentPacer-CP` thread (`sfCompatMode: true`) still paces final presentation to 60 Hz.
- **GameNative `v1.4.2` import quirk:** GameNative's JSON importer ignores `rendererPresentMode` (leaving it on `fifo`). After importing manually, also set **Edit container → Graphics → Renderer Present Mode → `mailbox`** (or use `ui_config.py import`, which syncs it automatically).

### Recommended Configs
- **Best Overall (1080p, clean play):** [`configs/portal_v3_1080p_uncapped.json`](configs/portal_v3_1080p_uncapped.json) — identical to our best-performing `v4` run (`cpuList=2,3,4,5,6,7`, `1920x1080`, `mailbox` + `immediate`, `bcnEmulationCache=1`, `asyncCache=1`, `DXVK_CONFIG=d3d9.presentInterval=0;dxgi.syncInterval=0`), without the on-screen `DXVK_HUD` overlay.
- **Best Battery / Cooler Alternative (720p):** [`configs/portal_v2_uncapped.json`](configs/portal_v2_uncapped.json) — same CPU/DXVK/PowerVR optimizations at `1280x720` for lower power draw and temps.
