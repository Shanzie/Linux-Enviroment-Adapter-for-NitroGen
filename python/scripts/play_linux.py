from __future__ import annotations

import argparse
import json
import os
import time
import sys
from typing import Any, Dict, Iterable, Optional, Set

import numpy as np
from PIL import Image

from nitrogen_linux_adapter.gamepad_env_linux import GamepadEnvLinux, GamepadEnvLinuxConfig
from nitrogen_linux_adapter.nitrogen_zmq import NitroGenZmqClient
from nitrogen_linux_adapter.coach.re3_coach import RE3Coach
from nitrogen_linux_adapter.coach.types import CoachConfig
from nitrogen_linux_adapter.coach.ocr_ui import OcrEngine, OcrResult
from nitrogen_linux_adapter.coach.progress_engine import ProgressEngine, ProgressEngineConfig, ProgressSummary
from nitrogen_linux_adapter.coach.controller import CoachController, CoachControllerConfig
from nitrogen_linux_adapter.coach.skills import SkillConfig
from nitrogen_linux_adapter.coach.walkthrough_planner import (
    WalkthroughPlanner,
    dump_default_milestones,
    load_milestones_from_walkthrough,
    load_milestones_json,
)
from nitrogen_linux_adapter.coach.walkthrough_rag import WalkthroughIndex, choose_nudge_from_hits
from nitrogen_linux_adapter.recording import RecordConfig, RunRecorder
from nitrogen_linux_adapter.progress_memory import ProgressMemory


def _to_i16(x: float) -> int:
    x = float(max(-1.0, min(1.0, x)))
    return int(round(x * 32767.0))


_BUTTON_TOKENS = [
    "BACK",
    "DPAD_DOWN",
    "DPAD_LEFT",
    "DPAD_RIGHT",
    "DPAD_UP",
    "EAST",
    "GUIDE",
    "LEFT_SHOULDER",
    "LEFT_THUMB",
    "LEFT_TRIGGER",
    "NORTH",
    "RIGHT_BOTTOM",
    "RIGHT_LEFT",
    "RIGHT_RIGHT",
    "RIGHT_SHOULDER",
    "RIGHT_THUMB",
    "RIGHT_TRIGGER",
    "RIGHT_UP",
    "SOUTH",
    "START",
    "WEST",
]


def _summarize_pred(pred: Dict[str, Any], threshold: float) -> Dict[str, Any]:
    j_left = np.asarray(pred.get("j_left"))
    j_right = np.asarray(pred.get("j_right"))
    buttons = np.asarray(pred.get("buttons"))

    n = int(j_left.shape[0]) if j_left.ndim >= 1 else 0

    # Stick magnitudes are useful to see if the model is just "spinning".
    jl_mag = None
    jr_mag = None
    if j_left.ndim == 2 and j_left.shape[1] == 2 and n > 0:
        jl_mag = np.sqrt(np.sum(np.square(j_left), axis=1))
    if j_right.ndim == 2 and j_right.shape[1] == 2 and n > 0:
        jr_mag = np.sqrt(np.sum(np.square(j_right), axis=1))

    pressed_rate: Dict[str, float] = {}
    mean_prob: Dict[str, float] = {}
    if buttons.ndim == 2 and n > 0:
        for bi, name in enumerate(_BUTTON_TOKENS):
            if bi >= buttons.shape[1]:
                break
            col = buttons[:, bi]
            mean_prob[name] = float(np.mean(col))
            pressed_rate[name] = float(np.mean(col > threshold))

    top_mean = sorted(mean_prob.items(), key=lambda kv: kv[1], reverse=True)[:8]
    top_pressed = sorted(pressed_rate.items(), key=lambda kv: kv[1], reverse=True)[:8]

    out: Dict[str, Any] = {
        "n": n,
        "buttons_top_mean": top_mean,
        "buttons_top_pressed_rate": top_pressed,
    }

    if jl_mag is not None:
        out["j_left_mag_mean"] = float(np.mean(jl_mag))
        out["j_left_mag_max"] = float(np.max(jl_mag))
    if jr_mag is not None:
        out["j_right_mag_mean"] = float(np.mean(jr_mag))
        out["j_right_mag_max"] = float(np.max(jr_mag))
    return out


def _ensure_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)


def _parse_csv_set(s: str) -> Set[str]:
    parts = [p.strip() for p in (s or "").split(",")]
    return {p for p in parts if p}


def pred_to_action_dict(
    pred: Dict[str, Any],
    i: int,
    *,
    buttons_threshold: float,
    ban_buttons: Set[str],
) -> Dict[str, Any]:
    j_left = np.asarray(pred.get("j_left"))
    j_right = np.asarray(pred.get("j_right"))
    buttons = np.asarray(pred.get("buttons"))

    # Basic bounds checks
    if j_left.ndim != 2 or j_left.shape[1] != 2:
        raise RuntimeError(f"bad j_left shape: {j_left.shape}")
    if j_right.ndim != 2 or j_right.shape[1] != 2:
        raise RuntimeError(f"bad j_right shape: {j_right.shape}")
    if buttons.ndim != 2:
        raise RuntimeError(f"bad buttons shape: {buttons.shape}")

    a: Dict[str, Any] = {}
    a["AXIS_LEFTX"] = np.array([_to_i16(j_left[i, 0])], dtype=np.int16)
    a["AXIS_LEFTY"] = np.array([_to_i16(j_left[i, 1])], dtype=np.int16)
    a["AXIS_RIGHTX"] = np.array([_to_i16(j_right[i, 0])], dtype=np.int16)
    a["AXIS_RIGHTY"] = np.array([_to_i16(j_right[i, 1])], dtype=np.int16)

    # NitroGen button ordering (BUTTON_ACTION_TOKENS).
    # Keep the full list (incl. RIGHT_* tokens) even if the env ignores some keys.
    thr = float(buttons_threshold)
    for bi, name in enumerate(_BUTTON_TOKENS):
        if bi < buttons.shape[1]:
            if name in ban_buttons:
                a[name] = 0
            else:
                a[name] = int(float(buttons[i, bi]) > thr)

    return a


def _apply_bans_inplace(action: Dict[str, Any], ban_buttons: Set[str]) -> Set[str]:
    """Force banned controls to zero.

    Returns the set of control names that were actually non-zero and got suppressed.
    """
    hits: Set[str] = set()
    if not ban_buttons:
        return hits

    for name in ban_buttons:
        if name in action and int(action.get(name, 0) or 0) != 0:
            hits.add(name)
        if name in action:
            action[name] = 0

    # Triggers can arrive via either the digital token or the TRIGGER_* analog key.
    if "LEFT_TRIGGER" in ban_buttons and "TRIGGER_LEFT" in action:
        if int(action.get("TRIGGER_LEFT", 0) or 0) != 0:
            hits.add("TRIGGER_LEFT")
        action["TRIGGER_LEFT"] = 0
    if "RIGHT_TRIGGER" in ban_buttons and "TRIGGER_RIGHT" in action:
        if int(action.get("TRIGGER_RIGHT", 0) or 0) != 0:
            hits.add("TRIGGER_RIGHT")
        action["TRIGGER_RIGHT"] = 0
    return hits


class _LineRunCompressor:
    """Compress identical consecutive log lines.

    If stdout is a TTY, updates the current line in-place (no extra log lines)
    using carriage returns. Otherwise, falls back to printing a summary line
    when the content changes.
    """

    def __init__(self, *, use_inplace: bool, update_every: int = 30) -> None:
        self._use_inplace = bool(use_inplace)
        self._update_every = int(update_every) if int(update_every) > 0 else 0
        self._line: Optional[str] = None
        self._count: int = 0
        self._render_len: int = 0

    def note(self, line: str) -> None:
        line = str(line)
        if self._line is None:
            self._line = line
            self._count = 1
            self._render(first=True)
            return

        if self._line != line:
            self.finish_line()
            self._line = line
            self._count = 1
            self._render(first=True)
            return

        # Same line as before.
        self._count += 1
        if self._use_inplace and self._update_every and (self._count % self._update_every == 0):
            self._render(first=False)

    def _render(self, *, first: bool) -> None:
        if self._line is None:
            return
        if self._count <= 1:
            text = self._line
        else:
            text = f"{self._line} x{self._count}"

        if not self._use_inplace:
            # Non-TTY: only print the first occurrence immediately.
            if first:
                print(text)
            return

        # TTY: overwrite the same line.
        pad = ""
        if self._render_len > len(text):
            pad = " " * (self._render_len - len(text))
        sys.stdout.write("\r" + text + pad)
        sys.stdout.flush()
        self._render_len = len(text)

    def finish_line(self) -> None:
        """Finalize the current line (ensures it ends with a newline)."""
        if self._line is None:
            return

        if self._use_inplace:
            # Ensure the final count is rendered before newline.
            self._render(first=False)
            sys.stdout.write("\n")
            sys.stdout.flush()
        else:
            # Non-TTY: if we printed only the first line, also print the final count.
            if self._count > 1:
                print(f"{self._line} x{self._count}")

        self._line = None
        self._count = 0
        self._render_len = 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="127.0.0.1:5555", help="NitroGen serve.py host:port")
    ap.add_argument("--envd", default="127.0.0.1:5556", help="nitrogen_envd host:port")
    ap.add_argument("--steps", type=int, default=1000)
    ap.add_argument("--sleep", type=float, default=0.0, help="optional delay between steps")
    ap.add_argument(
        "--buttons-threshold",
        type=float,
        default=0.5,
        help="Threshold for considering a predicted button as pressed.",
    )
    ap.add_argument(
        "--ban-buttons",
        type=str,
        default="",
        help="Comma-separated NitroGen button tokens to force OFF (e.g. 'START,BACK,NORTH').",
    )
    ap.add_argument(
        "--coach",
        type=str,
        default="off",
        choices=["off", "re3", "general"],
        help=(
            "Optional coach layer. 'general' enables the Phase-1 game-agnostic coach (progress engine + skills + 3-mode controller). "
            "'re3' enables legacy RE3 heuristics (can still use progress engine for stuck detection)."
        ),
    )
    ap.add_argument(
        "--coach-cancel",
        type=str,
        default="EAST",
        help="Coach cancel/back token for menu escape (often EAST/Circle).",
    )
    ap.add_argument(
        "--coach-confirm",
        type=str,
        default="SOUTH",
        help="Coach confirm/interact token (RE3 Cross is typically SOUTH).",
    )
    ap.add_argument(
        "--coach-menu-buttons",
        type=str,
        default="START,BACK,LEFT_TRIGGER",
        help="Comma-separated tokens that indicate menu thrash (RE3 often: START,BACK,LEFT_TRIGGER).",
    )
    ap.add_argument(
        "--coach-templates-dir",
        type=str,
        default="",
        help="Optional templates directory for screen detection (subfolders like inventory/, map/).",
    )
    ap.add_argument(
        "--coach-template-threshold",
        type=float,
        default=0.12,
        help="Template match threshold (lower is stricter).",
    )
    ap.add_argument(
        "--coach-warehouse-route",
        action="store_true",
        help="Enable a simple warehouse search macro (walk pattern + periodic interact).",
    )
    ap.add_argument(
        "--coach-verbose",
        action="store_true",
        help="Print coach decisions when applied.",
    )

    # General coach tuning (Phase 1)
    ap.add_argument(
        "--coach-default-mode",
        type=str,
        default="constrained",
        choices=["free", "constrained"],
        help="Default controller mode for --coach general.",
    )
    ap.add_argument(
        "--coach-forward-bias",
        type=float,
        default=0.10,
        help="Forward bias applied in constrained mode when mostly idle.",
    )
    ap.add_argument(
        "--coach-max-right",
        type=float,
        default=0.55,
        help="Clamp magnitude for right stick axes in constrained mode (normalized 0..1).",
    )
    ap.add_argument(
        "--coach-right-scale",
        type=float,
        default=0.65,
        help="Scale right stick in constrained mode (normalized multiplier).",
    )
    ap.add_argument(
        "--coach-override-cooldown",
        type=float,
        default=0.8,
        help="Minimum seconds between override bursts.",
    )
    ap.add_argument(
        "--ocr",
        action="store_true",
        help="Enable OCR-based UI detection (requires pytesseract + system tesseract).",
    )
    ap.add_argument("--ocr-lang", type=str, default="eng", help="Tesseract OCR language (default: eng)")
    ap.add_argument("--ocr-psm", type=int, default=6, help="Tesseract --psm mode (default: 6)")
    ap.add_argument(
        "--ocr-hz",
        type=float,
        default=1.5,
        help="Max OCR frequency in Hz (lower = faster runtime).",
    )
    ap.add_argument(
        "--ocr-yesno-policy",
        type=str,
        default="cancel",
        choices=["cancel", "confirm"],
        help="What to press on YES/NO prompts.",
    )
    ap.add_argument(
        "--ocr-game-over-policy",
        type=str,
        default="confirm",
        choices=["cancel", "confirm"],
        help="What to press on GAME OVER screens.",
    )
    ap.add_argument(
        "--stop-on-game-over",
        action="store_true",
        help="If OCR sees GAME OVER, dump a failure segment and stop.",
    )
    ap.add_argument(
        "--planner",
        type=str,
        default="off",
        choices=["off", "walkthrough"],
        help="Coarse milestone planner (walkthrough-driven); only nudges when stuck.",
    )
    ap.add_argument(
        "--walkthrough-path",
        type=str,
        default="docs/RE3-Text-Walkthrough.md",
        help="Walkthrough text file used to extract coarse section titles.",
    )
    ap.add_argument(
        "--walkthrough-rag",
        action="store_true",
        help="Enable lightweight walkthrough retrieval using OCR text (recommended with --ocr).",
    )
    ap.add_argument(
        "--walkthrough-topk",
        type=int,
        default=3,
        help="How many walkthrough chunks to retrieve per OCR update.",
    )
    ap.add_argument(
        "--milestones-json",
        type=str,
        default="",
        help="Optional milestones JSON to override extracted milestones.",
    )
    ap.add_argument(
        "--dump-milestones",
        type=str,
        default="",
        help="If set, writes the extracted default milestones JSON to this path and exits.",
    )
    ap.add_argument(
        "--stuck-seconds",
        type=float,
        default=10.0,
        help="If frames don't change for this long, trigger recovery (nudge/skill).",
    )
    ap.add_argument(
        "--stuck-threshold",
        type=float,
        default=0.010,
        help="Frame difference threshold (MAD on 64x64 grayscale) for 'movement'.",
    )
    ap.add_argument(
        "--progress-memory",
        action="store_true",
        help="Enable lightweight progress memory (state hash novelty + which nudge worked in this state).",
    )
    ap.add_argument(
        "--progress-memory-path",
        type=str,
        default="",
        help="Optional JSON path to persist progress-memory stats (defaults under --record-dir).",
    )
    ap.add_argument(
        "--progress-window-seconds",
        type=float,
        default=6.0,
        help="How quickly a state change after a nudge counts as 'success'.",
    )
    ap.add_argument(
        "--record-dir",
        type=str,
        default="",
        help="If set, always records frames+events here, and auto-dumps failure segments.",
    )
    ap.add_argument("--record-frame-hz", type=float, default=2.0, help="Recording frame rate (Hz).")
    ap.add_argument(
        "--record-ring-seconds",
        type=float,
        default=25.0,
        help="How many seconds to keep in-memory for failure segment dumps.",
    )
    ap.add_argument(
        "--record-ring-hz",
        type=float,
        default=0.0,
        help="Optional high-rate ring buffer for failure segments (Hz). 0 disables.",
    )
    ap.add_argument(
        "--record-ring-disk",
        action="store_true",
        help="If set, writes ring frames continuously to disk (JPEG). Default keeps ring frames in memory and only writes on failure.",
    )
    ap.add_argument(
        "--debug-every",
        type=int,
        default=50,
        help="Print a short summary every N planning iterations (0 disables).",
    )
    ap.add_argument(
        "--color",
        type=str,
        default="auto",
        choices=["auto", "on", "off"],
        help="Colorize some status lines (auto uses TTY detection).",
    )
    ap.add_argument(
        "--dump-dir",
        type=str,
        default="",
        help="If set, dumps observations + prediction summaries here (useful for offline inspection).",
    )
    ap.add_argument(
        "--dump-every",
        type=int,
        default=0,
        help="If --dump-dir is set, dump every N planning iterations (0 disables).",
    )
    ap.add_argument(
        "--action-hz",
        type=float,
        default=12.0,
        help="Pace injected actions to this rate. Set 0 to send as fast as possible.",
    )
    args = ap.parse_args()

    use_color = False
    if args.color == "on":
        use_color = True
    elif args.color == "off":
        use_color = False
    else:
        use_color = bool(getattr(sys.stdout, "isatty", lambda: False)())

    is_tty = bool(getattr(sys.stdout, "isatty", lambda: False)())

    def _c(text: str, code: str) -> str:
        if not use_color:
            return text
        return f"\033[{code}m{text}\033[0m"

    def _cyan(s: str) -> str:
        return _c(s, "36")

    def _yellow(s: str) -> str:
        return _c(s, "33")

    def _red(s: str) -> str:
        return _c(s, "31")

    def _green(s: str) -> str:
        return _c(s, "32")

    mhost, mport_s = args.model.split(":")
    ehost, eport_s = args.envd.split(":")

    model = NitroGenZmqClient(mhost, int(mport_s))
    env = GamepadEnvLinux(GamepadEnvLinuxConfig(envd_host=ehost, envd_port=int(eport_s)))

    model.reset()
    info = model.info()
    ratio = int(info.get("action_downsample_ratio", 1))
    if ratio <= 0:
        ratio = 1

    server_ctx = int(info.get("context_length", 1) or 1)
    # The public ng.pt checkpoint typically has tokenizer max_sequence_length=256 and
    # num_visual_tokens_per_frame=256; accumulating >1 frame can crash the server.
    # We keep the server alive by resetting its buffers once per planning iteration.
    reset_each_plan = server_ctx > 1
    if reset_each_plan:
        print(
            f"Warning: NitroGen server reports context_length={server_ctx}; "
            "this checkpoint commonly crashes when >1 frame is accumulated. "
            "Auto-resetting model buffers each iteration to keep pixel_values at length 1."
        )

    obs, _ = env.reset()
    assert isinstance(obs, Image.Image)

    if args.dump_dir:
        _ensure_dir(args.dump_dir)

    ban_buttons = _parse_csv_set(args.ban_buttons)

    # Optional OCR engine.
    ocr: Optional[OcrEngine] = None
    ocr_period_s = 0.0
    if args.ocr:
        ocr = OcrEngine(lang=str(args.ocr_lang), psm=int(args.ocr_psm))
        if not ocr.available():
            print("Warning: --ocr enabled but pytesseract is not available. Install pytesseract and tesseract-ocr.")
        if args.ocr_hz and float(args.ocr_hz) > 0:
            ocr_period_s = 1.0 / float(args.ocr_hz)

    # Optional walkthrough planner.
    planner: Optional[WalkthroughPlanner] = None
    wt_index: Optional[WalkthroughIndex] = None
    wt_hits = []
    if args.planner == "walkthrough":
        milestones = []
        if args.milestones_json:
            milestones = load_milestones_json(str(args.milestones_json))
        else:
            try:
                milestones = load_milestones_from_walkthrough(str(args.walkthrough_path))
            except FileNotFoundError:
                milestones = []
        if args.dump_milestones:
            dump_default_milestones(str(args.dump_milestones), milestones)
            print(f"Wrote milestones: {args.dump_milestones} (count={len(milestones)})")
            return 0
        planner = WalkthroughPlanner(milestones)
        print(f"Planner enabled: walkthrough milestones={len(milestones)}")

        if args.walkthrough_rag:
            try:
                wt_index = WalkthroughIndex.from_file(str(args.walkthrough_path))
                print(f"Walkthrough RAG enabled: chunks={len(wt_index.chunks)}")
            except FileNotFoundError:
                wt_index = None
                print(f"Warning: walkthrough file not found: {args.walkthrough_path}")

    # Optional recorder.
    recorder: Optional[RunRecorder] = None
    if args.record_dir:
        recorder = RunRecorder(
            RecordConfig(
                root_dir=str(args.record_dir),
                frame_hz=float(args.record_frame_hz),
                ring_seconds=float(args.record_ring_seconds),
                ring_hz=float(args.record_ring_hz),
                ring_in_memory=(not bool(args.record_ring_disk)),
            )
        )
        print(f"Recording enabled: dir={args.record_dir}")

    pmem: Optional[ProgressMemory] = None
    if args.progress_memory:
        pmem_path = str(args.progress_memory_path or "")
        if not pmem_path and args.record_dir:
            pmem_path = os.path.join(str(args.record_dir), "progress_memory.json")
        pmem = ProgressMemory(persist_path=pmem_path)
        print(f"Progress memory enabled: path={pmem_path or '(in-memory)'}")

    def _img_vec(img: Image.Image, size: int = 64) -> np.ndarray:
        g = img.convert("L").resize((size, size), Image.BILINEAR)
        return (np.asarray(g, dtype=np.float32).reshape(-1) / 255.0).astype(np.float32)

    def _mad(a: np.ndarray, b: np.ndarray) -> float:
        return float(np.mean(np.abs(a - b)))

    last_vec = _img_vec(obs)
    last_motion_s = time.time()
    last_ocr_s = 0.0
    last_ocr: Optional[OcrResult] = None
    last_ocr_query = ""
    stuck_events = 0

    # Phase-1 progress engine (used by --coach general, and optionally to drive stuck recovery).
    progress_engine: Optional[ProgressEngine] = None
    last_progress: Optional[ProgressSummary] = None

    last_state = None
    if pmem is not None:
        sig0 = pmem.observe(obs)
        last_state = sig0.state
        if recorder is not None:
            recorder.log_event({"type": "state", "t": 0, "state": last_state, "novel": bool(sig0.novel)})

    coach: Optional[RE3Coach] = None
    controller: Optional[CoachController] = None
    if args.coach == "re3":
        coach_cfg = CoachConfig(
            buttons_threshold=float(args.buttons_threshold),
            ban_buttons_csv=str(args.ban_buttons),
            cancel_button=str(args.coach_cancel),
            confirm_button=str(args.coach_confirm),
            menu_buttons_csv=str(args.coach_menu_buttons),
            templates_dir=str(args.coach_templates_dir),
            templates_match_threshold=float(args.coach_template_threshold),
            enable_warehouse_route=bool(args.coach_warehouse_route),
            verbose=bool(args.coach_verbose),
            enable_ocr_ui=bool(args.ocr),
            ocr_yesno_policy=str(args.ocr_yesno_policy),
            ocr_game_over_policy=str(args.ocr_game_over_policy),
        )
        coach = RE3Coach(coach_cfg)
        if args.coach_verbose:
            print(f"Coach enabled: re3 cfg={coach.debug_config()}")

    if args.coach in ("general", "re3"):
        progress_engine = ProgressEngine(
            ProgressEngineConfig(
                vec_size=64,
                stuck_seconds=float(args.stuck_seconds),
                stuck_threshold_mad=float(args.stuck_threshold),
            )
        )
        # Seed progress summary.
        last_progress = progress_engine.update(obs, ocr=last_ocr, right_mag=0.0)

    if args.coach == "general":
        # Controller tick rate should match how often we call env.apply_action().
        tick_hz = float(args.action_hz) if float(args.action_hz) > 0 else 12.0
        skill_cfg = SkillConfig(
            confirm_button=str(args.coach_confirm),
            cancel_button=str(args.coach_cancel),
            ticks_per_second=tick_hz,
        )
        controller_cfg = CoachControllerConfig(
            default_mode=str(args.coach_default_mode),
            max_right_x=float(args.coach_max_right),
            max_right_y=float(args.coach_max_right),
            right_scale=float(args.coach_right_scale),
            forward_bias=float(args.coach_forward_bias),
            suppress_menu_buttons_csv=str(args.coach_menu_buttons),
            override_cooldown_s=float(args.coach_override_cooldown),
            yesno_policy=str(args.ocr_yesno_policy),
            game_over_policy=str(args.ocr_game_over_policy),
        )
        controller = CoachController(controller_cfg, skill_cfg=skill_cfg)
        if args.coach_verbose:
            print(f"Coach enabled: general controller default_mode={controller_cfg.default_mode}")

    action_period_s = 0.0
    if args.action_hz and args.action_hz > 0:
        action_period_s = 1.0 / float(args.action_hz)

    coach_log = _LineRunCompressor(use_inplace=is_tty, update_every=30)

    # Human-readable status messages (rate-limited).
    last_human_s = 0.0
    last_progress_score: Optional[int] = None
    last_progress_scene: Optional[str] = None
    last_progress_ui: Optional[str] = None
    last_controller_mode: Optional[str] = None
    last_controller_skill: Optional[str] = None

    def _say(msg: str, *, color: str = "", reason_code: str = "") -> None:
        nonlocal last_human_s
        now = time.time()
        # Avoid flooding: allow bursts only every ~0.7s.
        if (now - last_human_s) < 0.7:
            return
        last_human_s = now
        coach_log.finish_line()

        prefix = ""
        if reason_code:
            prefix = f"[{reason_code}] "
        msg = prefix + str(msg)

        if color == "green":
            print(_green(msg))
        elif color == "yellow":
            print(_yellow(msg))
        elif color == "red":
            print(_red(msg))
        elif color == "cyan":
            print(_cyan(msg))
        else:
            print(msg)

    def _reason_text_for_ui(ui_kind: str) -> str:
        ui_kind = (ui_kind or "").strip().lower()
        if ui_kind == "yesno":
            return "I see a YES/NO prompt. I'll choose the safe option."
        if ui_kind == "game_over":
            return "Looks like a GAME OVER screen. I'll try to continue/reset."
        if ui_kind == "pause":
            return "It looks paused. I'll try to unpause."
        if ui_kind == "map":
            return "Looks like a map screen. I'll back out."
        if ui_kind == "inventory":
            return "Looks like inventory. I'll back out."
        return "UI seems active. I'll try to back out."

    def _reason_text_for_stuck(stuck_mode: str) -> str:
        sm = (stuck_mode or "").strip().lower()
        if sm == "stuck_ui":
            return "I'm stuck in UI. I'll try to back out."
        if sm == "stuck_spin":
            return "I'm turning in place. I'll push forward and reorient."
        if sm == "stuck_loop":
            return "I keep seeing the same scene. I'll backtrack and try a new route."
        if sm == "stuck_geometry":
            return "I'm not moving. I'll wiggle free and try again."
        return "I'm stuck. I'll try a recovery move."

    for t in range(args.steps):
        if reset_each_plan:
            model.reset()

        # OCR at a low rate (cheap UI detection).
        if ocr is not None and ocr_period_s > 0:
            now = time.time()
            if (now - last_ocr_s) >= ocr_period_s:
                last_ocr = ocr.read(obs, now_s=now)
                last_ocr_s = now

                # Retrieval: use OCR text to retrieve relevant walkthrough chunk(s).
                if wt_index is not None and last_ocr.ok and last_ocr.text_upper:
                    # Include current milestone title to stabilize retrieval.
                    cur = planner.current().name if planner is not None and planner.current() is not None else ""
                    last_ocr_query = (cur + " " + last_ocr.text_upper).strip()
                    wt_hits = wt_index.search(last_ocr_query, top_k=int(args.walkthrough_topk))
                    if recorder is not None and wt_hits:
                        recorder.log_event(
                            {
                                "type": "walkthrough_hits",
                                "t": t,
                                "query": last_ocr_query[:200],
                                "hits": [
                                    {"score": h.score, "title": h.title, "snippet": h.snippet, "idx": h.chunk_index}
                                    for h in wt_hits
                                ],
                            }
                        )
                if planner is not None and last_ocr.ok and last_ocr.text_upper:
                    advanced, details = planner.maybe_advance_from_ocr(last_ocr.text_upper)
                    if advanced and recorder is not None:
                        recorder.log_event({"type": "milestone_advance", "t": t, **details})

                if recorder is not None:
                    recorder.log_event(
                        {
                            "type": "ocr",
                            "t": t,
                            "ok": bool(last_ocr.ok),
                            "signals": last_ocr.signals.__dict__,
                            "text": (last_ocr.text[:200] if last_ocr.text else ""),
                            "meta": last_ocr.meta,
                        }
                    )

                if (
                    args.stop_on_game_over
                    and last_ocr.ok
                    and last_ocr.signals.game_over
                    and recorder is not None
                ):
                    seg = recorder.dump_failure_segment(
                        "game_over",
                        extra={
                            "t": t,
                            "planner": (planner.debug() if planner is not None else None),
                            "ocr": {"text": last_ocr.text[:200], "meta": last_ocr.meta},
                        },
                    )
                    print(_red(f"GAME OVER detected by OCR. Failure segment saved: {seg}"))
                    break
        pred = model.predict(obs)

        # Optional introspection
        if args.debug_every and (t % int(args.debug_every) == 0):
            coach_log.finish_line()
            summary = _summarize_pred(pred, float(args.buttons_threshold))
            print(f"[plan {t}] n={summary.get('n')} ratio={ratio} action_hz={args.action_hz}")
            if "j_left_mag_mean" in summary:
                print(
                    f"  sticks: jl_mag_mean={summary.get('j_left_mag_mean'):.3f} jl_max={summary.get('j_left_mag_max'):.3f} "
                    f"jr_mag_mean={summary.get('j_right_mag_mean', 0.0):.3f} jr_max={summary.get('j_right_mag_max', 0.0):.3f}"
                )
            print(f"  top mean button probs: {summary.get('buttons_top_mean')}")
            print(f"  top pressed-rate(@thr): {summary.get('buttons_top_pressed_rate')}")

            if last_ocr is not None and last_ocr.ok:
                sig = last_ocr.signals.__dict__
                hits = (last_ocr.meta.get("hits", {}) if isinstance(last_ocr.meta, dict) else {})
                print(f"  ocr: signals={sig} hits={hits}")
            if planner is not None:
                print(f"  planner: {planner.debug()}")
            if wt_hits:
                titles = [h.title for h in wt_hits]
                print(f"  walkthrough_hits: {titles}")
            if coach is not None:
                st = coach.state
                print(
                    "  coach_state: "
                    + f"ui_close_remaining={getattr(st, 'ui_close_remaining', 0)} "
                    + f"menu_escape_remaining={st.menu_escape_remaining} "
                    + f"macro={st.macro_name}({st.macro_remaining}) "
                    + f"inv_cd={getattr(st, 'inventory_cooldown_remaining', 0)}"
                )

        if args.dump_dir and args.dump_every and (t % int(args.dump_every) == 0):
            summary = _summarize_pred(pred, float(args.buttons_threshold))
            obs_path = os.path.join(args.dump_dir, f"obs_{t:06d}.png")
            meta_path = os.path.join(args.dump_dir, f"pred_{t:06d}.json")
            obs.save(obs_path)
            with open(meta_path, "w", encoding="utf-8") as f:
                json.dump(summary, f, indent=2)

        # pred contains chunked actions; execute them sequentially.
        n = int(np.asarray(pred.get("j_left")).shape[0])
        for i in range(n):
            act = pred_to_action_dict(
                pred,
                i,
                buttons_threshold=float(args.buttons_threshold),
                ban_buttons=ban_buttons,
            )

            # Extra safety: enforce bans even if later code modifies the action.
            ban_hits = _apply_bans_inplace(act, ban_buttons)
            if ban_hits and args.coach_verbose:
                coach_log.note(f"  [ban] suppressed={sorted(ban_hits)}")

            out = None
            if coach is not None:
                # Legacy RE3 shaper layer.
                out = coach.transform(act, obs=obs, ocr=last_ocr)
                act = out.action

                # Coach may have modified the action; re-apply bans as a final guard.
                ban_hits2 = _apply_bans_inplace(act, ban_buttons)
                if ban_hits2 and args.coach_verbose:
                    coach_log.note(f"  [ban] suppressed={sorted(ban_hits2)}")

                if args.coach_verbose and out.decisions:
                    reasons = [d.reason for d in out.decisions if d.applied]
                    if reasons:
                        line = f"  [coach] mode={out.mode} decisions={reasons}"
                        coach_log.note(line)

            # General controller (Phase 1): progress-aware constraints + skills.
            controller_decisions = None
            if controller is not None and progress_engine is not None:
                # Right-stick magnitude for spin signature.
                rx = float(np.asarray(act.get("AXIS_RIGHTX", 0)).reshape(-1)[0]) / 32767.0
                ry = float(np.asarray(act.get("AXIS_RIGHTY", 0)).reshape(-1)[0]) / 32767.0
                right_mag = float(np.sqrt(rx * rx + ry * ry))

                # Update progress using the latest observation we have.
                last_progress = progress_engine.update(obs, ocr=last_ocr, right_mag=right_mag)

                # Human-readable progress status (only on meaningful changes).
                if last_progress is not None:
                    score = int(last_progress.progress_score)
                    scene = str(last_progress.scene_hash)
                    ui = str(last_progress.ui_kind) if last_progress.ui_present else ""
                    if last_progress_score is None:
                        last_progress_score = score
                        last_progress_scene = scene
                        last_progress_ui = ui
                    else:
                        progressed_any = bool(last_progress.new_scene_5s or last_progress.hist_spike or last_progress.ocr_changed)
                        became_ok = (score >= 1) and (int(last_progress_score) < 1)
                        ui_changed = (ui != (last_progress_ui or ""))
                        scene_changed = (scene != (last_progress_scene or ""))
                        if progressed_any or became_ok:
                            reasons = []
                            strong_reasons = []
                            if last_progress.hist_spike:
                                reasons.append("transition")
                                strong_reasons.append("transition")
                            if last_progress.new_scene_5s:
                                reasons.append("new scene")
                                # Only treat a new-scene hash as strong if motion is also non-trivial.
                                if float(last_progress.motion_ema) >= 0.020:
                                    strong_reasons.append("new scene")
                            if last_progress.ocr_changed:
                                reasons.append("text changed")
                                if last_progress.ui_present:
                                    strong_reasons.append("ui text")

                            extra = f" ({', '.join(reasons)})" if reasons else ""

                            if score >= 1 or bool(last_progress.progress_ok) or strong_reasons:
                                _say(
                                    f"Nice — that moved us forward{extra}. score={score} ui={ui or 'none'}",
                                    color="green",
                                    reason_code="progress",
                                )
                            else:
                                # We saw *some* signal change, but it didn't look like real progress.
                                _say(
                                    f"I saw some signal flicker{extra}, but it doesn't look like real progress. score={score} ui={ui or 'none'}",
                                    color="cyan",
                                    reason_code="progress_uncertain",
                                )
                        elif ui_changed and ui:
                            _say(
                                _reason_text_for_ui(ui) + f" ui={ui}",
                                color="yellow",
                                reason_code=f"ui:{ui}",
                            )
                        elif scene_changed and score >= 1:
                            _say(f"Scene changed. score={score}", color="green", reason_code="scene_change")

                        last_progress_score = score
                        last_progress_scene = scene
                        last_progress_ui = ui

                # If we are currently overriding, allow early interruption on progress events.
                intr = controller.maybe_interrupt_on_progress(last_progress)
                if intr is not None and args.coach_verbose:
                    _say(
                        f"I can stop overriding now — progress happened. skill={intr.details.get('skill')}",
                        color="cyan",
                        reason_code="override_interrupt_progress",
                    )

                # If progress engine says we're stuck, optionally prefer external hints.
                ext_skill = None
                ext_details: Dict[str, Any] = {}
                if bool(last_progress.stuck_triggered):
                    # Prefer progress-memory hint for this state.
                    if pmem is not None and last_state is not None:
                        choice = pmem.choose_nudge(last_state)
                        if choice is not None:
                            ext_skill, meta = choice
                            ext_details.update({"pmem": {"state": last_state, "pick": ext_skill, **meta}})
                    # Prefer retrieval-driven hints if enabled.
                    if wt_index is not None and wt_hits:
                        ext_skill, why = choose_nudge_from_hits(wt_hits)
                        ext_details.update({"rag": {"nudge": ext_skill, **why}})
                    elif planner is not None:
                        ext_skill, pd = planner.on_stuck()
                        ext_details.update({"planner": pd})

                act, controller_decisions = controller.step(
                    act,
                    summary=last_progress,
                    ocr=last_ocr,
                    stuck_triggered=bool(last_progress.stuck_triggered),
                    external_suggested_skill=ext_skill,
                    external_skill_details=(ext_details if ext_details else None),
                )

                # Story-like narration for *why* we changed behavior (based on controller decisions).
                if controller_decisions:
                    for d in controller_decisions:
                        if not getattr(d, "applied", False):
                            continue
                        r = str(getattr(d, "reason", ""))
                        det = getattr(d, "details", {}) or {}
                        if r == "override_request_ui":
                            ui_kind = str(det.get("ui") or last_progress.ui_kind or "ui")
                            skill = str(det.get("skill") or controller.active_skill() or "")
                            _say(
                                _reason_text_for_ui(ui_kind) + f" Next: {skill or 'resolve UI'}.",
                                color="yellow",
                                reason_code=f"override_ui:{ui_kind}",
                            )
                            break
                        if r in ("override_request_stuck", "override_request_external"):
                            sm = str(last_progress.stuck_mode or "stuck")
                            skill = str(det.get("skill") or controller.active_skill() or "")
                            _say(
                                _reason_text_for_stuck(sm) + f" Next: {skill or 'recovery'}.",
                                color="red",
                                reason_code=f"override_stuck:{sm}",
                            )
                            break

                # Human-readable controller status.
                cm = str(controller.mode)
                cs = str(controller.active_skill() or "")
                if (cm != (last_controller_mode or "")):
                    if cm == "override":
                        _say(
                            f"I'm taking over for a moment. skill={cs or 'unknown'}",
                            color="yellow",
                            reason_code="mode:override",
                        )
                    elif cm == "constrained":
                        _say(
                            "I'll guide NitroGen a bit (anti-spin + forward bias).",
                            color="cyan",
                            reason_code="mode:constrained",
                        )
                    elif cm == "free":
                        _say("Letting NitroGen drive freely.", color="cyan", reason_code="mode:free")
                    last_controller_mode = cm

                if cs and cs != (last_controller_skill or "") and cm == "override":
                    _say(f"Doing: {cs}", color="yellow", reason_code="skill")
                    last_controller_skill = cs

                # If we requested an override due to stuck and we have progress memory enabled, start tracking.
                if bool(last_progress.stuck_triggered) and pmem is not None and last_state is not None:
                    # Best-effort: store whatever skill the controller is now running.
                    sk = controller.active_skill()
                    if sk:
                        pmem.note_nudge_started(last_state, sk)

                if last_progress is not None and bool(last_progress.stuck_triggered):
                    # High-salience stuck message.
                    skill = controller.active_skill() if controller is not None else None
                    sm = str(last_progress.stuck_mode or "stuck")
                    _say(
                        _reason_text_for_stuck(sm)
                        + f" stuck_mode={sm} score={int(last_progress.progress_score)} trying={skill or 'recovery'}",
                        color="red",
                        reason_code=f"stuck:{sm}",
                    )

            if recorder is not None:
                recorder.log_event(
                    {
                        "type": "action",
                        "t": t,
                        "i": i,
                        "ratio": ratio,
                        "action": {k: (int(v.reshape(-1)[0]) if isinstance(v, np.ndarray) else int(v)) for k, v in act.items() if not k.startswith("AXIS_")},
                        "axes": {
                            "AXIS_LEFTX": int(np.asarray(act.get("AXIS_LEFTX", 0)).reshape(-1)[0]),
                            "AXIS_LEFTY": int(np.asarray(act.get("AXIS_LEFTY", 0)).reshape(-1)[0]),
                            "AXIS_RIGHTX": int(np.asarray(act.get("AXIS_RIGHTX", 0)).reshape(-1)[0]),
                            "AXIS_RIGHTY": int(np.asarray(act.get("AXIS_RIGHTY", 0)).reshape(-1)[0]),
                        },
                        "planner": (planner.debug() if planner is not None else None),
                        "ocr_signals": (last_ocr.signals.__dict__ if last_ocr is not None and last_ocr.ok else None),
                        "coach": (
                            {
                                "mode": (out.mode if coach is not None and out is not None else None),
                                "decisions": (
                                    [
                                        {"reason": d.reason, "details": d.details}
                                        for d in (out.decisions if coach is not None and out is not None else [])
                                        if d.applied
                                    ]
                                ),
                            }
                            if coach is not None
                            else None
                        ),
                        "controller": (
                            {
                                "mode": controller.mode,
                                "skill": controller.active_skill(),
                                "decisions": [
                                    {"reason": d.reason, "details": d.details}
                                    for d in (controller_decisions or [])
                                    if d.applied
                                ],
                            }
                            if controller is not None
                            else None
                        ),
                        "progress": (
                            {
                                "score": (int(last_progress.progress_score) if last_progress is not None else None),
                                "stuck_mode": (last_progress.stuck_mode if last_progress is not None else None),
                                "ui": (last_progress.ui_kind if last_progress is not None and last_progress.ui_present else None),
                            }
                            if last_progress is not None
                            else None
                        ),
                    }
                )
            for _ in range(ratio):
                env.apply_action(act)

                # If coaching is enabled, refresh obs opportunistically (non-blocking)
                # so override/constraints can react quickly.
                if (coach is not None) or (controller is not None):
                    obs = env.observe(wait_new=False)

                    # Update progress during action execution so we can interrupt overrides early.
                    if progress_engine is not None:
                        # Derive right stick magnitude from the action we are sending.
                        rx = float(np.asarray(act.get("AXIS_RIGHTX", 0)).reshape(-1)[0]) / 32767.0
                        ry = float(np.asarray(act.get("AXIS_RIGHTY", 0)).reshape(-1)[0]) / 32767.0
                        right_mag = float(np.sqrt(rx * rx + ry * ry))
                        last_progress = progress_engine.update(obs, ocr=last_ocr, right_mag=right_mag)
                        if controller is not None:
                            controller.maybe_interrupt_on_progress(last_progress)

                # Prefer real pacing in Hz; keep --sleep as an extra delay knob.
                if action_period_s > 0:
                    time.sleep(action_period_s)
                if args.sleep > 0:
                    time.sleep(args.sleep)

        # Wait for at least one new frame before replanning.
        obs = env.observe(wait_new=True, timeout_s=10.0)

        # Progress engine update (end-of-iteration).
        if progress_engine is not None:
            last_progress = progress_engine.update(obs, ocr=last_ocr, right_mag=0.0)
            if recorder is not None:
                recorder.log_event(
                    {
                        "type": "progress",
                        "t": t,
                        "score": int(last_progress.progress_score),
                        "stuck_mode": last_progress.stuck_mode,
                        "stuck": bool(last_progress.stuck_triggered),
                        "scene": last_progress.scene_hash,
                        "motion_ema": float(last_progress.motion_ema),
                        "revisit_60s": int(last_progress.scene_revisit_60s),
                        "ui": (last_progress.ui_kind if last_progress.ui_present else None),
                    }
                )

        # Recording: low-rate frames + ring buffer for failure dumps.
        if recorder is not None:
            recorder.maybe_record_frame(
                obs,
                meta={
                    "t": t,
                    "planner": (planner.debug() if planner is not None else None),
                    "ocr": (last_ocr.meta if last_ocr is not None else None),
                },
            )
            # Optional dense ring capture for failure segments / future retraining.
            recorder.maybe_record_ring_frame(
                obs,
                meta={
                    "t": t,
                    "planner": (planner.debug() if planner is not None else None),
                    "ocr": (last_ocr.meta if last_ocr is not None else None),
                },
            )

        # Progress memory: compute current state hash and log novelty/changes.
        if pmem is not None:
            sig = pmem.observe(obs)
            if last_state is None:
                last_state = sig.state

            # A state hash change is treated as a cheap "progress" proxy.
            if sig.changed:
                # Score any pending nudge.
                outcome = pmem.note_progress(sig.state, window_s=float(args.progress_window_seconds))
                if outcome and recorder is not None:
                    recorder.log_event({"type": "pmem_nudge_outcome", "t": t, **outcome})
                if outcome and args.coach_verbose:
                    print(_cyan(f"[pmem] nudge_outcome: {outcome}"))

                if args.coach_verbose:
                    print(_cyan(f"[pmem] state_change: {last_state} -> {sig.state} novel={sig.novel}"))
                if recorder is not None:
                    recorder.log_event(
                        {"type": "state", "t": t, "state": sig.state, "novel": bool(sig.novel), "prev": last_state}
                    )
                last_state = sig.state

                # reset stuck timer on perceived progress
                last_motion_s = time.time()
                stuck_events = 0

                # persist occasionally
                try:
                    pmem.save()
                except Exception:
                    pass

        # Stuck detection + failure dumping.
        if progress_engine is None:
            # Legacy stuck detection (simple visual similarity over time).
            now = time.time()
            v = _img_vec(obs)
            d = _mad(v, last_vec)
            last_vec = v
            if d > float(args.stuck_threshold):
                last_motion_s = now
            else:
                if (now - last_motion_s) >= float(args.stuck_seconds):
                    stuck_events += 1
                    last_motion_s = now  # avoid retriggering every frame
                    if recorder is not None:
                        recorder.log_event({"type": "stuck", "t": t, "mad": d, "count": stuck_events})
        else:
            # Progress-engine-driven stuck
            if last_progress is not None and bool(last_progress.stuck_triggered):
                stuck_events += 1
                if recorder is not None:
                    recorder.log_event(
                        {
                            "type": "stuck",
                            "t": t,
                            "count": stuck_events,
                            "score": int(last_progress.progress_score),
                            "stuck_mode": last_progress.stuck_mode,
                            "motion_ema": float(last_progress.motion_ema),
                            "scene": last_progress.scene_hash,
                        }
                    )

                if recorder is not None and stuck_events in (3, 6, 10):
                    # Auto-label hint (best-effort, scalable)
                    auto_label = "stuck"
                    if last_ocr is not None and last_ocr.ok:
                        s = last_ocr.signals
                        if s.game_over:
                            auto_label = "game_over"
                        elif s.yesno:
                            auto_label = "stuck_yesno"
                        elif s.pause or s.map or s.item or s.equip:
                            auto_label = "stuck_in_menu"
                    seg = recorder.dump_failure_segment(
                        "stuck",
                        extra={
                            "t": t,
                            "auto_label": auto_label,
                            "ocr_signals": (last_ocr.signals.__dict__ if last_ocr is not None and last_ocr.ok else None),
                            "ocr_text": (last_ocr.text[:200] if last_ocr is not None and last_ocr.ok and last_ocr.text else ""),
                            "state": last_state,
                            "progress_score": int(last_progress.progress_score),
                            "stuck_mode": last_progress.stuck_mode,
                            "scene": last_progress.scene_hash,
                        },
                    )
                    coach_log.finish_line()
                    print(_cyan(f"Stuck segment saved: {seg}"))

    env.close()
    model.close()
    coach_log.finish_line()
    if pmem is not None:
        try:
            pmem.save()
        except Exception:
            pass
    if recorder is not None:
        recorder.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
