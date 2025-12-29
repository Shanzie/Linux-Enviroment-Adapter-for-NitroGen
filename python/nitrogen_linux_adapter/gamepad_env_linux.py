from __future__ import annotations

import dataclasses
from typing import Any, Dict, Optional, Tuple

import numpy as np
from PIL import Image

from .envd_client import EnvDClient


# Mapping onto this repo's 16-button bitmask.
# We accept both our internal names and NitroGen's BUTTON_ACTION_TOKENS names.
_BUTTON_BITS = {
    # D-pad
    "DPAD_UP": 0,
    "DPAD_DOWN": 1,
    "DPAD_LEFT": 2,
    "DPAD_RIGHT": 3,

    # Face
    "SOUTH": 4,
    "EAST": 5,
    "WEST": 6,
    "NORTH": 7,

    # Shoulders
    "LB": 8,
    "LEFT_SHOULDER": 8,
    "RB": 9,
    "RIGHT_SHOULDER": 9,

    # Triggers (this repo currently treats triggers as digital buttons)
    "LT": 10,
    "LEFT_TRIGGER": 10,
    "RT": 11,
    "RIGHT_TRIGGER": 11,

    # Thumb buttons
    "L3": 12,
    "LEFT_THUMB": 12,
    "R3": 13,
    "RIGHT_THUMB": 13,

    # Menu
    "START": 14,
    "BACK": 15,
    "SELECT": 15,  # alias
}


def _clamp_i16(x: int) -> int:
    return int(max(-32767, min(32767, int(x))))


def _axis_from_action(action: Dict[str, Any], key: str) -> int:
    v = action.get(key, 0)
    if isinstance(v, np.ndarray):
        v = int(v.reshape(-1)[0])
    return _clamp_i16(v)


def _btn_from_action(action: Dict[str, Any], key: str) -> bool:
    v = action.get(key, 0)
    if isinstance(v, np.ndarray):
        v = int(v.reshape(-1)[0])
    return bool(v)


@dataclasses.dataclass
class GamepadEnvLinuxConfig:
    envd_host: str = "127.0.0.1"
    envd_port: int = 5555


class GamepadEnvLinux:
    """
    Linux replacement for NitroGen's Windows-only GamepadEnv.

    - observation: PIL.Image (RGB) resized by envd
    - reward/terminated/truncated: open-loop (0.0/False/False)
    - action: dict with keys similar to GamepadEnv (buttons + AXIS_* keys)

    This is designed to be used by a play loop that talks to NitroGen's ZMQ model server.
    """

    def __init__(self, cfg: GamepadEnvLinuxConfig):
        self.cfg = cfg
        self._c = EnvDClient(cfg.envd_host, cfg.envd_port)

    @property
    def image_width(self) -> int:
        return self._c.hello.obs_w

    @property
    def image_height(self) -> int:
        return self._c.hello.obs_h

    def close(self) -> None:
        self._c.close()

    def reset(self, *args: Any, **kwargs: Any) -> Tuple[Image.Image, Dict[str, Any]]:
        # Capture a first frame so reset() is Gym-friendly.
        obs = self._c.recv_frame_pil()
        return obs, {}

    def step(self, action: Dict[str, Any]):
        buttons = 0
        for name, bit in _BUTTON_BITS.items():
            if name in action and _btn_from_action(action, name):
                buttons |= 1 << bit

        # Sticks (int16-ish)
        lx = _axis_from_action(action, "AXIS_LEFTX")
        ly = _axis_from_action(action, "AXIS_LEFTY")
        rx = _axis_from_action(action, "AXIS_RIGHTX")
        ry = _axis_from_action(action, "AXIS_RIGHTY")

        # Optional analog triggers from other codepaths: if provided as 0..255 arrays, treat >0 as pressed.
        # (NitroGen BUTTON_ACTION_TOKENS uses LEFT_TRIGGER/RIGHT_TRIGGER as digital probabilities.)
        lt = action.get("TRIGGER_LEFT", None)
        rt = action.get("TRIGGER_RIGHT", None)
        if lt is not None:
            if isinstance(lt, np.ndarray):
                lt = int(lt.reshape(-1)[0])
            if int(lt) > 0:
                buttons |= 1 << _BUTTON_BITS["LEFT_TRIGGER"]
        if rt is not None:
            if isinstance(rt, np.ndarray):
                rt = int(rt.reshape(-1)[0])
            if int(rt) > 0:
                buttons |= 1 << _BUTTON_BITS["RIGHT_TRIGGER"]

        self._c.send_action_raw(buttons, lx, ly, rx, ry)
        obs = self._c.recv_frame_pil()
        return obs, 0.0, False, False, {}
