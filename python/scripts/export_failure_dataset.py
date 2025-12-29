from __future__ import annotations

import argparse
import json
import os
import shutil
from typing import Any, Dict, Iterable, List, Optional, Tuple


def _ensure_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)


def _read_json(path: str) -> Optional[Dict[str, Any]]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return ""


def _write_json(path: str, data: Dict[str, Any]) -> None:
    _ensure_dir(os.path.dirname(path) or ".")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def _iter_jsonl(path: str) -> Iterable[Dict[str, Any]]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except Exception:
                    continue
    except FileNotFoundError:
        return


def _has_manual_label(text: str) -> bool:
    for line in (text or "").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        return True
    return False


def _extract_label(seg_dir: str, seg: Dict[str, Any]) -> str:
    label_txt = _read_text(os.path.join(seg_dir, "label.txt"))
    if _has_manual_label(label_txt):
        for line in label_txt.splitlines():
            s = line.strip()
            if s and not s.startswith("#"):
                return s
    extra = seg.get("extra") or {}
    if isinstance(extra, dict) and extra.get("auto_label"):
        return str(extra.get("auto_label"))
    reason = str(seg.get("reason", ""))
    return reason or "unknown"


def _segment_time_bounds(seg: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    frames = seg.get("ring_frames") or seg.get("frames") or []
    ts: List[float] = []
    if isinstance(frames, list):
        for fr in frames:
            if isinstance(fr, dict) and isinstance(fr.get("ts"), (int, float)):
                ts.append(float(fr["ts"]))
    if not ts:
        return None
    return min(ts), max(ts)


def _copy_tree_files(src_dir: str, dst_dir: str) -> int:
    if not os.path.isdir(src_dir):
        return 0
    _ensure_dir(dst_dir)
    n = 0
    for name in sorted(os.listdir(src_dir)):
        sp = os.path.join(src_dir, name)
        if not os.path.isfile(sp):
            continue
        shutil.copy2(sp, os.path.join(dst_dir, name))
        n += 1
    return n


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--record-dir", required=True, help="runs/<run_name>")
    ap.add_argument("--out", required=True, help="output dataset directory")
    ap.add_argument(
        "--include-sparse",
        action="store_true",
        help="Include segments that only have low-rate frames (no ring_frames).",
    )
    args = ap.parse_args()

    run_dir = os.path.abspath(str(args.record_dir))
    failures_dir = os.path.join(run_dir, "failures")
    events_path = os.path.join(run_dir, "events.jsonl")
    if not os.path.isdir(failures_dir):
        raise SystemExit(f"No failures dir: {failures_dir}")

    out_root = os.path.abspath(str(args.out))
    _ensure_dir(out_root)

    manifest_path = os.path.join(out_root, "manifest.jsonl")
    segments_out = os.path.join(out_root, "segments")
    _ensure_dir(segments_out)

    n_total = 0
    n_exported = 0

    with open(manifest_path, "w", encoding="utf-8") as mf:
        for seg_name in sorted(os.listdir(failures_dir)):
            seg_dir = os.path.join(failures_dir, seg_name)
            if not os.path.isdir(seg_dir):
                continue

            seg = _read_json(os.path.join(seg_dir, "segment.json"))
            if not seg:
                continue

            n_total += 1

            has_ring_dir = os.path.isdir(os.path.join(seg_dir, "ring_frames"))
            if not has_ring_dir and not args.include_sparse:
                continue

            label = _extract_label(seg_dir, seg)
            bounds = _segment_time_bounds(seg)
            if bounds is None:
                continue
            t0, t1 = bounds

            # Filter run events within the segment time window.
            seg_events: List[Dict[str, Any]] = []
            for ev in _iter_jsonl(events_path):
                ts = ev.get("ts")
                if not isinstance(ts, (int, float)):
                    continue
                tsf = float(ts)
                if tsf < t0 or tsf > t1:
                    continue
                seg_events.append(ev)

            seg_out_dir = os.path.join(segments_out, seg_name)
            frames_out_dir = os.path.join(seg_out_dir, "frames")
            _ensure_dir(seg_out_dir)

            # Copy frames
            n_frames = 0
            if has_ring_dir:
                n_frames = _copy_tree_files(os.path.join(seg_dir, "ring_frames"), frames_out_dir)
            else:
                # fallback: low-rate frames (paths are absolute in segment.json)
                n_frames = 0
                for fr in (seg.get("frames") or []):
                    if not isinstance(fr, dict):
                        continue
                    p = fr.get("path")
                    if not isinstance(p, str):
                        continue
                    if not os.path.isabs(p):
                        p = os.path.join(run_dir, p)
                    if os.path.isfile(p):
                        _ensure_dir(frames_out_dir)
                        shutil.copy2(p, os.path.join(frames_out_dir, os.path.basename(p)))
                        n_frames += 1

            # Write per-segment metadata
            out_seg_json = {
                "segment_id": seg_name,
                "label": label,
                "t0": t0,
                "t1": t1,
                "n_frames": n_frames,
                "reason": seg.get("reason"),
                "extra": seg.get("extra"),
            }
            _write_json(os.path.join(seg_out_dir, "segment_meta.json"), out_seg_json)

            with open(os.path.join(seg_out_dir, "events.jsonl"), "w", encoding="utf-8") as f:
                for ev in seg_events:
                    f.write(json.dumps(ev, ensure_ascii=False) + "\n")

            # Copy label.txt for convenience
            label_path = os.path.join(seg_dir, "label.txt")
            if os.path.isfile(label_path):
                shutil.copy2(label_path, os.path.join(seg_out_dir, "label.txt"))

            # Append manifest record
            mf.write(
                json.dumps(
                    {
                        "segment_id": seg_name,
                        "label": label,
                        "path": os.path.relpath(seg_out_dir, out_root),
                        "frames": os.path.relpath(frames_out_dir, out_root),
                        "t0": t0,
                        "t1": t1,
                        "n_frames": n_frames,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )

            n_exported += 1

    print(f"Exported segments: {n_exported}/{n_total}")
    print(f"Wrote: {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
