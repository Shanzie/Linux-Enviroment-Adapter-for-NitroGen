from __future__ import annotations

import argparse
import json
import os
import time
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

import numpy as np

from nitrogen_linux_adapter.envd_client import EnvDClient


def _ensure_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)


def _clamp(v: float, lo: float, hi: float) -> float:
    return float(max(lo, min(hi, v)))


def _to_i16_from_unit(x: float) -> int:
    x = _clamp(x, -1.0, 1.0)
    return int(round(x * 32767.0))


def _axis_normalize(value: int, absinfo_min: int, absinfo_max: int) -> float:
    # Map raw abs range to [-1, 1] (best-effort)
    if absinfo_max == absinfo_min:
        return 0.0
    mid = (absinfo_max + absinfo_min) / 2.0
    half = (absinfo_max - absinfo_min) / 2.0
    return _clamp((value - mid) / half, -1.0, 1.0)


@dataclass
class PadState:
    # axes in [-1,1]
    lx: float = 0.0
    ly: float = 0.0
    rx: float = 0.0
    ry: float = 0.0

    # digital tokens
    buttons: Dict[str, int] = None  # initialized in __post_init__

    def __post_init__(self) -> None:
        if self.buttons is None:
            self.buttons = {}


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Mirror a physical controller to nitrogen_envd and record frames/actions.")
    ap.add_argument("--envd", default="127.0.0.1:5556", help="nitrogen_envd host:port")
    ap.add_argument("--out", default="teleop_dump", help="output directory")
    ap.add_argument("--hz", type=float, default=30.0, help="send rate")
    ap.add_argument("--seconds", type=float, default=30.0, help="record duration")

    ap.add_argument(
        "--device-substr",
        default="",
        help="Select /dev/input device whose name contains this substring (case-insensitive).",
    )
    ap.add_argument(
        "--list-devices",
        action="store_true",
        help="List available evdev input devices and exit.",
    )

    ap.add_argument(
        "--confirm-token",
        default="SOUTH",
        help="Token for confirm/interact (Cross). Used only for labeling; mapping is from evdev BTN_*.",
    )
    ap.add_argument(
        "--cancel-token",
        default="EAST",
        help="Token for cancel/back (Circle). Used only for labeling; mapping is from evdev BTN_*.",
    )
    return ap


def _import_evdev():
    try:
        from evdev import InputDevice, categorize, ecodes, list_devices  # type: ignore

        return InputDevice, categorize, ecodes, list_devices
    except Exception as e:  # pragma: no cover
        raise RuntimeError(
            "Missing 'evdev' dependency. Install it in this repo venv: pip install evdev\n"
            "On Fedora you may also need: sudo dnf install -y python3-devel gcc\n"
            f"Original error: {e}"
        )


def _pick_device(device_substr: str):
    InputDevice, _categorize, _ecodes, list_devices = _import_evdev()

    devs = [InputDevice(p) for p in list_devices()]
    if not devs:
        raise RuntimeError("No /dev/input devices found")

    if not device_substr:
        # best-effort: pick the first device with "controller" or "gamepad" in name
        for d in devs:
            n = (d.name or "").lower()
            if "controller" in n or "gamepad" in n:
                return d
        return devs[0]

    needle = device_substr.lower()
    for d in devs:
        if needle in (d.name or "").lower():
            return d

    names = [f"{d.path}  {d.name}" for d in devs]
    raise RuntimeError("No device matched substring. Devices:\n" + "\n".join(names))


def _list_devices() -> None:
    InputDevice, _categorize, _ecodes, list_devices = _import_evdev()
    for p in list_devices():
        d = InputDevice(p)
        print(f"{d.path}  {d.name}")


def _map_key(code: int, ecodes) -> Optional[str]:
    # This matches common Linux gamepad button codes.
    # Note: some controllers report Cross/Circle as BTN_SOUTH/BTN_EAST.
    if code == ecodes.BTN_SOUTH:
        return "SOUTH"
    if code == ecodes.BTN_EAST:
        return "EAST"
    if code == ecodes.BTN_WEST:
        return "WEST"
    if code == ecodes.BTN_NORTH:
        return "NORTH"

    if code == ecodes.BTN_TL:
        return "LEFT_SHOULDER"
    if code == ecodes.BTN_TR:
        return "RIGHT_SHOULDER"
    if code == ecodes.BTN_TL2:
        return "LEFT_TRIGGER"
    if code == ecodes.BTN_TR2:
        return "RIGHT_TRIGGER"

    if code == ecodes.BTN_SELECT:
        return "BACK"
    if code == ecodes.BTN_START:
        return "START"

    if code == ecodes.BTN_THUMBL:
        return "LEFT_THUMB"
    if code == ecodes.BTN_THUMBR:
        return "RIGHT_THUMB"

    if code == ecodes.BTN_DPAD_UP:
        return "DPAD_UP"
    if code == ecodes.BTN_DPAD_DOWN:
        return "DPAD_DOWN"
    if code == ecodes.BTN_DPAD_LEFT:
        return "DPAD_LEFT"
    if code == ecodes.BTN_DPAD_RIGHT:
        return "DPAD_RIGHT"

    return None


def _axis_kind(code: int, ecodes) -> Optional[str]:
    # Common mappings.
    if code == ecodes.ABS_X:
        return "LX"
    if code == ecodes.ABS_Y:
        return "LY"
    if code == ecodes.ABS_RX:
        return "RX"
    if code == ecodes.ABS_RY:
        return "RY"

    # Some controllers use Z/RZ for right stick or triggers.
    if code == ecodes.ABS_Z:
        return "Z"
    if code == ecodes.ABS_RZ:
        return "RZ"
    if code == ecodes.ABS_HAT0X:
        return "HATX"
    if code == ecodes.ABS_HAT0Y:
        return "HATY"

    return None


def main() -> int:
    args = _build_parser().parse_args()

    if args.list_devices:
        _list_devices()
        return 0

    ehost, eport_s = args.envd.split(":")
    out_dir = args.out
    _ensure_dir(out_dir)

    # Connect to envd
    envd = EnvDClient(ehost, int(eport_s))
    last_fid = envd.latest_frame_id()

    # Select physical controller
    dev = _pick_device(args.device_substr)
    print(f"Using input device: {dev.path}  {dev.name}")

    # Import evdev pieces now
    InputDevice, categorize, ecodes, _list_devices = _import_evdev()

    # Cache ABS ranges when available
    absinfo = dev.absinfo

    st = PadState()

    hz = float(args.hz)
    period = 1.0 / hz if hz > 0 else 0.0
    end_t = time.time() + float(args.seconds)

    i = 0
    next_send = time.time()

    # Non-blocking reads
    dev.grab()  # prevent double-input in other apps (optional but helpful)
    try:
        dev.fd  # ensure opened
        dev.set_nonblocking(True)

        while time.time() < end_t:
            # consume all pending events
            while True:
                try:
                    ev = dev.read_one()
                except BlockingIOError:
                    ev = None
                if ev is None:
                    break

                if ev.type == ecodes.EV_KEY:
                    token = _map_key(ev.code, ecodes)
                    if token is not None:
                        st.buttons[token] = 1 if ev.value else 0

                elif ev.type == ecodes.EV_ABS:
                    kind = _axis_kind(ev.code, ecodes)
                    if kind == "LX":
                        info = absinfo(ev.code)
                        st.lx = _axis_normalize(ev.value, info.min, info.max) if info else 0.0
                    elif kind == "LY":
                        info = absinfo(ev.code)
                        st.ly = _axis_normalize(ev.value, info.min, info.max) if info else 0.0
                    elif kind == "RX":
                        info = absinfo(ev.code)
                        st.rx = _axis_normalize(ev.value, info.min, info.max) if info else 0.0
                    elif kind == "RY":
                        info = absinfo(ev.code)
                        st.ry = _axis_normalize(ev.value, info.min, info.max) if info else 0.0
                    elif kind == "HATX":
                        st.buttons["DPAD_LEFT"] = 1 if ev.value < 0 else 0
                        st.buttons["DPAD_RIGHT"] = 1 if ev.value > 0 else 0
                    elif kind == "HATY":
                        st.buttons["DPAD_UP"] = 1 if ev.value < 0 else 0
                        st.buttons["DPAD_DOWN"] = 1 if ev.value > 0 else 0

            now = time.time()
            if period > 0 and now < next_send:
                time.sleep(min(0.002, next_send - now))
                continue

            # Build envd action mask (bit order matches GamepadEnvLinux mapping)
            buttons_mask = 0
            bit_map = {
                "DPAD_UP": 0,
                "DPAD_DOWN": 1,
                "DPAD_LEFT": 2,
                "DPAD_RIGHT": 3,
                "SOUTH": 4,
                "EAST": 5,
                "WEST": 6,
                "NORTH": 7,
                "LEFT_SHOULDER": 8,
                "RIGHT_SHOULDER": 9,
                "LEFT_TRIGGER": 10,
                "RIGHT_TRIGGER": 11,
                "LEFT_THUMB": 12,
                "RIGHT_THUMB": 13,
                "START": 14,
                "BACK": 15,
            }
            for name, bit in bit_map.items():
                if int(st.buttons.get(name, 0) or 0) != 0:
                    buttons_mask |= 1 << bit

            envd.send_action_raw(
                buttons_mask,
                _to_i16_from_unit(st.lx),
                _to_i16_from_unit(st.ly),
                _to_i16_from_unit(st.rx),
                _to_i16_from_unit(st.ry),
            )

            # Grab latest frame and write alongside action
            obs = envd.get_latest_frame_pil()
            if obs is not None:
                obs_path = os.path.join(out_dir, f"obs_{i:06d}.png")
                obs.save(obs_path)

            meta = {
                "i": i,
                "ts": time.time(),
                "buttons": {k: int(v) for k, v in st.buttons.items() if int(v) != 0},
                "lx": st.lx,
                "ly": st.ly,
                "rx": st.rx,
                "ry": st.ry,
            }
            with open(os.path.join(out_dir, f"act_{i:06d}.json"), "w", encoding="utf-8") as f:
                json.dump(meta, f)

            i += 1
            next_send = now + period

    finally:
        try:
            dev.ungrab()
        except Exception:
            pass
        envd.close()

    print(f"Wrote {i} steps to {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
