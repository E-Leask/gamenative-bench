# GameNative `v1.4.2` Observed Bugs & Upstream Issue Tracker Notes

Reproducible bugs and compatibility regressions observed while benchmarking PC games on **GameNative `v1.4.2`** (stock non-root APK) on a **Google Pixel 10** (`frankel`, Tensor G5, PowerVR D-Series DXT-48-1536, Android 17 `CP4A.261205.008.B3`, kernel `6.12.81-android16`).

Each entry below includes exact logs/tombstones, reproduction steps, workarounds, and suggested upstream fixes ready to file against [`utkarshdalal/GameNative`](https://github.com/utkarshdalal/GameNative/issues).

---

## 1. [FIXED in Dec 22 `v1.4.2` build] Proton EAC (`linuxfex-hybrid/fex-bionic/FEX`) killed by Android 17 seccomp on ARM64 syscall `99` (`set_robust_list`)

- **Status:** **Fixed** in the updated GameNative `v1.4.2` build (`lastUpdateTime: 2026-12-22`); Friends vs Friends now boots cleanly past EAC into online lobbies & 3v3 bot matches on Android 17 / Pixel 10. Kept below for historical reference.
- **Severity:** High — blocked Proton Easy Anti-Cheat games on Android 17 / Pixel 10 *even after EAC initialization succeeded*.
- **Tested Game:** Friends vs Friends (`STEAM_1785150`, Unity + EAC with official Steam Deck / Proton EAC support).
- **What Happens:**
  1. Launch game with **Enable Anti-Cheat = ON** (and PowerVR-safe `maxDeviceMemory=0`, `DXVK 1.11.1-sarek`).
  2. `EACLauncher.exe` shows splash art, contacts Epic's EAC CDN/API, and **succeeds** (`AppData/Roaming/EasyAntiCheat/anticheatlauncher.log`):
     ```text
     [12:30:15:463] [Windows] [EAC Launcher] [Info] Launcher finished with: 301, 'Easy Anti-Cheat successfully loaded in-game'.
     [12:30:15:477] [Windows] [EAC Launcher] [Info] Successfully initialized the Easy Anti-Cheat service, waiting for game window to become visible.
     ```
  3. GameNative then spawns `linuxfex-hybrid/fex-bionic/FEX` to run x86_64 `wine64` + the game executable, which is **immediately killed by Android's seccomp sandbox** (logcat tombstone):
     ```text
     Build fingerprint: 'google/frankel/frankel:17/CP4A.261205.008.B3/16940461:user/release-keys'
     Cmdline: /system/bin/linker64 /data/user/0/app.gamenative/files/linuxfex-hybrid/fex-bionic/FEX /data/user/0/app.gamenative/files/linuxfex-hybrid/wine-4d33a65101/lib/wine/x86_64-unix/wine64 C:\Program Files (x86)\Steam\steamapps\common\Friends vs Friends\Friends vs Friends.exe
     Fatal signal 31 (SIGSYS), code 1 (SYS_SECCOMP), syscall 99 in tid 1250 (FEX), pid 1250 (FEX)
     Cause: seccomp prevented call to disallowed arm64 system call 99
     x0 0000004fd5fb8a20  x1 0000000000000018  x8 0000000000000063
     #00 pc 000000000022af24 /data/data/app.gamenative/files/linuxfex-hybrid/fex-bionic/FEX (offset 0x12d000)
     ```
  4. ARM64 syscall `99` (`0x63`) is `__NR_set_robust_list` (`x1 = 0x18` = `sizeof(struct robust_list_head)`). Android's untrusted app seccomp policy disallows `set_robust_list`, and `fex-bionic/FEX` forwards it directly to the kernel instead of returning `-ENOSYS`.
- **Workaround:** None with EAC enabled (container JSON settings cannot bypass `linuxfex-hybrid` or Android seccomp). Only GameNative's "Play without Anti-Cheat" option avoids `linuxfex-hybrid`.
- **Suggested Upstream Fix:** Intercept `set_robust_list` (and `get_robust_list`) in `fex-bionic/FEX` on Android and return `-ENOSYS` (or handle in user space) instead of issuing host ARM64 syscall `99`.

---

## 2. `winegstreamer` fatal `g_error()` abort on non-mod16 video resolutions (`1008x800` vs `1000x800`)

- **Severity:** High — 100% reproducible hard crash when loading into the Space Rig in Deep Rock Galactic.
- **Tested Game:** Deep Rock Galactic (`STEAM_548430`, `proton-11.0-3-arm64ec-2`).
- **What Happens:**
  - Title screen boots cleanly, but pressing any key to load the 3D Space Rig triggers in-game monitor playback of a `1000×800` H.264 video through `mfplat.dll` → `winegstreamer.dll`.
  - Because `1000` is not divisible by 16, the H.264 decoder pads the video buffer stride to `1008×800`. `winegstreamer` hits a fatal GLib `g_error()` and immediately aborts the game (`wine_debug.log`):
    ```text
    0210:trace:loaddll:build_module Loaded L"C:\windows\system32\winegstreamer.dll" at 0000005FF6CE0000: builtin
    01d4:fixme:mfplat:media_source_QueryInterface {6ef2a662-47c0-4666-b13d-cbb717f2fa2c}, 000000000ED0FD78.
    ** (wine:7175): ERROR **: 08:29:12.463: video meta uses 1008x800 instead of 1000x800
    ```
- **Workaround:** Add `WINEDLLOVERRIDES=winegstreamer=d` to container `envVars` (see [`configs/drg_recommended.json`](configs/drg_recommended.json)).
- **Suggested Upstream Fix:** Patch `winegstreamer`'s `GstVideoMeta` dimension/stride check to accept macroblock-padded strides (cropping to negotiated width/height) or log a warning instead of calling fatal `g_error()`.

---

## 3. Pixel 10 (PowerVR DXT-48-1536) auto-matches to wrong Mali GPU presets

- **Severity:** High — causes frame-1 black-screen deadlocks, wrong emulator/driver strings, and heavy LITTLE-core stutter out of the box.
- **Observed Mis-Matches:**
  - **Portal (`STEAM_400`)** → matched `Mali-G715` (`cpuList=0..7`, `bcnEmulationCache=0`) → 21–31% LITTLE-core spill on DXVK threads (`2.85%` slow frames vs `0.28%` with `cpuList=2..7`).
  - **Stardew Valley (`STEAM_413150`)** → matched `Mali-G715` (`cpuList=1..7`, `maxDeviceMemory=4096`, `resourceType=ahb`, `bcnEmulationCache=0`).
  - **Deep Rock Galactic (`STEAM_548430`)** → matched `Mali-G615 MC6` with mismatched `"emulator": "Box64"` alongside `"wineVersion": "proton-11.0-3-arm64ec-2"`, stale `"fexcoreVersion": "2603"`, `"graphicsDriverVersion": "25.1.0"`, `TU_DEBUG=noconform`, `WRAPPER_MAX_IMAGE_COUNT=0`, `dxvk async-1.10.3`, `cpuList=0..7`.
  - **Friends vs Friends (`STEAM_1785150`)** → matched `Mali-G57` with **`maxDeviceMemory=4096`** (known frame-1 black-screen deadlock on PowerVR DXT-48-1536 with `Vidmem heap: 0 MB`), `dxvk async-1.10.3`, `cpuList=0..7`.
  - **Counter-Strike 2 (`STEAM_730`)** → matched `Mali-G57 MC2` with **`dxwrapper: wined3d`**, `adrenotoolsTurnip=1`, `maxDeviceMemory=4096`, `transcoder=cpu`, `bcnEmulationCache=0`, `cpuList=0..7`, older `fexcoreVersion=2610-gn-5` / `proton-11.0-2-arm64ec-13`, and a stray zero-width space `\u200b-joy +joy_gyro 1` in `execArgs`.
  - Only **PEAK (`STEAM_3527290`)** matched the actual `PowerVR C-Series CXTP-48-1536` device profile.
- **Suggested Upstream Fix:**
  1. Improve GPU-family matching so Pixel 10 (`PowerVR D-Series DXT-48-1536`) does not fall back to Mali/Turnip presets.
  2. Default Tensor G5 / Pixel 10 profiles to: `maxDeviceMemory=0`, `dxvk 1.11.1-sarek` (`async=1,asyncCache=1`), `exposedDeviceExtensions=all`, `bcnEmulationCache=1`, `cpuList=2,3,4,5,6,7` (excluding slow LITTLE cores `0–1`, `cap=207`), and `emulator=FEXCore` (`2611-gn-13`) when using `arm64ec` Proton.

---

## 4. JSON Config Importer ignores / resets `rendererPresentMode` back to `fifo`

- **Severity:** Medium — breaks sharing or automating container configs that rely on `mailbox` (e.g., Portal, Deep Rock Galactic).
- **Reproduction:**
  1. Export a container JSON containing `"rendererPresentMode": "mailbox"`.
  2. Import it via **Options → Import config**.
  3. Open **Edit container → Graphics → Renderer Present Mode** (or check `Winlator_Renderer: createSwapchain ... req=2` in logcat): it stays/resets to `fifo`.
- **Workaround:** Manually re-set **Edit container → Graphics → Renderer Present Mode** after every JSON import (automated in [`ui_config.py`](ui_config.py)).
- **Suggested Upstream Fix:** Parse and save `rendererPresentMode` in the JSON container config import path.

---

## 5. `app.gamenative.LAUNCH_GAME` intent ignores `--es container_config` override

- **Severity:** Medium — blocks CLI/frontend automation from passing per-launch container overrides (upstream issue `#2242`).
- **Evidence:** `XServerScreen.kt` calls `ContainerUtils.getContainer(context, appId)` directly from disk, discarding `--es container_config` extras (note: `--es exec_args` *is* honored).
- **Workaround:** Import the JSON config via UI before broadcasting `app.gamenative.LAUNCH_GAME`.

---

## 6. PowerVR DXT-48-1536 / `wrapper-gamenative` Vulkan regressions

- **Severity:** Medium–High (PowerVR-specific)
- **Observed Issues:**
  1. **Black tile corruption with upstream `DXVK 2.4.1-gplasync`:** In Deep Rock Galactic (UE4 D3D11), `DXVK 2.4.1-gplasync` produced black horizontal tile artifacts across the viewport and logged `E/hwc-vs-buffer-info-getter: ConvertBoInfo: parse PVRIC info failed error: -22`. Switching to `DXVK 1.11.1-sarek` + `exposedDeviceExtensions=all` eliminated the artifacts and cut Vulkan barriers by `-36%` (`198 → 124`).
  2. **Broken UE4 hardware occlusion queries (`VK_QUERY_TYPE_OCCLUSION`):** In Deep Rock Galactic, PowerVR returns `0` / desynced occlusion query results across both `DXVK 2.4.1-gplasync` and `DXVK 1.11.1-sarek`, hiding every static mesh prop beyond ~1 m until the camera enters its bounding sphere. Forcing UE4's shader-based HZB occlusion (`r.HZBOcclusion=2` in `Engine.ini`) completely fixes visibility and cuts draw calls `-62%` (`5,605 → 2,142`).
  3. **Frame-1 black-screen deadlocks in Unity 6 (PEAK):** `maxDeviceMemory=4096` (logs `Vidmem heap: 0 MB`), `rendererPresentMode=mailbox`, and `-force-vulkan` all deadlock on frame 1 on PowerVR (`maxDeviceMemory=0` + `fifo` + `dxvk 1.11.1-sarek` boots cleanly).
  4. **App-switch resume freezes under `fifo`:** In Deep Rock Galactic under `rendererPresentMode=fifo`, backgrounding GameNative (`SIGSTOP` → swapchain teardown → `SIGCONT` → swapchain recreate) frequently froze the game on resume; switching to `rendererPresentMode=mailbox` survived app-switch resume cleanly.
  5. **Source 2 (Counter-Strike 2) black dynamic props & HDR `NaN` bloom across both DXVK and native `-vulkan`:**
     - Under `DXVK 1.11.1-sarek`, the entire 3D viewport fails to render (pitch-black world behind a crisp 2D HUD, `Dispatch calls: 0`).
     - Under `DXVK 2.6.1-gplasync`, static lightmapped map geometry renders cleanly (provided in-game `High Dynamic Range = Quality` and `FSR = Disabled`; `HDR = Performance` / FSR triggers `32×32` black `NaN` tile blocks across the map/sky, and `d3d11.enableRtOutputNanFixup=True` is needed to clear black sky/muzzle-flash bloom blobs), **but every non-lightmapped dynamic object** (player agents, weapons, ground cables, grass, debris props) renders pure `#000000` with animated silhouettes.
     - Testing native `-vulkan` (zero DXVK, `v2`/`v9`) reproduced even more black objects (and crashed loading Practice at `4.13 GB` GPU mem / `96°C` when `maxDeviceMemory=0`), proving an upstream PowerVR DXT-48-1536 Vulkan shader bug on Source 2's dynamic Light Probe Volume / PBR lighting path. *(Note: `maxDeviceMemory=2048` worked cleanly on `DXVK 2.6.1-gplasync` and lifted `MemAvailable` from `200 MB → 702 MB`.)*

---

## 7. "Diagnostic Run" does not write log files to `wine_logs/`

- **Severity:** Low (UX / troubleshooting friction)
- **Evidence:** Triggering **Options → Diagnostic Run** sets `WRAPPER_DIAG=1`, `WRAPPER_LOG_LEVEL=info`, `DXVK_LOG_LEVEL=info`, and `WINEDEBUG=+vulkan`, but does **not** set `captureLogs = true`, leaving `/sdcard/Android/data/app.gamenative/files/wine_logs/` completely empty. Users must separately scroll to the bottom of global **Settings** and toggle **Enable Wine Debug Logs** ON to get `wine_debug.log`.
- **Suggested Upstream Fix:** Automatically enable `captureLogs = true` whenever **Diagnostic Run** is triggered so `wine_logs/debug_run_<appId>.log` is always captured without requiring global debug logging to be toggled on and back off.

---

## 8. Busy-spinning Java thread (`pool-8-thread-1`) pegs `PRIME` core at 100% during `linuxfex-hybrid` EAC sessions

- **Severity:** Medium — steals the entire `PRIME` (`cpu7`) core from the game and triggers `Thermal Status: 1` (`51.1°C` SoC).
- **Tested Game:** Friends vs Friends (`STEAM_1785150`, GameNative `v1.4.2` Dec 22 build, EAC ON).
- **Evidence (Perfetto `trace.pftrace`, `20261223_025543_fvf_lobby_v2`):**
  - Thread `pool-8-thread-1` (`tid 4053`) ran for **`11,349.6 ms` with `0.0 ms` sleep**, pinned **`100.0%` on `PRIME (cpu7)`** (`78.5%` of total trace wall time).
  - Forced `Friends vs Friends` main thread (`0.0%` PRIME), `dxvk-cs` (`0.3%` PRIME), and `UnityGfxDeviceW` (`0.3%` PRIME) completely off the PRIME core and drove `soc_therm` to `51.1°C` (`Thermal Status: 1`).
  - Did not reproduce in every launch (absent in a later 2v2 trace where `Friends vs Friends` held `71.6%` PRIME), suggesting a race condition / busy-wait loop in a background executor thread.

---

## 9. Physical mouse left-click works in Unity UI menus but is dropped in 3D FPS gameplay (Friends vs Friends)

- **Severity:** Medium–High — prevents playing Unity FPS games with a physical/Bluetooth mouse even when aiming and menu clicks work.
- **Tested Game:** Friends vs Friends (`STEAM_1785150`, Unity New Input System, `linuxfex-hybrid` EAC ON).
- **What Happens:**
  - Using a physical mouse with Android Pointer Capture active, cursor movement and **left-clicking in all UI menus** work normally, and Primary Fire is confirmed bound to Left Click.
  - Inside a 3D match, **left-clicking does not fire**.
- **Ruled Out:** `Mouse Warp Override` (`Disable`, `Enable`, and `Force`), `Shooter Mode` (`On` and `Off`), disabling all 3 virtual controller APIs (`Use SDL API = Off`, `Enable XInput API = Off`, `Enable DirectInput API = Off`), and `Win Components → DirectInput 8 = Native (Windows)` had no effect.
- **Likely Cause:** UI menus consume standard Win32 `WM_LBUTTONDOWN`, while Unity's 3D `InputSystem` consumes raw mouse button events (`WM_INPUT` / `RI_MOUSE_LEFT_BUTTON_DOWN`) which GameNative's external mouse capture / `linuxfex-hybrid` Wine path drops.
- **TODO (Come Back Later):** Test launching via **Play without Anti-Cheat** (ARM64EC `proton-11.0-3-arm64ec-2` instead of `linuxfex-hybrid`) to isolate whether the bug is specific to `linuxfex-hybrid` x86_64 Wine, then re-import clean [`configs/fvf_recommended.json`](configs/fvf_recommended.json) on-device.
