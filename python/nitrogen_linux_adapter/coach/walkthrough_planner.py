from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple


@dataclass(frozen=True)
class Milestone:
    name: str
    confirm_patterns: List[str]
    nudges: List[str]


@dataclass
class PlannerState:
    milestone_idx: int = 0
    stuck_events_in_milestone: int = 0
    nudge_idx: int = 0
    last_advanced_s: float = 0.0


_DEFAULT_NUDGES: List[str] = [
    "interact_sweep",
    "camera_sweep",
    "move_forward_then_turn",
]


def _extract_walkthrough_section_titles(text: str) -> List[str]:
    lines = text.splitlines()

    # Find the "7. Walkthrough" marker (format varies; be permissive).
    start = 0
    for i, line in enumerate(lines):
        if re.search(r"\bwalkthrough\b", line, flags=re.IGNORECASE):
            # Prefer the exact section heading.
            if re.search(r"\b7\s*\.\s*walkthrough\b", line, flags=re.IGNORECASE):
                start = i
                break
            if start == 0:
                start = i

    titles: List[str] = []
    i = start
    while i + 2 < len(lines):
        a = lines[i].strip()
        b = lines[i + 1].strip()
        c = lines[i + 2].strip()

        # Common format in this file:
        # -------
        # Uptown
        # -------
        if re.fullmatch(r"-{3,}", a) and b and re.fullmatch(r"-{3,}", c):
            # Avoid "-------- Weapons" style (those are earlier sections too) by requiring we're after walkthrough.
            if i >= start:
                titles.append(b)
            i += 3
            continue
        i += 1

    # Deduplicate while preserving order.
    seen = set()
    out: List[str] = []
    for t in titles:
        if t in seen:
            continue
        seen.add(t)
        out.append(t)
    return out


def load_milestones_from_walkthrough(
    walkthrough_path: str,
    *,
    max_milestones: int = 30,
) -> List[Milestone]:
    with open(walkthrough_path, "r", encoding="utf-8", errors="ignore") as f:
        text = f.read()

    titles = _extract_walkthrough_section_titles(text)
    if not titles:
        return []

    milestones: List[Milestone] = []
    for t in titles[: max_milestones]:
        # Use the title as a weak confirmation signal; user can override with a JSON file.
        patterns = [re.escape(t.upper())]
        milestones.append(Milestone(name=t, confirm_patterns=patterns, nudges=list(_DEFAULT_NUDGES)))

    return milestones


def load_milestones_json(path: str) -> List[Milestone]:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)

    out: List[Milestone] = []
    for item in data:
        out.append(
            Milestone(
                name=str(item.get("name", "")),
                confirm_patterns=[str(x) for x in (item.get("confirm_patterns") or [])],
                nudges=[str(x) for x in (item.get("nudges") or [])] or list(_DEFAULT_NUDGES),
            )
        )
    return out


class WalkthroughPlanner:
    """Coarse milestone planner.

    - Model drives freely.
    - Planner advances milestones when OCR confirms (optional/weak by default).
    - Planner suggests tiny 'nudges' when we're stuck.

    This is intentionally conservative: it doesn't try to pathfind.
    """

    def __init__(self, milestones: Sequence[Milestone]):
        self.milestones = list(milestones)
        self.state = PlannerState(last_advanced_s=time.time())

    def active(self) -> bool:
        return bool(self.milestones)

    def current(self) -> Optional[Milestone]:
        if not self.milestones:
            return None
        i = max(0, min(len(self.milestones) - 1, int(self.state.milestone_idx)))
        return self.milestones[i]

    def maybe_advance_from_ocr(self, text_upper: str) -> Tuple[bool, Dict[str, Any]]:
        m = self.current()
        if m is None:
            return False, {}

        for pat in m.confirm_patterns:
            if not pat:
                continue
            try:
                if re.search(pat, text_upper):
                    old = self.state.milestone_idx
                    self.state.milestone_idx = min(len(self.milestones) - 1, self.state.milestone_idx + 1)
                    self.state.stuck_events_in_milestone = 0
                    self.state.nudge_idx = 0
                    self.state.last_advanced_s = time.time()
                    return True, {"from": old, "to": self.state.milestone_idx, "pattern": pat, "milestone": m.name}
            except re.error:
                continue

        return False, {}

    def on_stuck(self) -> Tuple[Optional[str], Dict[str, Any]]:
        m = self.current()
        if m is None:
            return None, {}

        self.state.stuck_events_in_milestone += 1

        # Suggest the next nudge in the list.
        nudge = None
        if m.nudges:
            nudge = m.nudges[min(len(m.nudges) - 1, int(self.state.nudge_idx))]
            self.state.nudge_idx += 1

        # If we keep getting stuck, advance milestone to change strategy.
        advanced = False
        if self.state.stuck_events_in_milestone >= 6 and self.state.milestone_idx + 1 < len(self.milestones):
            self.state.milestone_idx += 1
            self.state.stuck_events_in_milestone = 0
            self.state.nudge_idx = 0
            advanced = True

        return nudge, {
            "milestone": m.name,
            "milestone_idx": self.state.milestone_idx,
            "stuck_events_in_milestone": self.state.stuck_events_in_milestone,
            "nudge": nudge,
            "advanced": advanced,
        }

    def debug(self) -> Dict[str, Any]:
        return {
            "milestone_idx": self.state.milestone_idx,
            "milestone": (self.current().name if self.current() else None),
            "nudge_idx": self.state.nudge_idx,
            "stuck_events_in_milestone": self.state.stuck_events_in_milestone,
            "count": len(self.milestones),
        }


def dump_default_milestones(path: str, milestones: Sequence[Milestone]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump([asdict(m) for m in milestones], f, indent=2)
