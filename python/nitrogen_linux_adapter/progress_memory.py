from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

import numpy as np
from PIL import Image


def _ensure_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)


def dhash64(img: Image.Image, size: int = 9) -> int:
    """Difference-hash (dHash) returning a 64-bit int.

    Uses a (9x8) grayscale resize and compares adjacent pixels horizontally.
    """
    # 9x8 gives 8 comparisons per row -> 64 bits
    g = img.convert("L").resize((size, size - 1), Image.BILINEAR)
    a = np.asarray(g, dtype=np.int16)
    diff = a[:, 1:] > a[:, :-1]
    bits = diff.astype(np.uint8).reshape(-1)
    out = 0
    for b in bits[:64]:
        out = (out << 1) | int(b)
    return int(out)


def hex64(x: int) -> str:
    return f"{int(x) & ((1<<64)-1):016x}"


@dataclass
class ProgressSignal:
    state: str
    changed: bool
    novel: bool


class ProgressMemory:
    """Online progress memory.

    Tracks:
    - per-run novelty (seen state hashes)
    - a lightweight mapping from state_hash -> best nudge to try when stuck

    The only thing it "learns" is: which nudge tends to lead to a state change.
    """

    def __init__(self, *, persist_path: str = ""):
        self.persist_path = str(persist_path or "")

        self.seen: set[str] = set()

        # state_hash -> nudge -> {succ, total}
        self.nudge_stats: Dict[str, Dict[str, Dict[str, int]]] = {}

        # pending outcome: (state_hash, nudge, start_ts)
        self._pending: Optional[Tuple[str, str, float]] = None

        self._last_state: Optional[str] = None

        if self.persist_path:
            self._load(self.persist_path)

    def _load(self, path: str) -> None:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            stats = data.get("nudge_stats", {})
            if isinstance(stats, dict):
                self.nudge_stats = stats
        except FileNotFoundError:
            return
        except Exception:
            return

    def save(self) -> None:
        if not self.persist_path:
            return
        _ensure_dir(os.path.dirname(self.persist_path) or ".")
        tmp = self.persist_path + ".tmp"
        data = {
            "version": 1,
            "saved_ts": time.time(),
            "nudge_stats": self.nudge_stats,
        }
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, self.persist_path)

    def observe(self, img: Image.Image) -> ProgressSignal:
        s = hex64(dhash64(img))
        changed = (self._last_state is not None and s != self._last_state)
        novel = s not in self.seen
        self.seen.add(s)
        self._last_state = s
        return ProgressSignal(state=s, changed=changed, novel=novel)

    def note_nudge_started(self, state: str, nudge: str) -> None:
        self._pending = (str(state), str(nudge), time.time())

    def note_progress(self, new_state: str, *, window_s: float = 6.0) -> Optional[Dict[str, Any]]:
        """Call when we believe progress happened (state changed)."""
        if self._pending is None:
            return None
        s0, nudge, t0 = self._pending
        dt = time.time() - float(t0)
        self._pending = None

        succ = (dt <= float(window_s)) and (str(new_state) != str(s0))
        st = self.nudge_stats.setdefault(str(s0), {}).setdefault(str(nudge), {"succ": 0, "total": 0})
        st["total"] = int(st.get("total", 0)) + 1
        if succ:
            st["succ"] = int(st.get("succ", 0)) + 1
        return {"state": s0, "nudge": nudge, "dt": dt, "success": bool(succ)}

    def choose_nudge(self, state: str) -> Optional[Tuple[str, Dict[str, Any]]]:
        """Return best nudge for a given state, if we have stats."""
        per = self.nudge_stats.get(str(state))
        if not per:
            return None

        best = None
        best_score = -1.0
        best_meta: Dict[str, Any] = {}
        for nudge, st in per.items():
            total = int(st.get("total", 0))
            succ = int(st.get("succ", 0))
            if total <= 0:
                continue
            # simple smoothed success rate
            score = (succ + 1.0) / (total + 2.0)
            if score > best_score:
                best_score = score
                best = nudge
                best_meta = {"succ": succ, "total": total, "score": score}
        if best is None:
            return None
        return str(best), best_meta
