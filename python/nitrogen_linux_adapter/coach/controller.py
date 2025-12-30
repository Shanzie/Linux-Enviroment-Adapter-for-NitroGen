from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional, Sequence, Set, Tuple

import numpy as np

from .ocr_ui import OcrResult
from .progress_engine import ProgressSummary
from .skills import ActionDict, SkillConfig, SkillInstance, apply_skill_tick, make_skill


def _parse_csv_set(s: str) -> Set[str]:
    parts = [p.strip() for p in (s or "").split(",")]
    return {p for p in parts if p}


def _i16_to_f(v: Any) -> float:
    if isinstance(v, np.ndarray):
        v = v.reshape(-1)[0]
    return float(int(v)) / 32767.0


def _f_to_i16(x: float) -> np.ndarray:
    x = float(max(-1.0, min(1.0, x)))
    return np.array([int(round(x * 32767.0))], dtype=np.int16)


@dataclass
class CoachControllerConfig:
    # Baseline behavior
    default_mode: str = "free"  # free|constrained

    # Constraints (constrained mode)
    max_right_x: float = 0.55
    max_right_y: float = 0.55
    right_scale: float = 0.65
    forward_bias: float = 0.10

    # Menu-ish buttons to suppress when not in UI
    suppress_menu_buttons_csv: str = "START,BACK"

    # Override tuning
    override_cooldown_s: float = 0.8
    bad_needed_ticks: int = 2

    # UI policy
    yesno_policy: str = "cancel"  # cancel|confirm
    game_over_policy: str = "confirm"  # confirm|cancel


@dataclass
class ControllerDecision:
    mode: str
    applied: bool
    reason: str
    details: Dict[str, Any]


class CoachController:
    """Three-mode controller (Free / Constrained / Override).

    - Free: mostly pass-through
    - Constrained: clamp/spin-reduction + mild forward bias
    - Override: execute a skill for a short burst

    This controller is game-agnostic.
    """

    def __init__(
        self,
        cfg: CoachControllerConfig,
        *,
        skill_cfg: SkillConfig,
    ):
        self.cfg = cfg
        self.skill_cfg = skill_cfg

        self.mode: str = str(cfg.default_mode)
        self._bad_ticks: int = 0
        self._override: Optional[SkillInstance] = None
        self._override_started_s: float = 0.0
        self._last_override_end_s: float = 0.0

        self._suppress_buttons = _parse_csv_set(cfg.suppress_menu_buttons_csv)

    def active_skill(self) -> Optional[str]:
        return None if self._override is None else str(self._override.name)

    def request_override(self, name: str, *, params: Optional[Dict[str, Any]] = None) -> None:
        if not name:
            return
        self._override = make_skill(self.skill_cfg, name, params=params)
        self._override_started_s = 0.0

    def maybe_interrupt_on_progress(self, summary: ProgressSummary) -> Optional[ControllerDecision]:
        if self._override is None:
            return None

        # We treat these as “progress events” worth interrupting.
        progressed = bool(
            summary.progress_ok
            or summary.hist_spike
            or (summary.new_scene_5s and summary.motion_ema >= 0.020)
            or (summary.ocr_changed and summary.ui_present)
        )
        if not progressed:
            return None

        name = str(self._override.name)
        self._override = None
        self._last_override_end_s = float(summary.now_s)
        # Fall back to constrained briefly after an override.
        self.mode = "constrained" if self.cfg.default_mode == "constrained" else "free"
        self._bad_ticks = 0
        return ControllerDecision(
            mode="override",
            applied=True,
            reason="override_interrupt_progress",
            details={"skill": name, "progress": True},
        )

    def _eligible_for_new_override(self, now_s: float) -> bool:
        return (now_s - float(self._last_override_end_s)) >= float(self.cfg.override_cooldown_s)

    def _choose_ui_skill(self, ocr: Optional[OcrResult], summary: ProgressSummary) -> Optional[Tuple[str, Dict[str, Any]]]:
        if not summary.ui_present:
            return None
        kind = summary.ui_kind or "ui"

        if kind == "game_over":
            if self.cfg.game_over_policy == "cancel":
                return "menu_cancel", {"ui": kind}
            return "menu_confirm", {"ui": kind}

        if kind == "yesno":
            if self.cfg.yesno_policy == "confirm":
                return "menu_confirm", {"ui": kind}
            return "menu_cancel", {"ui": kind}

        # Generic UI: try to back out.
        return "menu_back_spam", {"ui": kind}

    def _choose_stuck_skill(self, summary: ProgressSummary) -> Tuple[str, Dict[str, Any]]:
        # Generic safe default mapping.
        sm = summary.stuck_mode or "stuck"
        if sm == "stuck_spin":
            return "move_forward_then_turn", {"stuck_mode": sm}
        if sm == "stuck_loop":
            return "backtrack", {"stuck_mode": sm, "seconds": 0.8}
        if sm == "stuck_ui":
            return "menu_back_spam", {"stuck_mode": sm}
        return "unstuck", {"stuck_mode": sm}

    def _apply_constraints(self, action: ActionDict, *, ui_present: bool) -> Tuple[bool, Dict[str, Any]]:
        changed = False
        details: Dict[str, Any] = {}

        # Suppress menu buttons when not in UI.
        if not ui_present and self._suppress_buttons:
            suppressed = []
            for b in self._suppress_buttons:
                if b in action and int(action.get(b, 0) or 0) != 0:
                    action[b] = 0
                    suppressed.append(b)

            # Also suppress analog trigger fields if the digital token is listed.
            if "LEFT_TRIGGER" in self._suppress_buttons and "TRIGGER_LEFT" in action:
                if int(action.get("TRIGGER_LEFT", 0) or 0) != 0:
                    action["TRIGGER_LEFT"] = 0
                    suppressed.append("TRIGGER_LEFT")
            if "RIGHT_TRIGGER" in self._suppress_buttons and "TRIGGER_RIGHT" in action:
                if int(action.get("TRIGGER_RIGHT", 0) or 0) != 0:
                    action["TRIGGER_RIGHT"] = 0
                    suppressed.append("TRIGGER_RIGHT")

            if suppressed:
                changed = True
                details["suppressed"] = sorted(suppressed)

        # Clamp + scale right stick.
        rx = _i16_to_f(action.get("AXIS_RIGHTX", 0))
        ry = _i16_to_f(action.get("AXIS_RIGHTY", 0))

        rx2 = max(-float(self.cfg.max_right_x), min(float(self.cfg.max_right_x), rx)) * float(self.cfg.right_scale)
        ry2 = max(-float(self.cfg.max_right_y), min(float(self.cfg.max_right_y), ry)) * float(self.cfg.right_scale)

        if (rx2, ry2) != (rx, ry):
            action["AXIS_RIGHTX"] = _f_to_i16(rx2)
            action["AXIS_RIGHTY"] = _f_to_i16(ry2)
            changed = True
            details["right"] = {"rx": rx, "ry": ry, "rx2": rx2, "ry2": ry2}

        # Mild forward bias when not in UI and left stick is mostly neutral.
        if not ui_present:
            lx = _i16_to_f(action.get("AXIS_LEFTX", 0))
            ly = _i16_to_f(action.get("AXIS_LEFTY", 0))
            if abs(lx) < 0.2 and abs(ly) < 0.2 and float(self.cfg.forward_bias) > 0:
                ly2 = min(0.0, ly - float(self.cfg.forward_bias))
                action["AXIS_LEFTY"] = _f_to_i16(ly2)
                changed = True
                details["forward_bias"] = {"ly": ly, "ly2": ly2, "bias": float(self.cfg.forward_bias)}

        return changed, details

    def step(
        self,
        base_action: ActionDict,
        *,
        summary: ProgressSummary,
        ocr: Optional[OcrResult] = None,
        stuck_triggered: bool = False,
        external_suggested_skill: Optional[str] = None,
        external_skill_details: Optional[Dict[str, Any]] = None,
    ) -> Tuple[ActionDict, Sequence[ControllerDecision]]:
        decisions: list[ControllerDecision] = []

        # If we’re in an override, run it.
        if self._override is not None:
            if self._override_started_s <= 0:
                self._override_started_s = float(summary.now_s)
                decisions.append(
                    ControllerDecision(
                        mode="override",
                        applied=True,
                        reason="override_start",
                        details={"skill": str(self._override.name), "total_ticks": int(self._override.total_ticks)},
                    )
                )

            apply_skill_tick(self.skill_cfg, self._override, base_action)

            if self._override.done():
                name = str(self._override.name)
                self._override = None
                self._last_override_end_s = float(summary.now_s)
                decisions.append(
                    ControllerDecision(
                        mode="override",
                        applied=True,
                        reason="override_end",
                        details={"skill": name},
                    )
                )

            self.mode = "override"
            return base_action, decisions

        # Not currently overriding: consider UI-immediate overrides.
        ui_pick = self._choose_ui_skill(ocr, summary)
        if ui_pick is not None and self._eligible_for_new_override(float(summary.now_s)):
            name, meta = ui_pick
            self.request_override(name, params=meta)
            decisions.append(ControllerDecision(mode="override", applied=True, reason="override_request_ui", details={"skill": name, **meta}))
            return self.step(
                base_action,
                summary=summary,
                ocr=ocr,
                stuck_triggered=False,
                external_suggested_skill=None,
            )

        # Track progress_bad streak.
        if summary.progress_bad:
            self._bad_ticks += 1
        else:
            self._bad_ticks = 0

        # External stuck trigger from engine (edge-triggered).
        if stuck_triggered and self._eligible_for_new_override(float(summary.now_s)):
            if external_suggested_skill:
                self.request_override(external_suggested_skill, params=external_skill_details)
                decisions.append(
                    ControllerDecision(
                        mode="override",
                        applied=True,
                        reason="override_request_external",
                        details={"skill": external_suggested_skill, **(external_skill_details or {})},
                    )
                )
            else:
                name, meta = self._choose_stuck_skill(summary)
                self.request_override(name, params=meta)
                decisions.append(ControllerDecision(mode="override", applied=True, reason="override_request_stuck", details={"skill": name, **meta}))

            return self.step(
                base_action,
                summary=summary,
                ocr=ocr,
                stuck_triggered=False,
                external_suggested_skill=None,
            )

        # Enter constrained mode if progress is bad for a few ticks.
        if self.cfg.default_mode == "free":
            if self._bad_ticks >= int(self.cfg.bad_needed_ticks):
                if self.mode != "constrained":
                    self.mode = "constrained"
                    decisions.append(
                        ControllerDecision(
                            mode="constrained",
                            applied=True,
                            reason="enter_constrained",
                            details={"bad_ticks": int(self._bad_ticks), "score": int(summary.progress_score)},
                        )
                    )
            elif summary.progress_ok:
                if self.mode != "free":
                    self.mode = "free"
                    decisions.append(ControllerDecision(mode="free", applied=True, reason="exit_constrained", details={"score": int(summary.progress_score)}))

        # Apply constraints when in constrained.
        if self.mode == "constrained" or self.cfg.default_mode == "constrained":
            changed, details = self._apply_constraints(base_action, ui_present=bool(summary.ui_present))
            if changed:
                decisions.append(ControllerDecision(mode="constrained", applied=True, reason="constraints", details=details))

        # If default_mode is constrained, keep mode stable.
        if self.cfg.default_mode == "constrained" and self.mode != "constrained":
            self.mode = "constrained"

        return base_action, decisions
