from __future__ import annotations

import argparse
import json
import os
from typing import Any, Dict, Optional


def _read_segment_json(seg_dir: str) -> Optional[Dict[str, Any]]:
    p = os.path.join(seg_dir, "segment.json")
    try:
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def _infer_label(seg: Dict[str, Any]) -> str:
    reason = str(seg.get("reason", ""))
    extra = seg.get("extra") or {}

    if reason == "game_over":
        return "game_over"

    # Prefer explicit hint from extra.
    if isinstance(extra, dict) and extra.get("auto_label"):
        return str(extra.get("auto_label"))

    ocr = (extra.get("ocr_signals") if isinstance(extra, dict) else None) or {}
    if isinstance(ocr, dict):
        if ocr.get("game_over"):
            return "game_over"
        if ocr.get("yesno"):
            return "stuck_yesno"
        if ocr.get("pause") or ocr.get("map") or ocr.get("item") or ocr.get("equip"):
            return "stuck_in_menu"

    if reason == "stuck":
        return "stuck"

    return reason or "unknown"


def _label_file_path(seg_dir: str) -> str:
    return os.path.join(seg_dir, "label.txt")


def _has_manual_label(text: str) -> bool:
    for line in (text or "").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        return True
    return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--record-dir", required=True, help="runs/<run_name> directory")
    ap.add_argument("--overwrite", action="store_true", help="Overwrite existing non-empty labels")
    args = ap.parse_args()

    failures_dir = os.path.join(str(args.record_dir), "failures")
    if not os.path.isdir(failures_dir):
        raise SystemExit(f"No failures dir: {failures_dir}")

    n_total = 0
    n_written = 0
    for name in sorted(os.listdir(failures_dir)):
        seg_dir = os.path.join(failures_dir, name)
        if not os.path.isdir(seg_dir):
            continue
        seg = _read_segment_json(seg_dir)
        if not seg:
            continue

        n_total += 1
        label = _infer_label(seg)

        lp = _label_file_path(seg_dir)
        existing = ""
        try:
            with open(lp, "r", encoding="utf-8") as f:
                existing = f.read()
        except FileNotFoundError:
            existing = ""

        if existing and _has_manual_label(existing) and not args.overwrite:
            continue

        with open(lp, "w", encoding="utf-8") as f:
            f.write("# Auto-labeled. Edit if wrong.\n")
            f.write("# Examples: game_over, stuck_in_menu, door_prompt_loop, combat_death\n")
            f.write(label + "\n")
        n_written += 1

    print(f"Auto-labeled segments: {n_written}/{n_total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
