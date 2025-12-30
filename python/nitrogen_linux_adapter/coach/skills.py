from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional

import numpy as np


ActionDict = Dict[str, Any]


def _i16(x: float) -> np.ndarray:
    x = float(max(-1.0, min(1.0, x)))
    return np.array([int(round(x * 32767.0))], dtype=np.int16)


def _neutralize(action: ActionDict) -> None:
    # Preserve key set (so downstream logging doesn’t break), but zero everything.
    for k in list(action.keys()):
        if k.startswith("AXIS_"):
            continue
        action[k] = 0
    action["AXIS_LEFTX"] = _i16(0.0)
    action["AXIS_LEFTY"] = _i16(0.0)
    action["AXIS_RIGHTX"] = _i16(0.0)
    action["AXIS_RIGHTY"] = _i16(0.0)


@dataclass
class SkillConfig:
    confirm_button: str = "SOUTH"
    cancel_button: str = "EAST"
    ticks_per_second: float = 12.0


@dataclass
class SkillInstance:
    name: str
    total_ticks: int
    tick: int = 0
    params: Optional[Dict[str, Any]] = None

    def done(self) -> bool:
        return self.tick >= int(self.total_ticks)


def _ticks(cfg: SkillConfig, seconds: float) -> int:
    return max(1, int(round(float(seconds) * float(cfg.ticks_per_second))))


def make_skill(cfg: SkillConfig, name: str, *, params: Optional[Dict[str, Any]] = None) -> SkillInstance:
    params = dict(params or {})

    if name == "menu_back_spam":
        ticks = int(params.get("ticks", _ticks(cfg, 0.8)))
        return SkillInstance(name=name, total_ticks=max(1, ticks), params=params)

    if name == "menu_confirm":
        return SkillInstance(name=name, total_ticks=_ticks(cfg, 0.2), params=params)

    if name == "menu_cancel":
        return SkillInstance(name=name, total_ticks=_ticks(cfg, 0.2), params=params)

    if name == "interact_tap":
        repeat = int(params.get("repeat", 1))
        # 6 ticks per tap gives a tiny debounce gap.
        return SkillInstance(name=name, total_ticks=max(1, repeat * 6), params={"repeat": repeat})

    if name == "move_forward":
        seconds = float(params.get("seconds", 1.0))
        return SkillInstance(name=name, total_ticks=_ticks(cfg, seconds), params={"seconds": seconds})

    if name == "turn_scan":
        seconds = float(params.get("seconds", 1.0))
        direction = str(params.get("direction", "right"))
        speed = float(params.get("speed", 0.35))
        return SkillInstance(name=name, total_ticks=_ticks(cfg, seconds), params={"seconds": seconds, "direction": direction, "speed": speed})

    if name == "backtrack":
        seconds = float(params.get("seconds", 0.8))
        return SkillInstance(name=name, total_ticks=_ticks(cfg, seconds), params={"seconds": seconds})

    if name == "unstuck":
        # Default: back 0.4s, turn 0.5s, forward 1.0s
        return SkillInstance(name=name, total_ticks=_ticks(cfg, 1.9), params=params)

    if name == "noop":
        seconds = float(params.get("seconds", 0.6))
        return SkillInstance(name=name, total_ticks=_ticks(cfg, seconds), params={"seconds": seconds})

    # Backward-compatible aliases (existing nudges)
    if name in ("camera_sweep",):
        return make_skill(cfg, "turn_scan", params={"seconds": 1.2, "direction": "right", "speed": 0.35})
    if name in ("move_forward_then_turn",):
        return SkillInstance(name=name, total_ticks=_ticks(cfg, 1.5), params=params)
    if name in ("interact_sweep",):
        return SkillInstance(name=name, total_ticks=_ticks(cfg, 1.5), params=params)

    # Fallback
    return make_skill(cfg, "noop", params={"seconds": 0.6})


def apply_skill_tick(cfg: SkillConfig, inst: SkillInstance, action: ActionDict) -> ActionDict:
    """Mutate and return action for this skill tick."""

    _neutralize(action)

    t = int(inst.tick)
    name = str(inst.name)

    if name == "menu_back_spam":
        action[cfg.cancel_button] = 1

    elif name == "menu_confirm":
        action[cfg.confirm_button] = 1

    elif name == "menu_cancel":
        action[cfg.cancel_button] = 1

    elif name == "interact_tap":
        repeat = int((inst.params or {}).get("repeat", 1))
        # Press at ticks 0,6,12,... until repeat count.
        if (t % 6) == 0 and (t // 6) < repeat:
            action[cfg.confirm_button] = 1

    elif name == "move_forward":
        action["AXIS_LEFTY"] = _i16(-0.75)

    elif name == "turn_scan":
        p = inst.params or {}
        direction = str(p.get("direction", "right"))
        speed = float(p.get("speed", 0.35))
        sx = abs(speed) * (1.0 if direction.lower().startswith("r") else -1.0)
        action["AXIS_RIGHTX"] = _i16(sx)

    elif name == "backtrack":
        action["AXIS_LEFTY"] = _i16(+0.70)

    elif name == "unstuck":
        # back 0.4s, turn 0.5s, forward 1.0s
        back_ticks = _ticks(cfg, 0.4)
        turn_ticks = _ticks(cfg, 0.5)
        if t < back_ticks:
            action["AXIS_LEFTY"] = _i16(+0.70)
        elif t < back_ticks + turn_ticks:
            action["AXIS_RIGHTX"] = _i16(+0.40)
        else:
            action["AXIS_LEFTY"] = _i16(-0.75)
            # tap interact occasionally
            if (t % 8) == 0:
                action[cfg.confirm_button] = 1

    elif name == "move_forward_then_turn":
        # Backward-compatible: short forward push, then slight turn, occasional interact
        if t < _ticks(cfg, 0.6):
            action["AXIS_LEFTY"] = _i16(-0.70)
        else:
            action["AXIS_LEFTX"] = _i16(+0.15)
            action["AXIS_LEFTY"] = _i16(-0.60)
            action["AXIS_RIGHTX"] = _i16(+0.25)
        if (t % 6) == 0:
            action[cfg.confirm_button] = 1

    elif name == "interact_sweep":
        action["AXIS_LEFTY"] = _i16(-0.55)
        action["AXIS_RIGHTX"] = _i16(+0.20 if (t // 8) % 2 == 0 else -0.15)
        if (t % 5) == 0:
            action[cfg.confirm_button] = 1

    # noop: already neutral

    inst.tick += 1
    return action
