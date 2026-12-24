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

## Repository Layout & Benchmark Harness

The benchmark harness is self-contained in this repository (Python 3 standard library + ADB + Perfetto):

| Path | Role in the Harness |
|---|---|
| [`bench.py`](bench.py) | Main CLI runner (`run`, `attach`, `sweep`): thermal cooldown gate, game launch via `app.gamenative.LAUNCH_GAME`, dynamic warmup, timed capture window, and auto-analysis |
| [`lib_adb.py`](lib_adb.py) | ADB helpers: Perfetto trace runner (`perfetto --txt -c -`), SurfaceFlinger `--latency`/`--timestats` (with Android 17 `RequestedLayerState` unwrapping), thermal/battery polling, PowerControl JSONL pull, and pure-Python PNG diffing (`BLACK_SCREEN` / `FROZEN_OR_STATIC`) |
| [`analyze.py`](analyze.py) | Spark-style Perfetto bottleneck analyzer: queries `trace.pftrace` via `bin/trace_processor_shell` (SQL) for top threads, LITTLE (`cpu0–1`) / MID (`cpu2–6`) / PRIME (`cpu7`) residency, Runnable contention, GPU counters, logs, and `analyze.py compare` side-by-side tables |
| [`ui_config.py`](ui_config.py) | Hands-free `uiautomator` XML automation to import/export GameNative container JSONs and sync `Renderer Present Mode` on stock non-root APKs |
| [`config_gen.py`](config_gen.py) | Generates validated diffed GameNative container JSON variants (`--cpu-list`, `--gfx-set`, `--dxvk-set`, `--fex-version`, `--renderer-present-mode`, etc.) |
| [`setup.sh`](setup.sh) | Downloads and extracts the ARM64 Perfetto `trace_processor_shell` binary into `bin/` |
| [`configs/`](configs/) | Exported baseline, intermediate A/B, and clean recommended container JSONs (plus UE4 `Engine.ini` overrides for Deep Rock Galactic) |
| [`GAMENATIVE_BUGS.md`](GAMENATIVE_BUGS.md) | Copy-paste-ready list of verified GameNative `v1.4.2` / Pixel 10 bugs, tombstones, logs, and workarounds |
| `bin/`, `runs/` *(gitignored)* | Local `trace_processor_shell` binary and raw per-run outputs (`trace.pftrace`, screenshots, `logcat.txt`, `powercontrol_metrics.jsonl`, `report.md`) |

### Capture Flow
```text
config_gen.py -> ui_config.py (import) -> bench.py (launch/attach + Perfetto + PowerControl + SF + PNGs) -> analyze.py (SQL report + verdict) -> iterate
```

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

---

## Deep Rock Galactic (`STEAM_548430`) Crash Diagnosis, Benchmark Results & Recommended Config (Pixel 10)

**Test Environment:** Google Pixel 10 (Tensor G5 / PowerVR DXT-48-1536), Android 17, GameNative `v1.4.2` (`proton-11.0-3-arm64ec-2`, FEXCore `2611-gn-13`, `wrapper-gamenative`, Unreal Engine 4 / `FSD-Win64-Shipping.exe`).

### Three Root-Cause Fixes Required on Pixel 10 / PowerVR
1. **100% reproducible crash loading into the Space Rig (`winegstreamer`):**
   - Capturing `wine_debug.log` (via GameNative **Settings → Enable Wine Debug Logs**) caught the exact fatal abort on Space Rig load:
     ```text
     ** (wine): ERROR **: video meta uses 1008x800 instead of 1000x800
     ```
   - DRG plays a `1000×800` video on Space Rig monitors through `mfplat.dll → winegstreamer.dll`. H.264 pads non-mod16 widths to `1008×800`, triggering a fatal `g_error()` inside `winegstreamer`.
   - **Fix:** Add **`WINEDLLOVERRIDES=winegstreamer=d`** to `envVars` (skips the monitor video cleanly with zero crashes).
2. **Black tile/block screen corruption on upstream DXVK (`2.4.1-gplasync`):**
   - Upstream `DXVK 2.4.1-gplasync` produced black horizontal tile artifacts across the viewport on PowerVR (`parse PVRIC info failed`) and higher Vulkan barrier counts (`192–198`).
   - **Fix:** Use **`DXVK 1.11.1-sarek`** + PowerVR-matched `graphicsDriverConfig` (`exposedDeviceExtensions=all`, `adrenotoolsTurnip=0`, `presentMode=immediate`, `bcnEmulationCache=1`, stripping Mali/Turnip `TU_DEBUG` & `WRAPPER_MAX_IMAGE_COUNT=0`). Eliminated all artifacts and cut barriers by **-36%**.
3. **~1 m object pop-in / invisible Space Rig props (PowerVR broken hardware occlusion queries):**
   - PowerVR's Vulkan driver returns `0` / desynced results for UE4's default D3D11 hardware occlusion queries (`VK_QUERY_TYPE_OCCLUSION`), hiding every small prop/terminal/wall panel until the camera steps within ~1 m of its bounding box.
   - Disabling occlusion entirely (`r.AllowOcclusionQueries=0`) fixed visibility 100% but **tripled draw calls** (`1,862 → 5,605`, dropping FPS to `14.11`).
   - **Fix:** Force UE4's shader-based **Hierarchical Z-Buffer (HZB)** occlusion (`r.AllowOcclusionQueries=1` + **`r.HZBOcclusion=2`**) in `FSD/Saved/Config/WindowsNoEditor/Engine.ini` (via GameNative **Options → Import Files**). This completely bypasses PowerVR hardware occlusion queries, fixes all pop-in, and cuts draw calls by **-62%** (`5,605 → 2,142`) for a **2.13× FPS jump**. Adding `r.VolumetricFog=0`, `r.AmbientOcclusionLevels=0`, `r.Shadow.MaxCSMResolution=512`, and `r.ViewDistanceScale=0.7` cut render passes by another **-27%** (`81 → 59`) and broke the `33.3 ms` VSync cliff.

### Tested Progression (Space Rig)
| Run | Config / Scene | Avg FPS | 1% Low | p50 / p95 ms | Max Spike | Draw Calls / Passes | GPU Load | Visuals / Notes |
|---|---|---:|---:|---|---:|---|---:|---|
| `title_baseline` | [`drg_baseline.json`](configs/drg_baseline.json) (`Mali-G615` preset, `async-1.10.3`, `cpuList=0..7`) | `44.76` | — | `22.1 / —` | — | — | — | `ModioBackground` burned `43%` CPU; crashed on Space Rig (`winegstreamer`) |
| `title_v1_fex_nomodio` | [`drg_v1_fex_nomodio.json`](configs/drg_v1_fex_nomodio.json) (`-dx11 -disablemodding`, `cpuList=2..7`, `FEXCore PERFORMANCE`) | `44.84` | — | `22.1 / —` | — | `77 / 45` | `92%` | Killed `ModioBackground` (`0%`), `0%` LITTLE spill, `-2.1°C` cooler; still hit `winegstreamer` crash |
| `spacerig_v2` | [`drg_v2_dxvk24_stable.json`](configs/drg_v2_dxvk24_stable.json) (`DXVK 2.4.1-gplasync`, High/Ultra) | `22.46` | `22.07` | `43.7 / 47.1` | `82.4 ms` | `2,203 / 65` | `100%` | Heavy **black tile corruption** + **~1 m pop-in** |
| `spacerig_v4` | [`drg_v4_sarek_nogst.json`](configs/drg_v4_sarek_nogst.json) (`1.11.1-sarek` + `winegstreamer=d`, High/Ultra) | `22.98` | `15.48` | `41.9 / 44.6` | `742 ms` | `1,862 / 69` | `100%` | **0 crashes**, **0 black tiles**, barriers `-36%`; still ~1 m pop-in |
| `spacerig_v4_low` | `v4` + Low settings + `r.AllowOcclusionQueries=0` ([`drg_Engine.ini`](configs/drg_Engine.ini)) | `14.11` | `12.87` | `70.4 / 74.9` | `138.2 ms` | `5,605 / 149` | `95–100%` | **100% clean visuals**; draw calls 3× with occlusion off (+ thermal throttle) |
| `spacerig_hzb` | `v4` + Low settings + **`r.HZBOcclusion=2`** ([`drg_Engine_hzb.ini`](configs/drg_Engine_hzb.ini), cabin view) | **`30.00`** | **`28.56`** | **`31.2 / 42.9`** | `126.9 ms` | **`2,142 / 59`** | `89–96%` | **+113% FPS (`2.13×`)**, `-62%` draw calls, zero pop-in, `0/622` SF missed |
| `spacerig_hzb_walk` | `v4` + `r.HZBOcclusion=2` (active walk across open Space Rig + ladder) | `27.83` | `23.75` | `36.1 / 44.9` | `129.2 ms` | `894–2,263 / 50–82` | `86–98%` | Smooth full-distance rendering across entire bay (`0/578` SF missed) |
| `spacerig_v5_fsr2_extreme` | [`drg_v5_fex_extreme.json`](configs/drg_v5_fex_extreme.json) (`FEXCore EXTREME`, **AMD FSR 2 Balanced**, Low Textures, **worst-case 3-story bay corner**) | `24.50` | `20.14` | `34.0 / 66.3` | `219.9 ms` | `3,289 / 81` | `86–91%` | Lower CPU (`82% → 65%`) & BIG temp (`59°C`), but `34.0 ms` hit `fifo` `66 ms` VSync cliff |
| `spacerig_v6_mailbox` | [`drg_v6_extreme_mailbox.json`](configs/drg_v6_extreme_mailbox.json) (`mailbox` + [`drg_Engine_hzb_perf.ini`](configs/drg_Engine_hzb_perf.ini), **same worst-case corner**) | **`29.07`** | **`27.10`** | **`31.7 / 48.0`** | **`139.0 ms`** | `3,287 / 57–73` | `89–90%` | **`+34.6%` 1% low**, `-27.5%` p95, `0/618` SF missed, survived app-switch resume cleanly |

### Recommended Config for Deep Rock Galactic
1. **Container JSON:** [`configs/drg_recommended.json`](configs/drg_recommended.json) — `1280×720`, **`DXVK 1.11.1-sarek`**, PowerVR wrapper config (`exposedDeviceExtensions=all`, `bcnEmulationCache=1`), **`WINEDLLOVERRIDES=winegstreamer=d`**, **`FEXCore 2611-gn-13` (`EXTREME`)**, `cpuList=2,3,4,5,6,7`, **`rendererPresentMode=mailbox`**, exec args `-dx11 -disablemodding -nosplash`, `DXVK_HUD` disabled. *(Remember to verify **Edit container → Graphics → Renderer Present Mode → `mailbox`** if importing manually.)*
2. **Required `Engine.ini`:** Copy [`configs/drg_Engine_hzb_perf.ini`](configs/drg_Engine_hzb_perf.ini) as `Engine.ini` into `Game Directory\FSD\Saved\Config\WindowsNoEditor\` via GameNative's **Options → Import Files** (enables `r.HZBOcclusion=2` and trims `VolumetricFog`, `AmbientOcclusionLevels`, `Shadow.MaxCSMResolution`, `ViewDistanceScale`).
3. **Recommended In-Game Graphics Settings:** **Upscaling = AMD FSR 2 (Balanced)**, **Shadow Quality / Effects / Post Processing / Texture Resolution / AA Quality / Ragdoll Lifetime = Low**, **View Distance = Medium**, **Bloom = Off**.

---

## Friends vs Friends (`STEAM_1785150`) Benchmark Results & Recommended Config (Pixel 10)

**Test Environment:** Google Pixel 10 (Tensor G5 / PowerVR DXT-48-1536), Android 17, GameNative `v1.4.2` (updated `2026-12-22` build — fixed the Android 17 `SIGSYS` syscall `99` EAC bug in `linuxfex-hybrid/fex-bionic/FEX`!), Unity + Easy Anti-Cheat (**EAC ON**).

### Root-Cause Fixes Required on Pixel 10 / PowerVR
1. **EAC `SIGSYS` syscall `99` crash (earlier `v1.4.2` build):** Fixed upstream in the Dec 22 `v1.4.2` update — `EACLauncher.exe` (`301`) and `linuxfex-hybrid/fex-bionic/FEX` now boot cleanly into online lobbies with Easy Anti-Cheat enabled.
2. **Mali-G57 auto-match (`maxDeviceMemory=4096`) & OOM / intro cutscene black screen:** Stock baseline auto-matched `Mali-G57` (`maxDeviceMemory=4096`, `dxvk async-1.10.3`, `disableEpicOverlay: false`). After company logos, EOS's Chromium/CEF overlay triggered an Android `mem-pressure-event` OOM storm and intro video playback black-screened.
   - **Fix:** **`maxDeviceMemory=0`** + **`DXVK 1.11.1-sarek`** + **`bcnEmulationCache=1`** + **`cpuList=2,3,4,5,6,7`** + **`disableEpicOverlay: true`** + **`WINEDLLOVERRIDES=winegstreamer=d`**. Boots cleanly with zero crashes across 8+ minute live sessions.
3. **Pixel-fill-rate bottleneck (`19.3 FPS` at `100%` Render Scale) → `~2×` FPS:** Even on `Very Low` with only `680` draw calls, stylized fullscreen post-processing shaders pegged PowerVR at **`GPU: 89–100%`** (`49.6 ms` p50). Dropping in-game **Render Scale `100% → 70%`** (keeping `1280×720` container resolution so cards/HUD stay sharp) doubled lobby FPS to **`36–40 FPS`** and pushed 1v1/2v2 matches to **`44–54 FPS`**.
4. **3v3 single-core combat dips → `+20–30%` FPS via `FEXCore EXTREME` + `mailbox`:** At `70%` Render Scale, live combat shifted to single-core CPU (`Friends vs Friends` main thread at `73.8%` wall on `PRIME`, `0.0%` LITTLE spill). Upgrading `FEXCore INTERMEDIATE → EXTREME` + `rendererPresentMode: fifo → mailbox` lifted sustained 3v3 FPS from **`26.4–35.9` → `33.6–38.4 FPS`** and cut 3v3 `p95` frame times by **`-25% to -30%`** (`44–62 ms → 33–43 ms`).

### Tested Progression (EAC ON)
| Run | Config / Scene | Avg / Steady FPS | 1% Low | p50 / p95 ms | Draw Calls / Passes | GPU / Notes |
|---|---|---:|---:|---|---:|---|
| `baseline` | [`fvf_baseline.json`](configs/fvf_baseline.json) (`Mali-G57`, `maxDeviceMemory=4096`, `disableEpicOverlay=false`) | Crash / OOM | — | — | — | Black screen after logos (`mem-pressure-event` OOM storm) |
| `lobby_v2` | [`fvf_v2_noeos_nogst.json`](configs/fvf_v2_noeos_nogst.json) (`1.11.1-sarek`, `disableEpicOverlay=true`, `winegstreamer=d`, **Very Low, 100% Scale**) | `19.34` | `16.60` | `49.6 / 66.9` | `680 / 42` | `GPU: 89–100%`, `3.49 GB` VRAM, `0` crashes, `0` Vulkan errors |
| `v2_70pct_session` | `v2` (`fifo`, `FEXCore INTERMEDIATE`) + **70% Render Scale** (8 min session) | **`36–40`** lobby / **`44–54`** 1v1–2v2 / `26–36` 3v3 | — | `17–35 / 25–62` | — | **`~2×` FPS jump** purely from `Render Scale 100% → 70%` |
| `fvf_v3_real` (2v2 combat) | `v2` + **70% Render Scale** (Perfetto live 2v2 combat) | `34.12` (`35.91` med) | `20.01` | `24.8 / 51.4` | `276–435 / 41–42` | `0.0%` LITTLE spill; combat dips hit `GPU: 52%` / CPU main thread `73.8%` |
| `fvf_v3_verified` (3v3 combat) | [`fvf_v3_extreme_mailbox.json`](configs/fvf_v3_extreme_mailbox.json) (**`FEXCore EXTREME` + `mailbox`** + **70% Render Scale**) | **`33.6–38.4`** 3v3 (`36.9–38.1` steady) | — | **`24.6–27.1 / 32.8–43.0`** | — | **`+20–30%` sustained 3v3 FPS**, **`-25–30%` tighter p95** |

### Recommended Config for Friends vs Friends
- **Container JSON:** [`configs/fvf_recommended.json`](configs/fvf_recommended.json) (`1280×720`, **`DXVK 1.11.1-sarek`**, PowerVR wrapper config with **`maxDeviceMemory=0`** & `bcnEmulationCache=1`, **`disableEpicOverlay: true`**, **`WINEDLLOVERRIDES=winegstreamer=d`**, **`FEXCore 2611-gn-13` (`EXTREME`)**, **`rendererPresentMode=mailbox`**, `cpuList=2,3,4,5,6,7`, **EAC ON**, `DXVK_HUD` disabled). *(Verify **Edit container → Graphics → Renderer Present Mode → `mailbox`** if importing manually.)*
- **Recommended In-Game Settings:** Preset **Very Low**, **`720p`**, **Render Scale `70%`** *(or `60%` for extra 3v3 headroom)*.
- **Known Input Quirk (Physical Mouse — TODO to revisit):** Physical mouse left-click works in UI menus (`WM_LBUTTONDOWN`) but is currently not detected for 3D FPS firing in-game (tracked in [`GAMENATIVE_BUGS.md`](GAMENATIVE_BUGS.md#9-physical-mouse-left-click-works-in-unity-ui-menus-but-is-dropped-in-3d-fps-gameplay-friends-vs-friends)). **Next steps when revisiting:** (1) test **Play without Anti-Cheat** (ARM64EC Proton) to isolate whether dropped clicks are specific to `linuxfex-hybrid` Wine, and (2) restore clean [`configs/fvf_recommended.json`](configs/fvf_recommended.json) on-device (re-enabling `SDL`/`XInput`/`DirectInput`, `DirectInput 8 = Builtin`, and removing `DXVK_HUD`).

---

## Counter-Strike 2 (`STEAM_730`) Investigation & Results (Pixel 10 — Experimental / Unplayable)

**Test Environment:** Google Pixel 10 (Tensor G5 / PowerVR DXT-48-1536), Android 17, GameNative `v1.4.2` (`proton-11.0-3-arm64ec-2`, FEXCore `2611-gn-13`, `wrapper-gamenative`, Source 2 / `game/bin/win64/cs2.exe` installed on external USB storage).

**Verdict:** **Experimental / Unplayable on current Pixel 10 PowerVR drivers** due to two upstream blockers:
1. **PowerVR DXT-48-1536 Vulkan driver shader bug on Source 2 dynamic props:** Both D3D11 (`DXVK 2.6.1-gplasync`) and native Vulkan (`-vulkan`, zero DXVK) render **all non-lightmapped dynamic objects** (player agents, weapons, ground cables, grass, debris props) pure `#000000` (animated silhouettes with crisp depth, broken fragment lighting), while static lightmapped map geometry renders cleanly. Native `-vulkan` showed even more black objects than DXVK, confirming an upstream PowerVR Vulkan driver issue rather than DXVK translation.
2. **VAC + CPU ceiling:** Windows `cs2.exe` under Wine/Proton is blocked from official VAC-secured Valve Matchmaking servers (offline Practice / LAN / `-insecure` servers only), and 10-player local Dust2 Practice (9 local bots) is CPU-bound at `~9–13 FPS` (`~17–20 FPS` on a smaller 1-bot map; `25.3 FPS` on the 3D main-menu diorama).

### Key Fixes Discovered During A/B Testing (`v1`–`v9`)
1. **Baseline Mali-G57 mis-match (`wined3d`, `adrenotoolsTurnip=1`, `maxDeviceMemory=4096`, `\u200b-joy` zero-width space in `execArgs`):** Replaced with PowerVR wrapper config + `DXVK`.
2. **Pitch-black 3D world on `DXVK 1.11.1-sarek` (`v1`/`v3`):** Upgrading to **`DXVK 2.6.1-gplasync`** (`v4`–`v8`) restored full 3D map rendering (both main-menu diorama and Dust2). Switching BCn emulation to `software` (`v3`) did not fix textures and dropped in-match FPS to `8–10 FPS`.
3. **`32×32` black map-tile regression (`v5`):** Caused by in-game **`High Dynamic Range = Performance`** (`R11G11B10F` `NaN` propagation) + **FSR**. Restoring **`HDR = Quality` + `FSR = Disabled`** (`v6`) completely restored textured map geometry.
4. **Giant black sky / muzzle-flash bloom blobs (`v6`):** Adding **`d3d11.enableRtOutputNanFixup=True`** in `DXVK_CONFIG` (`v7`–`v8`) eliminated the HDR bloom `NaN` blobs completely.
5. **Android RAM exhaustion / LMK kills (`MemAvailable: 200 MB`):** With `maxDeviceMemory=0`, CS2's GPU memory grew to `3.2–4.1 GB`, causing Android's low-memory killer to terminate GameNative on app-switch. Setting **`maxDeviceMemory=2048`** (`v8`) lifted `MemAvailable` **3.5× (`200 MB → 702 MB`)**, keeping CS2 alive across app-switches.
6. **12-thread CPU starvation on `dxvk-cs` (`v5`):** Passing **`-threads 4`** cut `GlobPool` workers from `6 → 3` and cut `dxvk-cs` runnable wait time by **-94%** (`6,704 ms → 391 ms`).

### Tested Progression (`v1`–`v9`)
| Run | Config / Scene | FPS (Avg / Med) | p50 / p95 ms | GPU Mem / `MemAvailable` | Visuals / Notes |
|---|---|---:|---|---|---|
| `baseline` | [`cs2_baseline.json`](configs/cs2_baseline.json) (`Mali-G57`, `wined3d`, `adrenotoolsTurnip=1`, `maxDeviceMemory=4096`) | — | — | — | Broken auto-match (`\u200b-joy` execArgs, `wined3d`) |
| `v1_dxvk` | [`cs2_v1_powervr_dxvk.json`](configs/cs2_v1_powervr_dxvk.json) (`DXVK 1.11.1-sarek`, `bcnEmulation=auto, compute`) | `44.7` menu | `16.7 / 27.9` | `3.43 GB` peak | 2D UI crisp; 3D viewport broken/black (`Dispatch: 0`, `dxvk-shader 47.2%`) |
| `v2_vulkan` | [`cs2_v2_vulkan.json`](configs/cs2_v2_vulkan.json) (`-vulkan`, `maxDeviceMemory=0`) | `25–35` menu | `31–35 / 47–86` | **`4.13 GB`** peak | Crashed loading Practice (`VKRenderThread 77.9%` PRIME, **`BIG: 96°C`**) |
| `v3_bcn_sw` | [`cs2_v3_bcn_software.json`](configs/cs2_v3_bcn_software.json) (`DXVK 1.11.1-sarek`, `bcnEmulation=full, software`) | `6.8–10` Dust2 | `96–117 / 141–231` | `2.37 GB` heap | Ruled out BCn compute: entire 3D Dust2 world still pitch black, 2D HUD crisp |
| `v4_dxvk26` | [`cs2_v4_dxvk26.json`](configs/cs2_v4_dxvk26.json) (**`DXVK 2.6.1-gplasync`**, default video, 10-bot Dust2) | `9–13` Dust2 | `80–100 / 106–159` | `~3.5 GB` | **Map rendered!** Only characters & weapons black; `0` PVRIC errors |
| `v5_dxvk26_low` | [`cs2_v5_dxvk26_perf.json`](configs/cs2_v5_dxvk26_perf.json) (`FEXCore EXTREME`, `mailbox`, **Low + HDR Perf + FSR**, 10-bot Dust2) | `9.38` (`9.64` med) | `104.0 / 166.9` | `3.98 GB` peak | Regression: `32×32` black `NaN` sky/map tiles (`HDR=Perf`/FSR); `dxvk-cs` starved (`6.7s` runnable) |
| `v6_threads` | [`cs2_v6_dxvk26_threads.json`](configs/cs2_v6_dxvk26_threads.json) (`-threads 4`, `HDR=Quality`, `FSR=Off`, small 1-bot map) | `16–20` (1-bot) / `19.0` preview | `49–58 / 79–101` | `2.30 GB` heap | **Map 100% textured again!** Black bloom blob near sun/muzzle flash; `GPU: 99%` *(note: smaller 1-bot map)* |
| `v7_nanfix_540p` | [`cs2_v7_nanfix_540p.json`](configs/cs2_v7_nanfix_540p.json) (`960×540`, **`d3d11.enableRtOutputNanFixup=True`**) | `23.72` diorama / `16.5–19.4` 1-bot | `41.8 / 43.5` | `3.21 GB` / **`200 MB` free** | **Sky bloom blobs fixed!** 3D main-menu map colored; dynamic props/agent black; 540p gave no in-match FPS gain over 720p |
| `v8_2gb` | [`cs2_v8_gpl_off_bcnfull_2gb.json`](configs/cs2_v8_gpl_off_bcnfull_2gb.json) (**`maxDeviceMemory=2048`**, `bcnEmulation=full, compute`, `GPL=False`) | **`25.33`** (`26.51` med) diorama | **`37.6 / 39.6`** | `3.54 GB` / **`702 MB` free** | **`3.5×` more free RAM** (survived app-switch); agent/gun/cable/grass still `#000000` |
| `v9_vulkan_2gb` | [`cs2_v9_vulkan_2gb.json`](configs/cs2_v9_vulkan_2gb.json) (`-vulkan` + `maxDeviceMemory=2048`, diorama) | `23.3–25.6` diorama | `37–47 / 65–76` | — | **Even more black objects** than DXVK → proves upstream PowerVR Vulkan driver bug |

### Best Experimental Config for Counter-Strike 2
- **Container JSON:** [`configs/cs2_experimental.json`](configs/cs2_experimental.json) — `1280×720`, **`DXVK 2.6.1-gplasync`**, **`maxDeviceMemory=2048`**, `bcnEmulation=full, compute` (`bcnEmulationCache=1`), **`FEXCore 2611-gn-13` (`EXTREME`)**, **`rendererPresentMode=mailbox`**, `fasterExternalLoading: true`, `cpuList=2,3,4,5,6,7`, `execArgs: "-novid -threads 4"`, `DXVK_CONFIG=dxvk.numCompilerThreads=2;dxvk.enableGraphicsPipelineLibrary=False;d3d11.invariantPosition=True;d3d11.enableRtOutputNanFixup=True`, `DXVK_HUD` disabled. *(Requires external storage `drives` path matching your install, plus in-game **High Dynamic Range = Quality**, **FSR = Disabled**, other Advanced Video settings **Low / None / Disabled**.)*

---

## Observed GameNative `v1.4.2` Upstream Bugs

See **[`GAMENATIVE_BUGS.md`](GAMENATIVE_BUGS.md)** for a copy-paste-ready list of verified GameNative `v1.4.2` / Pixel 10 bugs (with exact tombstones, `wine_debug.log` lines, reproduction steps, workarounds, and suggested upstream fixes) uncovered across Portal, PEAK, Stardew Valley, Deep Rock Galactic, Friends vs Friends, and Counter-Strike 2.
