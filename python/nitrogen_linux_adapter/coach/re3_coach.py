from __future__ import annotations

from dataclasses import asdict
from typing import Any, Dict, Optional, Set, Tuple

import numpy as np
from PIL import Image

from .types import ActionDict, CoachConfig, CoachDecision, CoachOutput, CoachState
from .template_match import classify_by_templates, load_templates
from .ocr_ui import OcrResult


def _parse_csv_set(s: str) -> Set[str]:
    parts = [p.strip() for p in (s or "").split(",")]
    return {p for p in parts if p}


def _i16_to_f(x: Any) -> float:
    # action dict stores np.int16 arrays of shape (1,)
    if isinstance(x, np.ndarray):
        x = x.reshape(-1)[0]
    return float(int(x)) / 32767.0


def _f_to_i16(x: float) -> np.ndarray:
    x = float(max(-1.0, min(1.0, x)))
    return np.array([int(round(x * 32767.0))], dtype=np.int16)


def _apply_deadzone(x: float, dz: float) -> float:
    if abs(x) < dz:
        return 0.0
    # rescale remaining range to keep continuity
    s = 1.0 if x >= 0 else -1.0
    return s * (abs(x) - dz) / (1.0 - dz)


class RE3Coach:
    """A pragmatic coach layer for Resident Evil 3 on PS1.

    This does NOT add true game understanding.
    It focuses on two failure modes:
    - UI thrash (opening map/inventory/options repeatedly)
    - excessive right-stick turning leading to "spinning"

    It can be extended later with OCR/template detectors.
    """

    def __init__(self, cfg: CoachConfig):
        self.cfg = cfg
        self.state = CoachState()

        self.ban_buttons = _parse_csv_set(cfg.ban_buttons_csv)
        self.menu_buttons = _parse_csv_set(cfg.menu_buttons_csv)

        self._templates = load_templates(cfg.templates_dir, size=cfg.templates_size) if cfg.templates_dir else []

        self._warehouse_tick = 0

    def _menu_thrash_detected(self, action: ActionDict) -> Tuple[bool, Dict[str, Any]]:
        # We only get thresholded actions here, so we treat any press of menu_buttons as a signal.
        pressed = sorted([b for b in self.menu_buttons if int(action.get(b, 0) or 0) != 0])
        return (len(pressed) > 0), {"pressed": pressed}

    def _classify_screen(self, obs: Optional[Image.Image]) -> Tuple[Optional[str], Dict[str, Any]]:
        if obs is None or not self._templates:
            return None, {}
        label, dist, path = classify_by_templates(obs, self._templates, size=self.cfg.templates_size)
        if label is None or dist is None:
            return None, {}
        ok = dist <= float(self.cfg.templates_match_threshold)
        return (label if ok else None), {"label": label, "dist": dist, "path": path, "ok": ok}

    def _close_ui(self, action: ActionDict, why: str, details: Dict[str, Any]) -> CoachOutput:
        # Cancel spam with no movement.
        for b in list(action.keys()):
            if b in ("AXIS_LEFTX", "AXIS_LEFTY", "AXIS_RIGHTX", "AXIS_RIGHTY"):
                continue
            action[b] = 0
        action[self.cfg.cancel_button] = 1
        action["AXIS_LEFTX"] = _f_to_i16(0.0)
        action["AXIS_LEFTY"] = _f_to_i16(0.0)
        action["AXIS_RIGHTX"] = _f_to_i16(0.0)
        action["AXIS_RIGHTY"] = _f_to_i16(0.0)

        return CoachOutput(
            action=action,
            decisions=[CoachDecision(True, why, details | {"cancel_button": self.cfg.cancel_button})],
            mode="ui_close",
        )

    def _enter_ui_close(self, why: str, details: Dict[str, Any]) -> Dict[str, Any]:
        self.state.ui_close_remaining = max(self.state.ui_close_remaining, int(self.cfg.ui_close_ticks))
        self.state.ui_close_reason = why
        return details | {"ticks": int(self.cfg.ui_close_ticks)}

    def _press_button_only(self, action: ActionDict, *, button: str, why: str, details: Dict[str, Any]) -> CoachOutput:
        for b in list(action.keys()):
            if b in ("AXIS_LEFTX", "AXIS_LEFTY", "AXIS_RIGHTX", "AXIS_RIGHTY"):
                continue
            action[b] = 0
        action[button] = 1
        action["AXIS_LEFTX"] = _f_to_i16(0.0)
        action["AXIS_LEFTY"] = _f_to_i16(0.0)
        action["AXIS_RIGHTX"] = _f_to_i16(0.0)
        action["AXIS_RIGHTY"] = _f_to_i16(0.0)
        return CoachOutput(
            action=action,
            decisions=[CoachDecision(True, why, details | {"button": button})],
            mode=why,
        )

    def _ui_from_ocr(self, ocr: Optional[OcrResult]) -> Tuple[Optional[str], Dict[str, Any]]:
        if not self.cfg.enable_ocr_ui or ocr is None or not ocr.ok:
            return None, {}
        s = ocr.signals
        if s.game_over:
            return "game_over", {"hits": ocr.meta.get("hits", {}), "policy": self.cfg.ocr_game_over_policy}
        if s.yesno:
            return "yesno", {"hits": ocr.meta.get("hits", {}), "policy": self.cfg.ocr_yesno_policy}
        if s.pause:
            return "pause", {"hits": ocr.meta.get("hits", {})}
        if s.map:
            return "map", {"hits": ocr.meta.get("hits", {})}
        if s.item or s.equip:
            return "inventory", {"hits": ocr.meta.get("hits", {})}
        return None, {}

    def trigger_nudge(self, name: str, *, ticks: Optional[int] = None) -> None:
        """Request a short macro override (used when the agent is stuck).

        Nudges are intentionally tiny and reversible.
        """
        if not name:
            return
        self.state.macro_name = str(name)
        self.state.macro_remaining = int(self.cfg.nudge_ticks if ticks is None else ticks)
        self.state.macro_tick = 0

    def _apply_nudge_macro(self, action: ActionDict) -> Tuple[bool, Dict[str, Any]]:
        if self.state.macro_remaining <= 0 or not self.state.macro_name:
            return False, {}

        name = self.state.macro_name
        t = self.state.macro_tick
        self.state.macro_tick += 1
        self.state.macro_remaining -= 1
        if self.state.macro_remaining <= 0:
            self.state.macro_name = ""

        # Start from a neutral action (no menus), then apply a tiny exploration nudge.
        for b in list(action.keys()):
            if b in ("AXIS_LEFTX", "AXIS_LEFTY", "AXIS_RIGHTX", "AXIS_RIGHTY"):
                continue
            action[b] = 0
        for b in self.menu_buttons:
            action[b] = 0

        if name == "camera_sweep":
            # rotate camera slowly to find doors/items
            action["AXIS_LEFTX"] = _f_to_i16(0.0)
            action["AXIS_LEFTY"] = _f_to_i16(0.0)
            action["AXIS_RIGHTX"] = _f_to_i16(0.35 if (t // 10) % 2 == 0 else -0.25)
            action["AXIS_RIGHTY"] = _f_to_i16(0.0)
            return True, {"macro": name, "tick": t}

        if name == "move_forward_then_turn":
            # short forward push, then slight turn
            if t < 10:
                action["AXIS_LEFTX"] = _f_to_i16(0.0)
                action["AXIS_LEFTY"] = _f_to_i16(-0.70)
                action["AXIS_RIGHTX"] = _f_to_i16(0.0)
            else:
                action["AXIS_LEFTX"] = _f_to_i16(0.15)
                action["AXIS_LEFTY"] = _f_to_i16(-0.60)
                action["AXIS_RIGHTX"] = _f_to_i16(0.20)
            action["AXIS_RIGHTY"] = _f_to_i16(0.0)
            # tap interact occasionally
            if (t % 6) == 0:
                action[self.cfg.confirm_button] = 1
            return True, {"macro": name, "tick": t}

        # default: interact sweep
        action["AXIS_LEFTX"] = _f_to_i16(0.0)
        action["AXIS_LEFTY"] = _f_to_i16(-0.55)
        action["AXIS_RIGHTX"] = _f_to_i16(0.20 if (t // 8) % 2 == 0 else -0.15)
        action["AXIS_RIGHTY"] = _f_to_i16(0.0)
        if (t % 5) == 0:
            action[self.cfg.confirm_button] = 1
        return True, {"macro": "interact_sweep", "tick": t}

    def _warehouse_route_action(self, action: ActionDict) -> Tuple[bool, Dict[str, Any]]:
        """Very simple scripted motion + interact taps.

        This is not guaranteed; it just tries to walk around and press interact
        often enough to pick up items / open doors in RE3.
        """
        if not self.cfg.enable_warehouse_route:
            return False, {}
        if self._warehouse_tick >= int(self.cfg.warehouse_route_ticks):
            return False, {"done": True}

        t = self._warehouse_tick
        self._warehouse_tick += 1

        # Phases roughly: forward, sweep right, forward, sweep left, forward.
        # Values are normalized floats.
        if t < 180:
            lx, ly, rx = 0.0, -0.75, 0.0
        elif t < 360:
            lx, ly, rx = 0.25, -0.70, 0.25
        elif t < 540:
            lx, ly, rx = -0.20, -0.70, -0.20
        elif t < 720:
            lx, ly, rx = 0.0, -0.80, 0.15
        else:
            lx, ly, rx = 0.0, -0.60, -0.10

        action["AXIS_LEFTX"] = _f_to_i16(lx)
        action["AXIS_LEFTY"] = _f_to_i16(ly)
        action["AXIS_RIGHTX"] = _f_to_i16(rx)
        action["AXIS_RIGHTY"] = _f_to_i16(0.0)

        # Tap interact/confirm every N ticks.
        every = max(1, int(self.cfg.warehouse_interact_every))
        if (t % every) == 0:
            action[self.cfg.confirm_button] = 1
        else:
            # don't force it off if model/other logic already set it
            action.setdefault(self.cfg.confirm_button, 0)

        # Ensure we don't accidentally hit menu buttons while scripted.
        for b in self.menu_buttons:
            if b in action:
                action[b] = 0

        return True, {"tick": t, "confirm_button": self.cfg.confirm_button}

    def _shape_sticks(self, action: ActionDict) -> Tuple[bool, Dict[str, Any]]:
        changed = False
        details: Dict[str, Any] = {}

        lx = _i16_to_f(action.get("AXIS_LEFTX", 0))
        ly = _i16_to_f(action.get("AXIS_LEFTY", 0))
        rx = _i16_to_f(action.get("AXIS_RIGHTX", 0))
        ry = _i16_to_f(action.get("AXIS_RIGHTY", 0))

        lx2 = _apply_deadzone(lx, self.cfg.left_deadzone)
        ly2 = _apply_deadzone(ly, self.cfg.left_deadzone)
        rx2 = _apply_deadzone(rx, self.cfg.right_deadzone) * float(self.cfg.right_scale)
        ry2 = _apply_deadzone(ry, self.cfg.right_deadzone) * float(self.cfg.right_scale)

        if (lx2, ly2, rx2, ry2) != (lx, ly, rx, ry):
            changed = True
            details = {
                "lx": lx,
                "ly": ly,
                "rx": rx,
                "ry": ry,
                "lx2": lx2,
                "ly2": ly2,
                "rx2": rx2,
                "ry2": ry2,
            }
            action["AXIS_LEFTX"] = _f_to_i16(lx2)
            action["AXIS_LEFTY"] = _f_to_i16(ly2)
            action["AXIS_RIGHTX"] = _f_to_i16(rx2)
            action["AXIS_RIGHTY"] = _f_to_i16(ry2)

        return changed, details

    def transform(self, action: ActionDict, obs: Optional[Image.Image] = None, *, ocr: Optional[OcrResult] = None) -> CoachOutput:
        decisions = []

        # Hard bans first.
        if self.ban_buttons:
            banned_hit = []
            for b in self.ban_buttons:
                if b in action and int(action.get(b, 0) or 0) != 0:
                    action[b] = 0
                    banned_hit.append(b)
            if banned_hit:
                decisions.append(CoachDecision(True, "ban_buttons", {"banned": sorted(banned_hit)}))

        # Inventory cooldown: if we recently closed UI, suppress the inventory-open button.
        if self.state.inventory_cooldown_remaining > 0:
            self.state.inventory_cooldown_remaining -= 1
            invb = self.cfg.inventory_button
            if invb and int(action.get(invb, 0) or 0) != 0:
                action[invb] = 0
                decisions.append(
                    CoachDecision(
                        True,
                        "suppress_inventory_cooldown",
                        {"inventory_button": invb, "remaining": self.state.inventory_cooldown_remaining},
                    )
                )

        # If we're currently in ui-close hold, override aggressively.
        if self.state.ui_close_remaining > 0:
            self.state.ui_close_remaining -= 1
            return self._close_ui(
                action,
                "ui_close_hold",
                {"remaining": self.state.ui_close_remaining, "reason": self.state.ui_close_reason},
            )

        # OCR-based UI detection (preferred when available).
        ui, ui_details = self._ui_from_ocr(ocr)
        if ui == "game_over":
            btn = self.cfg.confirm_button if self.cfg.ocr_game_over_policy == "confirm" else self.cfg.cancel_button
            return self._press_button_only(action, button=btn, why="ocr_game_over", details=ui_details)
        if ui == "yesno":
            btn = self.cfg.cancel_button if self.cfg.ocr_yesno_policy == "cancel" else self.cfg.confirm_button
            return self._press_button_only(action, button=btn, why="ocr_yesno", details=ui_details)
        if ui in ("pause", "map", "inventory"):
            extra = self._enter_ui_close(f"ocr_{ui}", {"ui": ui, **ui_details})
            # Treat inventory/map as a reason to suppress inventory-open spam briefly.
            if ui in ("inventory", "map"):
                self.state.inventory_cooldown_remaining = max(
                    self.state.inventory_cooldown_remaining,
                    int(self.cfg.inventory_cooldown_ticks),
                )
            return self._close_ui(action, "ocr_ui_close", extra)

        # Template UI detection (fallback).
        screen, screen_details = self._classify_screen(obs)
        if screen in ("inventory", "map"):
            extra = self._enter_ui_close(f"template_{screen}", {"screen": screen, **screen_details})
            self.state.inventory_cooldown_remaining = max(
                self.state.inventory_cooldown_remaining,
                int(self.cfg.inventory_cooldown_ticks),
            )
            return self._close_ui(action, "close_screen", extra)

        # If we're currently in menu-escape mode, override to a simple cancel spam.
        if self.cfg.enable_menu_escape and self.state.menu_escape_remaining > 0:
            self.state.menu_escape_remaining -= 1

            return self._close_ui(
                action,
                "menu_escape",
                {"remaining": self.state.menu_escape_remaining},
            )

        # Detect menu thrash and enter menu-escape.
        if self.cfg.enable_menu_escape:
            thrash, details = self._menu_thrash_detected(action)
            if thrash:
                self.state.menu_escape_remaining = int(self.cfg.menu_escape_ticks)
                decisions.append(CoachDecision(True, "enter_menu_escape", details | {"ticks": self.cfg.menu_escape_ticks}))

        # Discourage inventory opening while in gameplay (helps when model keeps tapping inventory).
        if self.cfg.suppress_inventory_when_not_ui:
            invb = self.cfg.inventory_button
            if invb and int(action.get(invb, 0) or 0) != 0:
                # Note: This is only safe if inventory_button is NOT the same as cancel.
                # If you set cancel_button==inventory_button, prefer disabling this.
                if invb != self.cfg.cancel_button:
                    action[invb] = 0
                    decisions.append(CoachDecision(True, "suppress_inventory_not_ui", {"inventory_button": invb}))

        # Optional warehouse macro (only when not in UI).
        wh_ok, wh_details = self._warehouse_route_action(action)
        if wh_ok:
            decisions.append(CoachDecision(True, "warehouse_route", wh_details))

        # Stick shaping to reduce spinning.
        changed, details = self._shape_sticks(action)
        if changed:
            decisions.append(CoachDecision(True, "stick_shaping", details))

        # Apply a short nudge macro last (it is only used when external logic says we're stuck).
        nudged, nd = self._apply_nudge_macro(action)
        if nudged:
            decisions.append(CoachDecision(True, "nudge", nd))
            return CoachOutput(action=action, decisions=decisions, mode="nudge")

        self.state.last_mode = "pass"
        return CoachOutput(action=action, decisions=decisions, mode="pass")

    def debug_config(self) -> Dict[str, Any]:
        return asdict(self.cfg)
