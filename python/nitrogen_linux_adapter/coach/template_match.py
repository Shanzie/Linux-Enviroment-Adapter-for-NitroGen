from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image


@dataclass(frozen=True)
class Template:
    label: str
    path: str
    vec: np.ndarray  # float32, shape (N,)


def _img_to_vec(img: Image.Image, size: int = 64) -> np.ndarray:
    """Convert to a small grayscale normalized vector."""
    g = img.convert("L").resize((size, size), Image.BILINEAR)
    v = np.asarray(g, dtype=np.float32).reshape(-1) / 255.0
    return v


def _mad(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.mean(np.abs(a - b)))


def load_templates(templates_dir: str, size: int = 64) -> List[Template]:
    """Load templates from a directory layout:

    templates_dir/
      inventory/*.png
      map/*.png
      gameplay/*.png  (optional)

    Label is the immediate subfolder name.
    """
    out: List[Template] = []
    if not templates_dir:
        return out

    for label in sorted(os.listdir(templates_dir)):
        sub = os.path.join(templates_dir, label)
        if not os.path.isdir(sub):
            continue
        for name in sorted(os.listdir(sub)):
            if not name.lower().endswith((".png", ".jpg", ".jpeg", ".bmp")):
                continue
            path = os.path.join(sub, name)
            try:
                img = Image.open(path)
                vec = _img_to_vec(img, size=size)
                out.append(Template(label=label, path=path, vec=vec))
            except Exception:
                continue

    return out


def classify_by_templates(
    obs: Image.Image,
    templates: List[Template],
    *,
    size: int = 64,
) -> Tuple[Optional[str], Optional[float], Optional[str]]:
    """Return (best_label, best_distance, best_path). Distance is MAD in [0..1]."""
    if not templates:
        return None, None, None

    v = _img_to_vec(obs, size=size)
    best: Optional[Tuple[str, float, str]] = None
    for t in templates:
        d = _mad(v, t.vec)
        if best is None or d < best[1]:
            best = (t.label, d, t.path)

    if best is None:
        return None, None, None
    return best[0], best[1], best[2]
