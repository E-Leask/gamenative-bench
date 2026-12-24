#!/usr/bin/env python3
"""Hands-free GameNative Config Import & Export over ADB using uiautomator XML selectors.

Works on stock (non-root, non-debuggable) GameNative v1.4.x APKs.
"""

from __future__ import annotations

import argparse
import re
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import lib_adb as adb

BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")


def parse_bounds(b: str) -> Optional[Tuple[int, int, int, int]]:
    m = BOUNDS_RE.match(b or "")
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))


def center(rect: Tuple[int, int, int, int]) -> Tuple[int, int]:
    return (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2


def dump_ui(serial: str) -> ET.Element:
    xml_text = adb.adb_shell(
        "uiautomator dump /sdcard/gn_ui.xml >/dev/null 2>&1 && cat /sdcard/gn_ui.xml",
        serial=serial,
        timeout=20.0,
    )
    start = xml_text.find("<?xml")
    if start == -1:
        start = xml_text.find("<hierarchy")
    if start == -1:
        raise RuntimeError(f"uiautomator dump returned non-XML output: {xml_text[:200]!r}")
    return ET.fromstring(xml_text[start:])


def find_nodes(
    root: ET.Element,
    text: Optional[str] = None,
    text_contains: Optional[str] = None,
    desc: Optional[str] = None,
    desc_contains: Optional[str] = None,
    res_id_contains: Optional[str] = None,
) -> List[Dict[str, str]]:
    matches = []
    for node in root.iter("node"):
        t = node.attrib.get("text", "")
        d = node.attrib.get("content-desc", "")
        rid = node.attrib.get("resource-id", "")
        if text is not None and t.lower() != text.lower():
            continue
        if text_contains is not None and text_contains.lower() not in t.lower():
            continue
        if desc is not None and d.lower() != desc.lower():
            continue
        if desc_contains is not None and desc_contains.lower() not in d.lower():
            continue
        if res_id_contains is not None and res_id_contains.lower() not in rid.lower():
            continue
        rect = parse_bounds(node.attrib.get("bounds", ""))
        if rect and (rect[2] > rect[0] and rect[3] > rect[1]):
            matches.append({"text": t, "desc": d, "id": rid, "rect": rect})  # type: ignore
    return matches


def tap(serial: str, xy: Tuple[int, int], wait: float = 1.0) -> None:
    adb.adb_shell(f"input tap {xy[0]} {xy[1]}", serial=serial, timeout=10.0)
    if wait > 0:
        time.sleep(wait)


def swipe(serial: str, x1: int, y1: int, x2: int, y2: int, ms: int = 300, wait: float = 1.0) -> None:
    adb.adb_shell(f"input swipe {x1} {y1} {x2} {y2} {ms}", serial=serial, timeout=10.0)
    if wait > 0:
        time.sleep(wait)


def tap_first(
    serial: str,
    root: ET.Element,
    wait: float = 1.2,
    **criteria,
) -> Optional[Dict[str, str]]:
    nodes = find_nodes(root, **criteria)
    if not nodes:
        return None
    tap(serial, center(nodes[0]["rect"]), wait=wait)  # type: ignore
    return nodes[0]


def open_game_options(serial: str, game_name: str, verbose: bool = True) -> ET.Element:
    """Open GameNative -> navigate to `game_name` detail page -> open Options sheet."""
    # Start fresh on MainActivity and clear any lingering DocumentsUI picker
    adb.adb_shell(
        "am force-stop com.google.android.documentsui; am force-stop app.gamenative",
        serial=serial,
        timeout=15.0,
    )
    time.sleep(1.0)
    adb.adb_shell(
        "am start -f 0x10008000 -n app.gamenative/app.gamenative.MainActivity",
        serial=serial,
        timeout=15.0,
    )
    time.sleep(5.0)

    root = dump_ui(serial)
    # Dismiss membership / startup modal if present
    if find_nodes(root, text="Close") and find_nodes(root, text_contains="Become a member"):
        if verbose:
            print("[ui] Dismissing membership modal")
        tap_first(serial, root, text="Close", wait=1.5)
        root = dump_ui(serial)

    # Try direct tap on game tile; if not visible, use Search icon
    if not find_nodes(root, text=game_name):
        if verbose:
            print(f"[ui] '{game_name}' not on first screen — using Search")
        if tap_first(serial, root, desc="Search", wait=1.2):
            safe_q = game_name.replace(" ", "%s")
            adb.adb_shell(f"input text '{safe_q}'", serial=serial, timeout=10.0)
            time.sleep(1.5)
            root = dump_ui(serial)

    # Pick exact match on library grid (skip search EditText if searching)
    candidates = [n for n in find_nodes(root, text=game_name) if n["rect"][1] > 350]  # type: ignore
    if not candidates:
        candidates = find_nodes(root, text_contains=game_name)
    if not candidates:
        raise RuntimeError(f"Could not find game '{game_name}' in GameNative library")

    if verbose:
        print(f"[ui] Opening game detail: {candidates[0]['text']!r}")
    tap(serial, center(candidates[0]["rect"]), wait=2.0)  # type: ignore

    # Tap Options button on game detail screen (retry up to 3x in case transition was still animating)
    for attempt in range(3):
        root = dump_ui(serial)
        if find_nodes(root, text="Quick Actions") or find_nodes(root, text="Edit container"):
            return root
        opt = tap_first(serial, root, desc="Options", wait=1.8)
        if not opt and attempt == 2:
            raise RuntimeError("Could not find 'Options' button on game detail page")

    root = dump_ui(serial)
    if not (find_nodes(root, text="Quick Actions") or find_nodes(root, text="Edit container")):
        raise RuntimeError("Tapped 'Options' but Options sheet did not open")
    return root


def scroll_sheet_to_text(serial: str, target_text: str, max_steps: int = 8, verbose: bool = True) -> ET.Element:
    """Gently drag the Options sheet until `target_text` is visible (no fling overshoot)."""
    root = dump_ui(serial)
    for step in range(max_steps):
        if find_nodes(root, text=target_text):
            return root
        # If we already scrolled past Container section (Cloud Saves / Help & Info visible at top), drag back up
        if find_nodes(root, text="Cloud Saves") and not find_nodes(root, text="Quick Actions"):
            if verbose:
                print(f"[ui] Overshot '{target_text}', scrolling back up (step {step+1})")
            swipe(serial, 600, 900, 600, 1500, ms=450, wait=0.8)
        else:
            if verbose:
                print(f"[ui] Scrolling Options sheet for '{target_text}' (step {step+1})")
            swipe(serial, 600, 1650, 600, 950, ms=450, wait=0.8)
        root = dump_ui(serial)
    raise RuntimeError(f"Could not find {target_text!r} in Options sheet after {max_steps} drags")


def _select_file_in_documentsui(serial: str, filename: str, verbose: bool = True) -> None:
    """Navigate Android DocumentsUI picker to `Download/<filename>` and select it."""
    # Wait up to ~8s for DocumentsUI picker to finish animating open
    root = dump_ui(serial)
    for _ in range(6):
        if (
            find_nodes(root, text=filename)
            or find_nodes(root, desc_contains="Show roots")
            or find_nodes(root, desc_contains="Open navigation drawer")
            or find_nodes(root, text="Recent files")
        ):
            break
        time.sleep(1.2)
        root = dump_ui(serial)

    # First check if the filename is already visible in the current DocumentsUI view
    node = find_nodes(root, text=filename)
    if node:
        if verbose:
            print(f"[ui] Selecting visible file {filename!r}")
        tap(serial, center(node[0]["rect"]), wait=1.8)  # type: ignore
        return

    # Navigate via Show roots -> Device storage (e.g. Pixel 10) -> Download (bypasses MediaStore Recent/Downloads lag)
    if tap_first(serial, root, desc_contains="Show roots", wait=1.2) or tap_first(
        serial, root, desc_contains="Open navigation drawer", wait=1.2
    ):
        root = dump_ui(serial)
        model = adb.adb_shell("getprop ro.product.model", serial=serial).strip()
        if model and tap_first(serial, root, text=model, wait=1.5):
            root = dump_ui(serial)
            dl_rows = [
                n for n in find_nodes(root, text="Download")
                if n["rect"] and n["rect"][1] > 350
            ]
            if dl_rows:
                tap(serial, center(dl_rows[0]["rect"]), wait=1.5)  # type: ignore
                root = dump_ui(serial)
                # Prefer Download/GameNative subfolder (clean & fast, avoids scrolling past 100+ Download files)
                if tap_first(serial, root, text="GameNative", wait=1.5):
                    root = dump_ui(serial)
                for _ in range(8):
                    node = find_nodes(root, text=filename)
                    if node:
                        if verbose:
                            print(f"[ui] Selecting {filename!r} from {model} -> Download/GameNative")
                        tap(serial, center(node[0]["rect"]), wait=1.8)  # type: ignore
                        return
                    swipe(serial, 540, 1850, 540, 650, ms=300, wait=0.7)
                    root = dump_ui(serial)
        elif tap_first(serial, root, text="Downloads", wait=1.5):
            root = dump_ui(serial)
            node = find_nodes(root, text=filename)
            if node:
                if verbose:
                    print(f"[ui] Selecting {filename!r} from Downloads")
                tap(serial, center(node[0]["rect"]), wait=1.8)  # type: ignore
                return

    # Fallback: use DocumentsUI Search button
    root = dump_ui(serial)
    if tap_first(serial, root, desc="Search", wait=1.2) or tap_first(
        serial, root, res_id_contains="option_menu_search", wait=1.2
    ):
        adb.adb_shell(f"input text '{filename}'", serial=serial, timeout=10.0)
        time.sleep(0.8)
        adb.adb_shell("input keyevent KEYCODE_ENTER", serial=serial, timeout=10.0)
        time.sleep(1.8)
        root = dump_ui(serial)
        # Tap the matching file result (avoid tapping the search EditText near the top)
        hits = [n for n in find_nodes(root, text=filename) if n["rect"][1] > 320]  # type: ignore
        if not hits:
            hits = [n for n in find_nodes(root, text_contains=Path(filename).stem) if n["rect"][1] > 320]  # type: ignore
        if hits:
            if verbose:
                print(f"[ui] Selecting search result {hits[0]['text']!r}")
            tap(serial, center(hits[0]["rect"]), wait=1.8)  # type: ignore
            return

    # Last resort: scroll down in Downloads
    for _ in range(3):
        swipe(serial, 540, 1700, 540, 600, ms=300, wait=1.0)
        root = dump_ui(serial)
        node = find_nodes(root, text=filename)
        if node:
            tap(serial, center(node[0]["rect"]), wait=1.8)  # type: ignore
            return

    raise RuntimeError(f"Could not locate {filename!r} in Android DocumentsUI picker")


def set_renderer_present_mode(
    serial: str,
    game_name: str,
    mode: str,
    already_in_options: bool = False,
    already_on_detail: bool = False,
    verbose: bool = True,
) -> None:
    """Set `Renderer Present Mode` (`fifo` or `mailbox`) in Edit container -> Graphics -> Save.

    Needed because GameNative v1.4.2's JSON importer omits `rendererPresentMode`.
    """
    if already_on_detail:
        # We're already on the game detail page right after Import — just tap Options
        for _ in range(3):
            root = dump_ui(serial)
            if find_nodes(root, text="Quick Actions") or find_nodes(root, text="Edit container"):
                break
            tap_first(serial, root, desc="Options", wait=1.5)
    elif not already_in_options:
        open_game_options(serial, game_name, verbose=verbose)
    root = dump_ui(serial)
    if not find_nodes(root, text="Edit container"):
        # Scroll back to top of Options sheet if needed
        swipe(serial, 600, 700, 600, 1900, ms=350, wait=1.0)
        root = dump_ui(serial)
    if not tap_first(serial, root, text="Edit container", wait=2.0):
        raise RuntimeError("Could not find 'Edit container' in Options sheet")

    root = dump_ui(serial)
    if not (tap_first(serial, root, desc_contains="Graphics", wait=1.5) or tap_first(serial, root, text="Graphics", wait=1.5)):
        raise RuntimeError("Could not find 'Graphics' tab/sidebar icon in Edit container")

    # Scroll content area if Renderer Present Mode is below the fold
    for _ in range(6):
        root = dump_ui(serial)
        hits = find_nodes(root, text="Renderer Present Mode")
        if hits:
            lbl = hits[0]
            tap(serial, (600, (lbl["rect"][1] + lbl["rect"][3]) // 2), wait=1.4)
            break
        swipe(serial, 600, 1800, 600, 950, ms=350, wait=0.7)
    else:
        raise RuntimeError("Could not find 'Renderer Present Mode' in Graphics tab")

    root = dump_ui(serial)
    if not tap_first(serial, root, text=mode, wait=1.4):
        raise RuntimeError(f"Could not select Renderer Present Mode {mode!r}")

    # Tap Save button (new Dec 22 UI uses bottom 'Save *' / 'Save'; older UI used top-right icon button)
    root = dump_ui(serial)
    save_hits = find_nodes(root, text_contains="Save")
    if save_hits:
        tap(serial, center(save_hits[-1]["rect"]), wait=1.8)
    else:
        save_btns = [
            n
            for n in root.iter("node")
            if n.attrib.get("class") == "android.widget.Button"
            and n.attrib.get("clickable") == "true"
            and parse_bounds(n.attrib.get("bounds", "")) is not None
            and parse_bounds(n.attrib.get("bounds", ""))[0] > 800  # type: ignore
            and parse_bounds(n.attrib.get("bounds", ""))[1] < 350  # type: ignore
        ]
        if not save_btns:
            raise RuntimeError("Could not locate Save button in Edit container")
        rect = parse_bounds(save_btns[0].attrib["bounds"])
        assert rect is not None
        tap(serial, center(rect), wait=1.8)
    if verbose:
        print(f"[ui] Saved Renderer Present Mode = {mode!r} for {game_name}")


def import_config(
    serial: str,
    game_name: str,
    local_json: Path,
    verbose: bool = True,
) -> None:
    """Push `local_json` to `/sdcard/Download/` and import it into `game_name` via GameNative UI."""
    import json

    if not local_json.exists():
        raise FileNotFoundError(f"Config not found: {local_json}")
    cfg_data = json.loads(local_json.read_text(encoding="utf-8"))
    desired_present_mode = cfg_data.get("rendererPresentMode")

    # Push into Download/GameNative so DocumentsUI sees it immediately without scrolling past user Downloads
    remote_name = "_gn_bench_import.json"
    remote_dir = "/sdcard/Download/GameNative"
    remote_path = f"{remote_dir}/{remote_name}"
    if verbose:
        print(f"[ui] Pushing {local_json.name} -> {remote_path}")
    adb.adb_shell(f"mkdir -p '{remote_dir}' && rm -f '{remote_path}'", serial=serial, timeout=10.0)
    if not adb.push_file(serial, local_json, remote_path):
        raise RuntimeError(f"Failed to push {local_json} to {remote_path}")
    # Refresh mtime and trigger modern Android MediaStore scan so DocumentsUI sees it immediately
    canonical = f"/storage/emulated/0/Download/GameNative/{remote_name}"
    adb.adb_shell(
        f"touch '{remote_path}' && "
        f"(content call --uri content://media --method scan_file --arg '{canonical}' >/dev/null 2>&1 || "
        f"am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d file://{canonical} >/dev/null 2>&1 || true)",
        serial=serial,
        timeout=10.0,
    )
    time.sleep(1.0)

    open_game_options(serial, game_name, verbose=verbose)
    root = scroll_sheet_to_text(serial, "Import config", verbose=verbose)
    if not tap_first(serial, root, text="Import config", wait=1.5):
        raise RuntimeError("Could not tap 'Import config' in Options sheet")

    _select_file_in_documentsui(serial, remote_name, verbose=verbose)

    # Check if GameNative shows a confirmation dialog (e.g. "Import" / "Confirm" / "OK")
    time.sleep(1.0)
    root = dump_ui(serial)
    for confirm_label in ("Import", "Confirm", "Apply", "OK", "Yes"):
        if tap_first(serial, root, text=confirm_label, wait=1.5):
            if verbose:
                print(f"[ui] Confirmed import dialog via {confirm_label!r}")
            break
    if verbose:
        print(f"[ui] Import complete for {game_name} ({remote_name})")

    # GameNative v1.4.2 JSON import resets rendererPresentMode to fifo; sync via Graphics tab right from detail page
    if desired_present_mode in ("fifo", "mailbox"):
        if verbose:
            print(f"[ui] Syncing rendererPresentMode={desired_present_mode!r} via Graphics tab...")
        try:
            set_renderer_present_mode(
                serial, game_name, desired_present_mode, already_on_detail=True, verbose=verbose
            )
        except Exception:
            set_renderer_present_mode(
                serial, game_name, desired_present_mode, already_on_detail=False, verbose=verbose
            )


def export_config(
    serial: str,
    game_name: str,
    local_out: Path,
    verbose: bool = True,
) -> Path:
    """Export `game_name`'s current container config from GameNative UI and pull it to `local_out`."""
    pre_files = set(
        adb.adb_shell("ls -1 /sdcard/Download/*.json 2>/dev/null || true", serial=serial).splitlines()
    )
    pre_mtimes = adb.adb_shell(
        "stat -c '%Y %n' /sdcard/Download/*.json 2>/dev/null || true", serial=serial
    )

    open_game_options(serial, game_name, verbose=verbose)
    root = scroll_sheet_to_text(serial, "Export config", verbose=verbose)
    if not tap_first(serial, root, text="Export config", wait=1.8):
        raise RuntimeError("Could not tap 'Export config' in Options sheet")

    # DocumentsUI Save dialog -> tap SAVE
    root = dump_ui(serial)
    if not (
        tap_first(serial, root, text="SAVE", wait=2.0)
        or tap_first(serial, root, text="Save", wait=2.0)
        or tap_first(serial, root, res_id_contains="button1", wait=2.0)
    ):
        raise RuntimeError("Could not find SAVE button in DocumentsUI export dialog")

    # Wait briefly and detect newest modified .json in /sdcard/Download
    time.sleep(1.5)
    post_list = adb.adb_shell(
        "ls -1t /sdcard/Download/*.json 2>/dev/null || true", serial=serial
    ).splitlines()
    post_mtimes = adb.adb_shell(
        "stat -c '%Y %n' /sdcard/Download/*.json 2>/dev/null || true", serial=serial
    )
    new_files = [f for f in post_list if f and f not in pre_files]
    chosen = new_files[0] if new_files else (post_list[0] if post_list and post_mtimes != pre_mtimes else None)
    if not chosen:
        raise RuntimeError("Export succeeded in UI but no new/updated .json found in /sdcard/Download")

    local_out.parent.mkdir(parents=True, exist_ok=True)
    if not adb.pull_file(serial, chosen, local_out):
        raise RuntimeError(f"Failed to pull exported config {chosen}")
    if verbose:
        print(f"[ui] Exported {chosen} -> {local_out}")
    return local_out


def main() -> int:
    p = argparse.ArgumentParser(description="Automate GameNative config import/export via uiautomator")
    p.add_argument("--serial", default=None)
    sub = p.add_subparsers(dest="cmd", required=True)

    imp = sub.add_parser("import", help="Push & import a JSON config into a GameNative game")
    imp.add_argument("--game-name", required=True, help="Exact game title in GameNative UI (e.g. Portal)")
    imp.add_argument("--config", type=Path, required=True, help="Local JSON config to import")

    exp = sub.add_parser("export", help="Export a GameNative game's current config to local disk")
    exp.add_argument("--game-name", required=True, help="Exact game title in GameNative UI (e.g. Portal)")
    exp.add_argument("--out", type=Path, required=True, help="Local output JSON path")

    args = p.parse_args()
    serial = adb.detect_device(args.serial)
    if args.cmd == "import":
        import_config(serial, args.game_name, args.config)
    elif args.cmd == "export":
        export_config(serial, args.game_name, args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
