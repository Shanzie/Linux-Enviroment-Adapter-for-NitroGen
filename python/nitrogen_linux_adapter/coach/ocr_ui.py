from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

from PIL import Image, ImageOps


@dataclass(frozen=True)
class OcrSignals:
    pause: bool = False
    map: bool = False
    item: bool = False
    equip: bool = False
    yesno: bool = False
    game_over: bool = False


@dataclass(frozen=True)
class OcrResult:
    ok: bool
    text: str
    text_upper: str
    signals: OcrSignals
    meta: Dict[str, Any]


def _normalize_text(s: str) -> str:
    s = s or ""
    s = s.replace("\x0c", " ")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _signals_from_text(text_upper: str) -> Tuple[OcrSignals, Dict[str, Any]]:
    # High-signal UI words that often appear in RE-style menus/prompts.
    # We keep this intentionally tiny and conservative.
    hits: Dict[str, Any] = {}

    def has(w: str) -> bool:
        return w in text_upper

    pause = has("PAUSE") or has("PAUSED")
    map_ = has("MAP")
    item = has("ITEM") or has("INVENTORY")
    equip = has("EQUIP") or has("EQUIPMENT")

    # Yes/No prompts are common; treat as UI.
    yesno = (has("YES") and has("NO")) or has("YES/NO")

    # Common variants.
    game_over = has("GAME OVER") or has("YOU ARE DEAD") or has("YOU DIED")

    if pause:
        hits["pause"] = True
    if map_:
        hits["map"] = True
    if item:
        hits["item"] = True
    if equip:
        hits["equip"] = True
    if yesno:
        hits["yesno"] = True
    if game_over:
        hits["game_over"] = True

    return (
        OcrSignals(pause=pause, map=map_, item=item, equip=equip, yesno=yesno, game_over=game_over),
        hits,
    )


class OcrEngine:
    """Thin wrapper around pytesseract.

    This is optional: if pytesseract/tesseract isn't available, `read()` returns ok=False.
    """

    def __init__(self, *, lang: str = "eng", psm: int = 6):
        self.lang = str(lang)
        self.psm = int(psm)

        self._tesseract = None
        try:
            import pytesseract  # type: ignore

            self._tesseract = pytesseract
        except Exception:
            self._tesseract = None

        self._last_ts = 0.0
        self._last: Optional[OcrResult] = None

    def available(self) -> bool:
        return self._tesseract is not None

    def read(self, img: Image.Image, *, now_s: Optional[float] = None) -> OcrResult:
        now_s = float(time.time() if now_s is None else now_s)
        if self._tesseract is None:
            return OcrResult(
                ok=False,
                text="",
                text_upper="",
                signals=OcrSignals(),
                meta={"error": "pytesseract_not_installed"},
            )

        # Cheap preprocessing: grayscale + autocontrast.
        g = ImageOps.autocontrast(img.convert("L"))

        cfg = f"--psm {self.psm}"
        try:
            raw = self._tesseract.image_to_string(g, lang=self.lang, config=cfg)
            text = _normalize_text(raw)
            text_u = text.upper()
            signals, hits = _signals_from_text(text_u)
            out = OcrResult(
                ok=True,
                text=text,
                text_upper=text_u,
                signals=signals,
                meta={"lang": self.lang, "psm": self.psm, "hits": hits},
            )
            self._last_ts = now_s
            self._last = out
            return out
        except Exception as e:  # pragma: no cover
            return OcrResult(
                ok=False,
                text="",
                text_upper="",
                signals=OcrSignals(),
                meta={"error": f"ocr_failed: {type(e).__name__}: {e}"},
            )

    def cached(self) -> Optional[OcrResult]:
        return self._last
