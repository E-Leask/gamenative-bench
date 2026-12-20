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

---

## PEAK (`STEAM_3527290`) Benchmark Results & Recommended Config (Pixel 10)

**Test Environment:** Google Pixel 10 (Tensor G5 / PowerVR DXT-48-1536), Android 17, GameNative `v1.4.2` (`proton-11.0-3-arm64ec-2`, FEXCore `2611-gn-13` `EXTREME`, `wrapper-gamenative`, Unity `6000.3.15f1`).

### Tested Progression (Container + In-Game Settings)
| Run | Scene / Settings | Avg FPS | 1% Low | p50 / p95 ms | Max Spike | Draw Calls / Passes / Barriers | GPU Load |
|---|---|---:|---:|---|---:|---|---:|
| `baseline` | Photon modal (720p, default High, `1.11.1-sarek`, `bcnCache=0`) | `9.43` | `7.97` | `104.0 / 107.7` | `215 ms` | `~2,820 / 40 / 38` | `100%` |
| `v1_vulkan` | `-force-vulkan` + `maxDeviceMemory=4096` + `mailbox` | `0.00` | — | Deadlock | — | Black screen on first scene load | — |
| `v3_540p` | Photon modal (`960×540`, default High) | `9.67` | `8.33` | `102.3 / 104.7` | `164 ms` | Proved default High is pass/barrier-bound | `100%` |
| `v4_bcn_cache` | Photon modal (`bcnEmulationCache=1`, `cpuList=2..7`) | `9.72` | `8.90` | `101.9 / 105.3` | `177 ms` | `2,820 / 40 / 38` (`-7.5%` CPU, `-150 MB` VRAM) | `100%` |
| `v5_dxvk26` / `v6_vkd3d` | `dxvk 2.6.1-gplasync` / `vkd3d 2.14.1` (fell back to D3D11) | `9.55`–`9.66` | `8.27`–`8.81` | `102.4 / 107.7` | `184–254 ms` | Same D3D11 Unity pass wall | `100%` |
| `lobby_default` | 3D Airport Lobby (Gate 7, default High) | `8.78` | `8.74` | `114.0 / 115.5` | `119 ms` | `3,990 / 49 / 108` | `100%` |
| `lobby_low` | Airport Lobby (**World Low**, **Shadows/AO Off/Low**) | `13.93` | `13.87` | `71.9 / 72.9` | `78 ms` | `2,754 / 47 / 104` (**+59% FPS**) | `100%` |
| `lobby_render_low` | Airport Lobby + **Render Quality Low** (`v6_vkd3d`) | `37.32` | `31.59` | `24.7 / 37.6` | `223 ms` | `2,691 / 46 / 103` (**4.25× baseline**) | `86%` |
| `lobby_render_low_perf_cores` | Airport Lobby + `peak_v4_bcn_cache.json` (`1.11.1-sarek` + `bcnCache=1`) | **`41.26`** | **`37.13`** | **`22.4 / 34.2`** | **`127 ms`** | `2,750 / 52 / 49` (**barriers halved, -800 MB RAM**) | **`79%`** |
| `shore_gameplay` | **Shore Island** (`1280×720`, Low settings, `v4_bcn_cache`, ambient) | `21.15` | `17.64` | `41.9 / 71.7` | `276 ms` | `2,070 / 37 / 40` (`Thermal Status: 1`, `PRIME` avg `1913 MHz`) | `87%` |
| `shore_540p` | **Shore Island** (`960×540`, Low settings, [`peak_v7_540p.json`](configs/peak_v7_540p.json), **active cooling / ice pack**) | `23.18` | `21.79` | `41.6 / 51.8` | `83 ms` | `2,460 / 37 / 40` (`Thermal Status: 0`, `PRIME` avg `2947 MHz` — **gain was thermal headroom, not 540p**) | `98%` |

### Key Bottleneck Findings
- **In-game settings unlock 4.7× FPS:** At fresh-install defaults, Unity 6 URP submits **3,990 draw calls / 49 render passes / 108 barriers** per frame (`8.78 FPS`, `GPU: 100%`)—completely drowning PowerVR's tile-based GPU regardless of container settings. Dropping **World Quality → Low**, **Shadow Distance → Off/Low**, **Ambient Occlusion → Off**, **Texture Quality → Low/Medium**, and **Render Quality → Low** unlocked **`41.26 FPS`** in the lobby and **`21–23 FPS`** on the heavy outdoor Shore.
- **Container tuning cut barriers in half & freed 800 MB RAM:** Using `dxvk 1.11.1-sarek` + `bcnEmulationCache=1` halved Vulkan barriers (`103 → 49`) and cut peak GPU RAM by **800 MB** (`3.29 → 2.48 GB`) vs. `vkd3d` fallback.
- **540p vs. 720p & Thermal Sensitivity:** `shore_540p` ran with active cooling (ice pack), which kept `Thermal Status: 0` and held `PRIME (cpu7)` at **`2947 MHz` vs. `1913 MHz`** (+54% clock). Median frametime barely moved (`41.89 ms → 41.60 ms`, `-0.29 ms`) because PEAK's in-game `Render Quality = Low` already scales the internal render target (and its UI still showed `720p`). Thus the `+24%` 1% low / `3.3×` spike reduction came from **preventing thermal throttling**, not `960×540` — keeping `1280×720` preserves sharper UI/text for essentially zero p50 cost.
- **Avoid on PEAK / PowerVR:** `-force-vulkan`, `maxDeviceMemory=4096` in `graphicsDriverConfig`, and `rendererPresentMode=mailbox` caused first-frame black-screen deadlocks; stick with **D3D11 (`dxvk 1.11.1-sarek`) + `rendererPresentMode=fifo` + `maxDeviceMemory=0`**.
- **Offline mode note:** `steamType: "headless"` does not authenticate with Photon's live servers (`ReturnCode: 32755`); click **`PLAY OFFLINE`** for solo runs.

### Recommended Config for PEAK
- **Container JSON:** [`configs/peak_recommended_720p.json`](configs/peak_recommended_720p.json) (`1280×720`, `dxvk 1.11.1-sarek`, `bcnEmulationCache=1`, `cpuList=2,3,4,5,6,7`, `FEXCore EXTREME`, `fifo`, `DXVK_HUD` disabled for clean play).
- **Required In-Game Settings:** **World Quality = Low**, **Render Quality = Low**, **Shadow Distance = Off/Low**, **AO = Off**, **Texture Quality = Low/Medium**. *(Because Shore stability is strongly sensitive to battery/SoC thermals above ~40°C, active cooling or keeping battery temps down prevents `PRIME` clock throttling and cuts worst-case frame spikes by ~3×.)*

---

## Stardew Valley (`STEAM_413150`) Benchmark Results & Recommended Config (Pixel 10)

**Test Environment:** Google Pixel 10 (Tensor G5 / PowerVR DXT-48-1536), Android 17, GameNative `v1.4.2` (`proton-11.0-3-arm64ec-2`, FEXCore `2611-gn-13`, `wrapper-gamenative`, `wined3d` + Zink OpenGL).

Despite GameNative's `Unreliable` badge, Stardew Valley ran stably across title screen, real save loading (`Fall Tue 23`, rainy Pelican Town), audio, controls, and active gameplay with **zero crashes or visual glitches** once `WINEDLLOVERRIDES=icu=n` was in place.

### Tested Config Progression (Rainy Pelican Town Save)
| Run | Config | Avg FPS | 1% Low | p50 / p95 ms | Max Spike | Slow % | Main CPU | Zink `zfq0` | Peak SoC |
|---|---|---:|---:|---|---:|---:|---:|---:|---:|
| `farm_baseline` | [`stardew_baseline.json`](configs/stardew_baseline.json) (`Mali-G715` preset: `cpuList=1..7`, `FEXCore INTERMEDIATE`, `ahb`, `4096`, `bcnCache=0`) | `58.39` | `55.67` | `16.6 / 22.0` | `116.4 ms` | `1.55%` | `58.0%` | `12.7%` | `41.6°C` |
| `farm_v1_perf_cores` | [`stardew_v1_perf_cores.json`](configs/stardew_v1_perf_cores.json) (`cpuList=2..7`, `FEXCore PERFORMANCE`, `bcnCache=1`, `resourceType=auto`, `maxDeviceMemory=0`, `mesa_glthread=true`, `fifo`) | **`59.00`** | **`57.30`** | `16.6 / 21.9` | **`77.4 ms`** | `1.17%` | `50.7%` | **`9.4%`** | `42.1°C` |
| `farm_v2_mailbox_noglthread` | [`stardew_v2_mailbox_noglthread.json`](configs/stardew_v2_mailbox_noglthread.json) (`mailbox` + `presentMode=immediate` + `mesa_glthread=false`) | `58.50` | `53.52` | `16.7 / 21.2` | `155.9 ms` | `1.02%` | `48.1%` | `9.8%` | `41.7°C` |

### Key Findings & Recommended Config
- **Clear winner:** [`configs/stardew_v1_perf_cores.json`](configs/stardew_v1_perf_cores.json) — highest average FPS (**`59.00`**), highest 1% low (**`57.30`**), **-34% lower worst-case spike** (`116.4 → 77.4 ms`), **-25% fewer slow frames**, **-7.3% main-thread CPU**, and **-26% Zink queue CPU** (`Thermal Status: 0`, `~795 MB` GPU RAM).
- **Keep `WINEDLLOVERRIDES=icu=n` + `mesa_glthread=true` + `fifo`:** Disabling `mesa_glthread` and switching to `mailbox`/`immediate` doubled max frame spikes (`77.4 → 155.9 ms`) and dropped 1% lows (`57.3 → 53.5 FPS`).
