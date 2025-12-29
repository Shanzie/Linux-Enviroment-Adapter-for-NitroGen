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
        self._last_obs_frame_id = self._c.latest_frame_id()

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
        obs, fid = self._c.wait_for_new_frame_pil(self._last_obs_frame_id, timeout_s=10.0)
        self._last_obs_frame_id = fid
        return obs, {}

    def observe(self, wait_new: bool = True, timeout_s: float = 5.0) -> Image.Image:
        if wait_new:
            obs, fid = self._c.wait_for_new_frame_pil(self._last_obs_frame_id, timeout_s=timeout_s)
            self._last_obs_frame_id = fid
            return obs
        obs = self._c.get_latest_frame_pil()
        if obs is None:
            obs, fid = self._c.wait_for_new_frame_pil(self._last_obs_frame_id, timeout_s=timeout_s)
            self._last_obs_frame_id = fid
            return obs
        return obs

    def apply_action(self, action: Dict[str, Any]) -> None:
        """Send an action without blocking for a new observation."""
        buttons = 0
        for name, bit in _BUTTON_BITS.items():
            if name in action and _btn_from_action(action, name):
                buttons |= 1 << bit

        lx = _axis_from_action(action, "AXIS_LEFTX")
        ly = _axis_from_action(action, "AXIS_LEFTY")
        rx = _axis_from_action(action, "AXIS_RIGHTX")
        ry = _axis_from_action(action, "AXIS_RIGHTY")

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

    def step(self, action: Dict[str, Any]):
        # Backward-compatible step() API: apply action, then return the latest observation.
        # We do NOT block for a new frame here; use observe(wait_new=True) when you need it.
        self.apply_action(action)
        obs = self.observe(wait_new=False)
        return obs, 0.0, False, False, {}
