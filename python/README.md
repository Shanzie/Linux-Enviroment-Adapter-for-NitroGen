# Python glue for NitroGen compatibility

This folder provides a small Python layer that:

- speaks NitroGen's **ZMQ REQ/REP + pickle** protocol to the model server (`serve.py`)
- speaks this repo's lightweight TCP protocol to `nitrogen_envd`
- exposes a `GamepadEnvLinux` class with `reset()` and `step()` returning **PIL.Image** observations

Button mapping note:
- `python/scripts/play_linux.py` mirrors NitroGen's `BUTTON_ACTION_TOKENS` ordering when interpreting `pred["buttons"]`.
- Tokens like `RIGHT_UP/RIGHT_RIGHT/RIGHT_LEFT/RIGHT_BOTTOM` are forwarded but are typically ignored by the default gamepad control path.

## Install

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Run

For the full DuckStation-on-Wayland runbook (startup order, ports, troubleshooting), see:

- [docs/duckstation-wayland.md](../docs/duckstation-wayland.md)

Terminal A (NitroGen model server; from NitroGen repo):

```bash
python serve.py /path/to/ng.pt --port 5555
```

Terminal B (game capture + input injection):

Wayland/KDE: focus the game window, then

```bash
./build/nitrogen_envd --listen 127.0.0.1:5556 --backend spectacle --spectacle-mode activewindow --obs-width 256 --obs-height 256 --fps 10
```

Terminal C (policy loop):

```bash
source .venv/bin/activate
python -m python.scripts.play_linux --model 127.0.0.1:5555 --envd 127.0.0.1:5556 --steps 1000
```

## Coach architecture roadmap

If you’re iterating on a higher-quality coach (progress engine, skill library, two-loop fast/slow design, multibox), see:

- [docs/coach-architecture-plan.md](../docs/coach-architecture-plan.md)

Notes:
- Pickle over the network is unsafe for untrusted peers; assume localhost.
- The Spectacle backend is slower than a native PipeWire backend; keep FPS modest (e.g., 5–15).
