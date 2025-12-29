from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Tuple


_STOP = {
    "THE",
    "AND",
    "YOU",
    "YOUR",
    "WITH",
    "THEN",
    "THIS",
    "THAT",
    "FROM",
    "HAVE",
    "HAS",
    "HAD",
    "ARE",
    "WAS",
    "WERE",
    "WILL",
    "JUST",
    "INTO",
    "ONTO",
    "OVER",
    "UNDER",
    "NEAR",
    "THERE",
    "HERE",
    "WHEN",
    "WHAT",
    "WHERE",
    "WHICH",
    "THEY",
    "THEM",
    "HIM",
    "HER",
    "SHE",
    "HE",
    "ITS",
    "IT",
    "AS",
    "AT",
    "TO",
    "OF",
    "ON",
    "IN",
    "A",
    "AN",
    "IS",
    "BE",
    "DO",
    "DONT",
    "DON'T",
}


def _tokens(s: str) -> List[str]:
    s = (s or "").upper()
    words = re.findall(r"[A-Z0-9]{2,}", s)
    out: List[str] = []
    for w in words:
        if len(w) < 3:
            continue
        if w in _STOP:
            continue
        out.append(w)
    return out


@dataclass(frozen=True)
class WalkChunk:
    title: str
    text: str


@dataclass(frozen=True)
class SearchHit:
    score: float
    title: str
    snippet: str
    chunk_index: int


def parse_walkthrough_chunks(md_text: str) -> List[WalkChunk]:
    """Parse the walkthrough markdown into chunks.

    We target the specific formatting used in your RE3 file:
    - The real walkthrough begins at the '7. Walkthrough' section.
    - Subsections often use:
        -------
        Uptown
        -------

    We chunk per subsection title.
    """

    lines = (md_text or "").splitlines()

    # Find "7. Walkthrough" start
    start = 0
    for i, line in enumerate(lines):
        if re.search(r"\b7\s*\.\s*walkthrough\b", line, flags=re.IGNORECASE):
            start = i
            break

    # Find dashed-title-dashed blocks
    titles: List[Tuple[int, str]] = []
    i = start
    while i + 2 < len(lines):
        a = lines[i].strip()
        b = lines[i + 1].strip()
        c = lines[i + 2].strip()
        if re.fullmatch(r"-{3,}", a) and b and re.fullmatch(r"-{3,}", c):
            titles.append((i + 1, b))
            i += 3
            continue
        i += 1

    if not titles:
        return []

    chunks: List[WalkChunk] = []
    for idx, (line_i, title) in enumerate(titles):
        start_i = line_i + 2
        end_i = titles[idx + 1][0] - 1 if idx + 1 < len(titles) else len(lines)
        text = "\n".join(lines[start_i:end_i]).strip()
        if not text:
            continue
        chunks.append(WalkChunk(title=title.strip(), text=text))

    return chunks


class WalkthroughIndex:
    """Tiny TF-IDF index over walkthrough chunks.

    No external deps; intended for fast local retrieval based on OCR text.
    """

    def __init__(self, chunks: Sequence[WalkChunk]):
        self.chunks = list(chunks)
        self._idf: Dict[str, float] = {}
        self._chunk_tf: List[Dict[str, int]] = []
        self._chunk_norm: List[float] = []

        self._build()

    @classmethod
    def from_file(cls, path: str) -> "WalkthroughIndex":
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            text = f.read()
        chunks = parse_walkthrough_chunks(text)
        return cls(chunks)

    def _build(self) -> None:
        dfs: Dict[str, int] = {}
        tfs: List[Dict[str, int]] = []

        for ch in self.chunks:
            tf: Dict[str, int] = {}
            for w in _tokens(ch.title + "\n" + ch.text):
                tf[w] = tf.get(w, 0) + 1
            tfs.append(tf)
            for w in tf.keys():
                dfs[w] = dfs.get(w, 0) + 1

        n = max(1, len(self.chunks))
        idf: Dict[str, float] = {}
        for w, df in dfs.items():
            # smooth idf
            idf[w] = math.log((n + 1.0) / (df + 1.0)) + 1.0

        norms: List[float] = []
        for tf in tfs:
            s = 0.0
            for w, c in tf.items():
                s += (c * idf.get(w, 0.0)) ** 2
            norms.append(math.sqrt(s) if s > 0 else 1.0)

        self._idf = idf
        self._chunk_tf = tfs
        self._chunk_norm = norms

    def search(self, query: str, *, top_k: int = 3) -> List[SearchHit]:
        q = _tokens(query)
        if not q or not self.chunks:
            return []

        # query vector
        qtf: Dict[str, int] = {}
        for w in q:
            qtf[w] = qtf.get(w, 0) + 1

        qnorm = 0.0
        for w, c in qtf.items():
            qnorm += (c * self._idf.get(w, 0.0)) ** 2
        qnorm = math.sqrt(qnorm) if qnorm > 0 else 1.0

        hits: List[SearchHit] = []
        for i, ch in enumerate(self.chunks):
            tf = self._chunk_tf[i]
            dot = 0.0
            for w, qc in qtf.items():
                if w not in tf:
                    continue
                dot += (qc * self._idf.get(w, 0.0)) * (tf[w] * self._idf.get(w, 0.0))
            score = dot / (qnorm * self._chunk_norm[i])
            if score <= 0:
                continue
            snippet = ch.text
            snippet = re.sub(r"\s+", " ", snippet).strip()
            if len(snippet) > 240:
                snippet = snippet[:240] + "…"
            hits.append(SearchHit(score=score, title=ch.title, snippet=snippet, chunk_index=i))

        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[: max(1, int(top_k))]


def choose_nudge_from_hits(hits: Sequence[SearchHit]) -> Tuple[Optional[str], Dict[str, str]]:
    """Map retrieved walkthrough text to a tiny nudge macro.

    This is intentionally conservative: nudges are small, not scripted routes.
    """

    if not hits:
        return None, {}

    text = " ".join([h.title + " " + h.snippet for h in hits]).upper()

    # Prefer interact when the walkthrough mentions doors/keys/pickups.
    if any(k in text for k in ["DOOR", "OPEN", "UNLOCK", "KEY", "PICK UP", "PICKUP", "EXAMINE", "USE THE"]):
        return "interact_sweep", {"why": "door_key_pickup"}
    if any(k in text for k in ["STAIR", "STAIRS", "HALL", "PASSAGE", "RUN", "FOLLOW"]):
        return "move_forward_then_turn", {"why": "navigation_words"}

    return "camera_sweep", {"why": "default"}
