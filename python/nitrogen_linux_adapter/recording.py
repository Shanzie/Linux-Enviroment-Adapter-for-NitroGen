from __future__ import annotations

import json
import os
import time
import io
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image


def _ensure_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)


@dataclass
class RecordConfig:
    root_dir: str
    frame_hz: float = 2.0
    ring_seconds: float = 25.0

    # If set >0, samples a separate high-rate ring buffer for failure dumps.
    # This is intended to support future retraining on failure segments without
    # writing an enormous full-run frame corpus.
    ring_hz: float = 0.0

    # If true, ring frames are stored in memory as JPEG bytes and only written
    # to disk when dump_failure_segment() is called.
    ring_in_memory: bool = True

    # JPEG quality for ring_in_memory frames.
    ring_jpeg_quality: int = 85


class RunRecorder:
    """Always-on run recorder.

    - Writes a JSONL event log (actions + decisions + OCR + planner state)
    - Writes frames at a low rate (frame_hz)
    - Maintains a ring buffer so we can dump the last N seconds on failure
    """

    def __init__(self, cfg: RecordConfig):
        self.cfg = cfg
        _ensure_dir(cfg.root_dir)

        self.frames_dir = os.path.join(cfg.root_dir, "frames")
        self.failures_dir = os.path.join(cfg.root_dir, "failures")
        _ensure_dir(self.frames_dir)
        _ensure_dir(self.failures_dir)

        self.events_path = os.path.join(cfg.root_dir, "events.jsonl")
        self._events_f = open(self.events_path, "a", encoding="utf-8")

        self._last_frame_ts = 0.0
        self._frame_idx = 0

        self._last_ring_ts = 0.0
        self._ring_idx = 0

        # ring buffers:
        # - low-rate: (ts, frame_path, meta)
        # - hi-rate (optional): either (ts, jpeg_bytes, meta) or (ts, frame_path, meta)
        self._ring: List[Tuple[float, str, Dict[str, Any]]] = []
        self._ring_hi: List[Tuple[float, Any, Dict[str, Any]]] = []

    def close(self) -> None:
        try:
            self._events_f.flush()
            self._events_f.close()
        except Exception:
            pass

    def log_event(self, event: Dict[str, Any]) -> None:
        event = dict(event)
        event.setdefault("ts", time.time())
        self._events_f.write(json.dumps(event, ensure_ascii=False) + "\n")
        self._events_f.flush()

    def maybe_record_frame(self, img: Image.Image, *, meta: Optional[Dict[str, Any]] = None) -> Optional[str]:
        hz = float(self.cfg.frame_hz)
        if hz <= 0:
            return None

        now = time.time()
        period = 1.0 / hz
        if (now - self._last_frame_ts) < period:
            return None

        path = os.path.join(self.frames_dir, f"frame_{self._frame_idx:08d}.png")
        self._frame_idx += 1
        self._last_frame_ts = now

        img.save(path)
        m = dict(meta or {})
        m.update({"frame_path": path})

        # push to ring
        self._ring.append((now, path, m))
        cutoff = now - float(self.cfg.ring_seconds)
        # trim
        while self._ring and self._ring[0][0] < cutoff:
            self._ring.pop(0)

        return path

    def maybe_record_ring_frame(self, img: Image.Image, *, meta: Optional[Dict[str, Any]] = None) -> None:
        """Sample a high-rate ring buffer for failure segment dumps.

        This does not write to frames_dir unless ring_in_memory is False.
        """
        hz = float(self.cfg.ring_hz)
        if hz <= 0:
            return

        now = time.time()
        period = 1.0 / hz
        if (now - self._last_ring_ts) < period:
            return

        self._last_ring_ts = now

        m = dict(meta or {})
        if self.cfg.ring_in_memory:
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=int(self.cfg.ring_jpeg_quality))
            payload = buf.getvalue()
            m.update({"ring_format": "jpeg", "ring_len": len(payload)})
            self._ring_hi.append((now, payload, m))
        else:
            path = os.path.join(self.frames_dir, f"ring_{self._ring_idx:08d}.jpg")
            self._ring_idx += 1
            img.save(path, format="JPEG", quality=int(self.cfg.ring_jpeg_quality))
            m.update({"frame_path": path, "ring_format": "jpg"})
            self._ring_hi.append((now, path, m))

        cutoff = now - float(self.cfg.ring_seconds)
        while self._ring_hi and self._ring_hi[0][0] < cutoff:
            self._ring_hi.pop(0)

    def dump_failure_segment(self, reason: str, *, extra: Optional[Dict[str, Any]] = None) -> str:
        ts = time.strftime("%Y%m%d_%H%M%S")
        seg_dir = os.path.join(self.failures_dir, f"{ts}_{reason}")
        _ensure_dir(seg_dir)

        seg_frames: List[Dict[str, Any]] = [{"ts": t, "path": p, "meta": m} for (t, p, m) in self._ring]

        # Persist hi-rate ring frames into the segment dir if enabled.
        hi_dir = os.path.join(seg_dir, "ring_frames")
        hi_frames: List[Dict[str, Any]] = []
        if self._ring_hi:
            _ensure_dir(hi_dir)
            for idx, (t, payload, m) in enumerate(self._ring_hi):
                if self.cfg.ring_in_memory:
                    rel = os.path.join("ring_frames", f"ring_{idx:08d}.jpg")
                    out_path = os.path.join(seg_dir, rel)
                    with open(out_path, "wb") as f:
                        f.write(payload)
                    hi_frames.append({"ts": t, "path": rel, "meta": m})
                else:
                    # Already written to frames_dir; reference it.
                    hi_frames.append({"ts": t, "path": str(payload), "meta": m})

        segment = {
            "reason": reason,
            "ts": time.time(),
            "extra": extra or {},
            "frames": seg_frames,
            "ring_frames": hi_frames,
        }
        with open(os.path.join(seg_dir, "segment.json"), "w", encoding="utf-8") as f:
            json.dump(segment, f, indent=2, ensure_ascii=False)

        # Create a simple label file (auto-filled when possible) the user can edit.
        auto = None
        if isinstance(extra, dict):
            auto = extra.get("auto_label")
        with open(os.path.join(seg_dir, "label.txt"), "w", encoding="utf-8") as f:
            f.write("# Add a short label for this failure segment.\n")
            f.write("# Examples: game_over, stuck_in_menu, door_prompt_loop, combat_death\n")
            if auto:
                f.write(f"{auto}\n")

        return seg_dir
