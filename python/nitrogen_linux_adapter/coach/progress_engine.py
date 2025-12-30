from __future__ import annotations

import re
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Deque, Dict, Optional, Tuple

import numpy as np
from PIL import Image, ImageFilter

from ..progress_memory import dhash64, hex64
from .ocr_ui import OcrResult


def _img_gray_vec(img: Image.Image, *, size: int) -> np.ndarray:
    g = img.convert("L").resize((size, size), Image.BILINEAR)
    return (np.asarray(g, dtype=np.float32).reshape(-1) / 255.0).astype(np.float32)


def _mad(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.mean(np.abs(a - b)))


def _hist16(v: np.ndarray) -> np.ndarray:
    # v: [0..1] float
    bins = 16
    h, _ = np.histogram(v, bins=bins, range=(0.0, 1.0))
    h = h.astype(np.float32)
    s = float(np.sum(h))
    if s <= 0:
        return np.ones((bins,), dtype=np.float32) / float(bins)
    return h / s


def _hist_l1(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.sum(np.abs(a - b)))


def _normalize_ocr_text(ocr: Optional[OcrResult]) -> str:
    if ocr is None or not ocr.ok:
        return ""
    s = (ocr.text_upper or "").strip()
    if not s:
        return ""

    # OCR on full frames is noisy. Normalize aggressively and discard low-signal outputs.
    s = s.upper()
    s = re.sub(r"[^A-Z0-9]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()

    if not s:
        return ""

    tokens = [t for t in s.split(" ") if len(t) >= 3]
    if len(tokens) < 2 and len(s) < 12:
        return ""

    out = " ".join(tokens)
    return out[:240]


def _stable_scene_hash(img: Image.Image) -> str:
    # Blur slightly before dHash to reduce single-pixel grain causing hash flips.
    g = img.convert("L").filter(ImageFilter.GaussianBlur(radius=1.0))
    return hex64(dhash64(g))


@dataclass(frozen=True)
class ProgressSummary:
    # Time
    now_s: float

    # Scene
    scene_hash: str
    new_scene_5s: bool
    scene_revisit_60s: int

    # Visual motion
    motion_mad: float
    motion_ema: float
    low_motion_s: float

    # Visual event proxy
    hist_delta: float
    hist_spike: bool

    # OCR
    ocr_ok: bool
    ocr_text: str
    ocr_changed: bool
    text_stable_s: float
    ui_present: bool
    ui_kind: Optional[str]

    # Control telemetry (optional)
    right_mag: float
    spin_signature: bool

    # Decisions
    progress_score: int
    progress_ok: bool
    progress_bad: bool
    stuck_mode: Optional[str]
    stuck_triggered: bool

    details: Dict[str, Any]


@dataclass
class ProgressEngineConfig:
    # Downscale size for motion/hist computation.
    vec_size: int = 64

    # Motion thresholds
    stuck_seconds: float = 10.0
    stuck_threshold_mad: float = 0.010

    # Heuristics thresholds
    hist_spike_threshold: float = 0.22
    loop_revisit_threshold_60s: int = 8

    # Spin signature thresholds (on normalized [-1..1] axes)
    spin_right_mag_threshold: float = 0.45
    spin_motion_ema_max: float = 0.012

    # Progress score gating
    ok_threshold: int = 1
    bad_threshold: int = -1


class ProgressEngine:
    """Cheap pixel-only progress + stuck signal engine.

    This is deliberately game-agnostic, but the default thresholds are chosen to
    work reasonably in RE-style fixed-camera games.

    Call `update()` whenever you have a new observation (even if it’s the same frame).
    """

    def __init__(self, cfg: ProgressEngineConfig):
        self.cfg = cfg

        self._last_vec: Optional[np.ndarray] = None
        self._last_hist: Optional[np.ndarray] = None
        self._motion_ema: float = 0.0
        self._last_update_s: float = 0.0

        self._last_motion_s: float = time.time()
        self._last_stuck_fire_s: float = 0.0

        # Rolling scene windows
        self._scene_5s: Deque[Tuple[float, str]] = deque()
        self._scene_60s: Deque[Tuple[float, str]] = deque()

        # OCR change tracking
        self._ocr_stable_text: str = ""
        self._ocr_candidate_text: str = ""
        self._ocr_candidate_count: int = 0
        self._last_ocr_change_s: float = 0.0

    def _update_windows(self, now_s: float, scene_hash: str) -> Tuple[bool, int]:
        self._scene_5s.append((now_s, scene_hash))
        self._scene_60s.append((now_s, scene_hash))

        cutoff_5 = now_s - 5.0
        while self._scene_5s and self._scene_5s[0][0] < cutoff_5:
            self._scene_5s.popleft()

        cutoff_60 = now_s - 60.0
        while self._scene_60s and self._scene_60s[0][0] < cutoff_60:
            self._scene_60s.popleft()

        new_scene_5s = True
        for _, h in list(self._scene_5s)[:-1]:
            if h == scene_hash:
                new_scene_5s = False
                break

        revisit_60 = 0
        for _, h in self._scene_60s:
            if h == scene_hash:
                revisit_60 += 1

        return new_scene_5s, revisit_60

    def _ui_from_ocr(self, ocr: Optional[OcrResult]) -> Tuple[bool, Optional[str]]:
        if ocr is None or not ocr.ok:
            return False, None
        s = ocr.signals
        if s.game_over:
            return True, "game_over"
        if s.yesno:
            return True, "yesno"
        if s.pause:
            return True, "pause"
        if s.map:
            return True, "map"
        if s.item or s.equip:
            return True, "inventory"
        return False, None

    def update(
        self,
        obs: Image.Image,
        *,
        now_s: Optional[float] = None,
        ocr: Optional[OcrResult] = None,
        right_mag: float = 0.0,
    ) -> ProgressSummary:
        now_s = float(time.time() if now_s is None else now_s)

        vec = _img_gray_vec(obs, size=int(self.cfg.vec_size))
        hist = _hist16(vec)

        if self._last_vec is None:
            motion_mad = 1.0
        else:
            motion_mad = _mad(vec, self._last_vec)

        if self._last_hist is None:
            hist_delta = 0.0
        else:
            hist_delta = _hist_l1(hist, self._last_hist)

        # EMA with a small time constant for stability.
        dt = max(0.0, now_s - float(self._last_update_s or now_s))
        tau = 0.6
        alpha = 1.0 if dt <= 0 else min(1.0, dt / tau)
        self._motion_ema = float((1.0 - alpha) * self._motion_ema + alpha * motion_mad)
        self._last_update_s = now_s

        # Stuck timer is driven by motion threshold.
        if motion_mad > float(self.cfg.stuck_threshold_mad):
            self._last_motion_s = now_s

        low_motion_s = max(0.0, now_s - float(self._last_motion_s))

        # Scene hash + loop windows.
        scene_hash = _stable_scene_hash(obs)
        new_scene_5s, revisit_60 = self._update_windows(now_s, scene_hash)

        # OCR changes.
        ocr_text = _normalize_ocr_text(ocr)
        ocr_ok = bool(ocr is not None and ocr.ok)
        ocr_changed = False
        if not ocr_text:
            # No usable text this tick; clear candidate but keep stable text.
            self._ocr_candidate_text = ""
            self._ocr_candidate_count = 0
        elif ocr_text == self._ocr_stable_text:
            # Stable; clear any pending candidate.
            self._ocr_candidate_text = ""
            self._ocr_candidate_count = 0
        else:
            # Candidate change: require the same normalized text twice in a row.
            if ocr_text == self._ocr_candidate_text:
                self._ocr_candidate_count += 1
            else:
                self._ocr_candidate_text = ocr_text
                self._ocr_candidate_count = 1

            if self._ocr_candidate_count >= 2:
                ocr_changed = True
                self._ocr_stable_text = self._ocr_candidate_text
                self._ocr_candidate_text = ""
                self._ocr_candidate_count = 0
                self._last_ocr_change_s = now_s
        text_stable_s = max(0.0, now_s - float(self._last_ocr_change_s or now_s))

        ui_present, ui_kind = self._ui_from_ocr(ocr)

        hist_spike = hist_delta >= float(self.cfg.hist_spike_threshold)

        spin_signature = (right_mag >= float(self.cfg.spin_right_mag_threshold)) and (
            self._motion_ema <= float(self.cfg.spin_motion_ema_max)
        )

        # Progress score (event-driven)
        score = 0
        # dHash can still flip with minor noise; only treat it as progress if
        # we also see a stronger visual event.
        if new_scene_5s and (hist_spike or self._motion_ema >= 0.020):
            score += 2
        if self._motion_ema >= max(float(self.cfg.stuck_threshold_mad) * 2.0, 0.015):
            score += 1
        if hist_spike:
            score += 1
        # Only treat OCR change as progress if it looks like meaningful text,
        # or if OCR thinks we're in a UI.
        if ocr_changed and (ui_present or len(ocr_text) >= 16):
            score += 1
        if revisit_60 > int(self.cfg.loop_revisit_threshold_60s):
            score -= 2
        if spin_signature:
            score -= 2

        progress_ok = score >= int(self.cfg.ok_threshold)
        progress_bad = score <= int(self.cfg.bad_threshold)

        # Stuck modes (actionable)
        stuck_mode: Optional[str] = None
        if ui_present:
            stuck_mode = "stuck_ui"
        elif spin_signature and low_motion_s >= max(1.0, float(self.cfg.stuck_seconds) * 0.25):
            stuck_mode = "stuck_spin"
        elif revisit_60 > int(self.cfg.loop_revisit_threshold_60s) and low_motion_s >= float(self.cfg.stuck_seconds):
            stuck_mode = "stuck_loop"
        elif low_motion_s >= float(self.cfg.stuck_seconds):
            stuck_mode = "stuck_geometry"

        # Stuck trigger: edge-triggered by stuck_seconds with a small re-arm delay.
        stuck_triggered = False
        if stuck_mode is not None and low_motion_s >= float(self.cfg.stuck_seconds):
            # rearm every ~2 seconds
            if (now_s - float(self._last_stuck_fire_s)) >= 2.0:
                stuck_triggered = True
                self._last_stuck_fire_s = now_s

        details: Dict[str, Any] = {
            "cfg": {
                "vec_size": int(self.cfg.vec_size),
                "stuck_seconds": float(self.cfg.stuck_seconds),
                "stuck_threshold_mad": float(self.cfg.stuck_threshold_mad),
                "hist_spike_threshold": float(self.cfg.hist_spike_threshold),
                "loop_revisit_threshold_60s": int(self.cfg.loop_revisit_threshold_60s),
            }
        }

        self._last_vec = vec
        self._last_hist = hist

        return ProgressSummary(
            now_s=now_s,
            scene_hash=scene_hash,
            new_scene_5s=bool(new_scene_5s),
            scene_revisit_60s=int(revisit_60),
            motion_mad=float(motion_mad),
            motion_ema=float(self._motion_ema),
            low_motion_s=float(low_motion_s),
            hist_delta=float(hist_delta),
            hist_spike=bool(hist_spike),
            ocr_ok=bool(ocr_ok),
            ocr_text=str(ocr_text),
            ocr_changed=bool(ocr_changed),
            text_stable_s=float(text_stable_s),
            ui_present=bool(ui_present),
            ui_kind=ui_kind,
            right_mag=float(right_mag),
            spin_signature=bool(spin_signature),
            progress_score=int(score),
            progress_ok=bool(progress_ok),
            progress_bad=bool(progress_bad),
            stuck_mode=stuck_mode,
            stuck_triggered=bool(stuck_triggered),
            details=details,
        )
