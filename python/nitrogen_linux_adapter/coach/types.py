from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional


ActionDict = Dict[str, Any]


@dataclass
class CoachDecision:
    applied: bool
    reason: str
    details: Dict[str, Any]


@dataclass
class CoachOutput:
    action: ActionDict
    decisions: List[CoachDecision]
    mode: str = "pass"  # e.g. pass/menu_escape


@dataclass
class CoachConfig:
    # Conservative defaults to reduce UI thrash.
    buttons_threshold: float = 0.5
    ban_buttons_csv: str = ""

    # Input shaping
    left_deadzone: float = 0.10
    right_deadzone: float = 0.15
    right_scale: float = 0.55

    # Simple menu escape macro
    enable_menu_escape: bool = True
    # If the model keeps pressing menu-ish buttons, we run this macro for N ticks.
    menu_escape_ticks: int = 10
    # What button token to press to "back/cancel" in menus.
    cancel_button: str = "EAST"  # commonly Circle/B

    # Inventory / UI behavior tuning
    # Button that *opens* inventory (often EAST/Circle for PS1 RE3).
    inventory_button: str = "EAST"
    # When UI is detected, hold cancel for N ticks to exit faster.
    ui_close_ticks: int = 12
    # After closing inventory/map, suppress inventory_button for a short time to avoid re-opening loops.
    inventory_cooldown_ticks: int = 48  # ~4s at 12Hz
    # If true, suppress inventory_button presses while not in UI (discourages inventory spam).
    suppress_inventory_when_not_ui: bool = True

    # Heuristic: if any of these buttons are predicted pressed too often, treat as "menu thrash"
    menu_buttons_csv: str = "START,BACK,NORTH"

    # Screen detection via templates
    templates_dir: str = ""
    templates_size: int = 64
    # If best-match distance <= this threshold, treat as detected.
    templates_match_threshold: float = 0.12

    # OCR-based UI detection (optional)
    enable_ocr_ui: bool = False
    # Policy for YES/NO prompts: 'cancel' (safer) or 'confirm'
    ocr_yesno_policy: str = "cancel"
    # Policy for GAME OVER screens: 'confirm' to continue, or 'cancel'
    ocr_game_over_policy: str = "confirm"

    # Small nudge macros (triggered externally when stuck)
    nudge_ticks: int = 18  # ~1.5s at 12Hz

    # Resident Evil 3 specific
    confirm_button: str = "SOUTH"  # Cross (interact/confirm)

    # Simple scripted macro to search/interact in the starting warehouse
    enable_warehouse_route: bool = False
    warehouse_route_ticks: int = 900  # ~75s at 12Hz
    warehouse_interact_every: int = 10  # press confirm every N ticks

    # Logging
    verbose: bool = False


@dataclass
class CoachState:
    menu_escape_remaining: int = 0
    last_mode: str = "pass"
    last_summary: Optional[Dict[str, Any]] = None

    ui_close_remaining: int = 0
    ui_close_reason: str = ""
    inventory_cooldown_remaining: int = 0

    # Temporary macro overrides (e.g. small 'nudges' when stuck)
    macro_name: str = ""
    macro_remaining: int = 0
    macro_tick: int = 0
