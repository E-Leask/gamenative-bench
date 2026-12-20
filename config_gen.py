#!/usr/bin/env python3
"""Validated GameNative Container JSON Config Generator & ADB Pusher."""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import lib_adb as adb

ROOT = Path(__file__).resolve().parent


def parse_kv_csv(s: str) -> List[Tuple[str, Optional[str]]]:
    out: List[Tuple[str, Optional[str]]] = []
    for item in s.split(","):
        item = item.strip()
        if not item:
            continue
        if "=" in item:
            k, v = item.split("=", 1)
            out.append((k.strip(), v.strip()))
        else:
            out.append((item, None))
    return out


def format_kv_csv(pairs: List[Tuple[str, Optional[str]]]) -> str:
    return ",".join(f"{k}={v}" if v is not None else k for k, v in pairs)


def set_kv_csv(s: str, updates: Dict[str, str]) -> str:
    pairs = parse_kv_csv(s)
    seen = set()
    new_pairs = []
    for k, v in pairs:
        if k in updates:
            new_pairs.append((k, updates[k]))
            seen.add(k)
        else:
            new_pairs.append((k, v))
    for k, v in updates.items():
        if k not in seen:
            new_pairs.append((k, v))
    return format_kv_csv(new_pairs)


def parse_env_vars(s: str) -> List[Tuple[str, str]]:
    out = []
    for tok in s.split():
        if "=" in tok:
            k, v = tok.split("=", 1)
            out.append((k, v))
    return out


def update_env_vars(s: str, set_map: Dict[str, str], unset_keys: List[str]) -> str:
    pairs = parse_env_vars(s)
    unset_set = set(unset_keys)
    seen = set()
    new_pairs = []
    for k, v in pairs:
        if k in unset_set:
            continue
        if k in set_map:
            new_pairs.append((k, set_map[k]))
            seen.add(k)
        else:
            new_pairs.append((k, v))
    for k, v in set_map.items():
        if k not in seen and k not in unset_set:
            new_pairs.append((k, v))
    return " ".join(f"{k}={v}" for k, v in new_pairs)


def apply_changes(base: Dict[str, Any], args: argparse.Namespace) -> Dict[str, Any]:
    cfg = copy.deepcopy(base)
    extra = cfg.setdefault("extraData", {})

    if args.cpu_list is not None:
        cfg["cpuList"] = args.cpu_list
        cfg["cpuListWoW64"] = args.cpu_list

    if args.screen_size is not None:
        cfg["screenSize"] = args.screen_size
        if "desktopTheme" in extra:
            parts = str(extra["desktopTheme"]).split(",")
            if len(parts) >= 4:
                parts[3] = args.screen_size
                extra["desktopTheme"] = ",".join(parts)

    if args.show_fps is not None:
        cfg["showFPS"] = args.show_fps == "true"

    if args.fps_limit is not None:
        if args.fps_limit <= 0:
            extra["fpsLimiterEnabled"] = False
            extra["fpsLimiterTarget"] = 60
        else:
            extra["fpsLimiterEnabled"] = True
            extra["fpsLimiterTarget"] = args.fps_limit

    if args.fex_preset is not None:
        cfg["fexcorePreset"] = args.fex_preset

    if args.fex_version is not None:
        cfg["fexcoreVersion"] = args.fex_version

    if args.gfx_driver_version is not None:
        cfg["graphicsDriverVersion"] = args.gfx_driver_version

    if args.box64_preset is not None:
        cfg["box64Preset"] = args.box64_preset

    if args.emulator is not None:
        cfg["emulator"] = args.emulator

    if args.dxwrapper is not None:
        cfg["dxwrapper"] = args.dxwrapper

    if args.exec_args is not None:
        cfg["execArgs"] = args.exec_args

    if args.renderer_present_mode is not None:
        cfg["rendererPresentMode"] = args.renderer_present_mode

    if args.display_renderer is not None:
        cfg["displayRendererMode"] = args.display_renderer

    if args.sf_compat is not None:
        cfg["sfCompatMode"] = args.sf_compat == "true"

    # graphicsDriverConfig kv tweaks
    g_updates: Dict[str, str] = {}
    for kv in args.gfx_set or []:
        k, v = kv.split("=", 1)
        g_updates[k.strip()] = v.strip()
    if g_updates:
        cfg["graphicsDriverConfig"] = set_kv_csv(cfg.get("graphicsDriverConfig", ""), g_updates)

    # dxwrapperConfig kv tweaks
    d_updates: Dict[str, str] = {}
    for kv in args.dxvk_set or []:
        k, v = kv.split("=", 1)
        d_updates[k.strip()] = v.strip()
    if d_updates:
        cfg["dxwrapperConfig"] = set_kv_csv(cfg.get("dxwrapperConfig", ""), d_updates)

    # envVars tweaks
    env_set: Dict[str, str] = {}
    for kv in args.env_set or []:
        k, v = kv.split("=", 1)
        env_set[k.strip()] = v.strip()
    env_unset = list(args.env_unset or [])
    if args.strip_non_powervr_env:
        env_unset.extend(["TU_DEBUG"])
    if env_set or env_unset:
        cfg["envVars"] = update_env_vars(cfg.get("envVars", ""), env_set, env_unset)

    return cfg


def diff_configs(old: Dict[str, Any], new: Dict[str, Any], prefix: str = "") -> List[str]:
    diffs = []
    all_keys = sorted(set(old.keys()) | set(new.keys()))
    for k in all_keys:
        path = f"{prefix}.{k}" if prefix else k
        if k not in old:
            diffs.append(f"+ {path}: {new[k]!r}")
        elif k not in new:
            diffs.append(f"- {path}: {old[k]!r}")
        elif isinstance(old[k], dict) and isinstance(new[k], dict):
            diffs.extend(diff_configs(old[k], new[k], path))
        elif old[k] != new[k]:
            diffs.append(f"~ {path}:\n    old: {old[k]!r}\n    new: {new[k]!r}")
    return diffs


def main() -> int:
    p = argparse.ArgumentParser(description="Generate and push a GameNative container JSON variant")
    p.add_argument("--base", type=Path, required=True, help="Baseline container JSON file")
    p.add_argument("--out", type=Path, required=True, help="Output JSON path")
    p.add_argument("--cpu-list", default=None, help="Set cpuList and cpuListWoW64 (e.g. 2,3,4,5,6,7)")
    p.add_argument("--screen-size", default=None, help="Set screenSize (e.g. 960x540, 1280x720)")
    p.add_argument("--show-fps", choices=["true", "false"], default=None)
    p.add_argument("--fps-limit", type=int, default=None, help="0 disables fpsLimiterEnabled; >0 sets target")
    p.add_argument("--emulator", default=None, help="FEXCore or Box64")
    p.add_argument("--dxwrapper", default=None, help="dxvk, vkd3d, or wined3d")
    p.add_argument("--fex-preset", default=None, help="FEXCore preset (e.g. PERFORMANCE, FAST)")
    p.add_argument("--fex-version", default=None, help="FEXCore version (e.g. 2611-gn-13)")
    p.add_argument("--gfx-driver-version", default=None, help="Set graphicsDriverVersion (e.g. '' for System)")
    p.add_argument("--box64-preset", default=None, help="Box64 preset")
    p.add_argument("--exec-args", default=None, help="Set execArgs")
    p.add_argument("--renderer-present-mode", choices=["fifo", "mailbox"], default=None, help="Set GameNative rendererPresentMode (fifo=vsync, mailbox=uncapped)")
    p.add_argument("--display-renderer", choices=["vulkan", "gl"], default=None, help="Set displayRendererMode")
    p.add_argument("--sf-compat", choices=["true", "false"], default=None, help="Set sfCompatMode")
    p.add_argument("--gfx-set", action="append", help="Set graphicsDriverConfig key=val (repeatable)")
    p.add_argument("--dxvk-set", action="append", help="Set dxwrapperConfig key=val (repeatable)")
    p.add_argument("--env-set", action="append", help="Set envVars KEY=VAL (repeatable)")
    p.add_argument("--env-unset", action="append", help="Remove envVars KEY (repeatable)")
    p.add_argument("--strip-non-powervr-env", action="store_true", help="Remove Qualcomm Turnip env vars")
    p.add_argument("--push", action="store_true", help="Push generated JSON to /sdcard/Download/<filename>")
    p.add_argument("--serial", default=None, help="ADB serial")
    args = p.parse_args()

    base = json.loads(args.base.read_text(encoding="utf-8"))
    new_cfg = apply_changes(base, args)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(new_cfg, indent=2) + "\n", encoding="utf-8")

    diffs = diff_configs(base, new_cfg)
    print(f"Wrote {args.out} ({len(diffs)} changes vs {args.base.name}):")
    for d in diffs:
        print(d)

    if args.push:
        serial = adb.detect_device(args.serial)
        remote = f"/sdcard/Download/{args.out.name}"
        if adb.push_file(serial, args.out, remote):
            print(f"Pushed to {remote} (ready for GameNative -> Edit container -> Import settings)")
        else:
            print(f"Error: failed to push to {remote}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
