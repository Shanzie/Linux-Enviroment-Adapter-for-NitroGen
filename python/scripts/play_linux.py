from __future__ import annotations

import argparse
import time
from typing import Any, Dict

import numpy as np
from PIL import Image

from nitrogen_linux_adapter.gamepad_env_linux import GamepadEnvLinux, GamepadEnvLinuxConfig
from nitrogen_linux_adapter.nitrogen_zmq import NitroGenZmqClient


def _to_i16(x: float) -> int:
    x = float(max(-1.0, min(1.0, x)))
    return int(round(x * 32767.0))


def pred_to_action_dict(pred: Dict[str, Any], i: int) -> Dict[str, Any]:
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
    tokens = [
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
    for bi, name in enumerate(tokens):
        if bi < buttons.shape[1]:
            a[name] = int(buttons[i, bi] > 0.5)

    return a


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="127.0.0.1:5555", help="NitroGen serve.py host:port")
    ap.add_argument("--envd", default="127.0.0.1:5556", help="nitrogen_envd host:port")
    ap.add_argument("--steps", type=int, default=1000)
    ap.add_argument("--sleep", type=float, default=0.0, help="optional delay between steps")
    args = ap.parse_args()

    mhost, mport_s = args.model.split(":")
    ehost, eport_s = args.envd.split(":")

    model = NitroGenZmqClient(mhost, int(mport_s))
    env = GamepadEnvLinux(GamepadEnvLinuxConfig(envd_host=ehost, envd_port=int(eport_s)))

    model.reset()
    info = model.info()
    ratio = int(info.get("action_downsample_ratio", 1))
    if ratio <= 0:
        ratio = 1

    obs, _ = env.reset()
    assert isinstance(obs, Image.Image)

    for t in range(args.steps):
        pred = model.predict(obs)
        # pred contains chunked actions; execute them sequentially.
        n = int(np.asarray(pred.get("j_left")).shape[0])
        for i in range(n):
            act = pred_to_action_dict(pred, i)
            for _ in range(ratio):
                obs, _, _, _, _ = env.step(act)
                if args.sleep > 0:
                    time.sleep(args.sleep)

    env.close()
    model.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
