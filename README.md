# NitroGen Linux Environment Adapter

Linux environment adapter to run **NitroGen-style vision->action agents** against games/emulators.

This repo is not affiliated with NVIDIA/MineDojo. It provides a practical bridge to:

- capture RGB observations from a game window (X11 / XWayland, plus a Wayland-friendly Spectacle option)
- inject standardized "gamepad" actions via a virtual controller (uinput)
- connect to NitroGen's existing ZMQ+pickle inference server (`serve.py`) without changing the model side

## What's in this repo

- `nitrogen_envd` (C++):
	- captures observations as single RGB frames
	- accepts actions (16 buttons + 4 axes) over a small TCP protocol
	- can inject actions via a virtual uinput gamepad
- `nitrogen_client` (C++): a tiny smoke-test client (receive frames, optionally send actions)
- Python glue in `python/`:
	- speaks NitroGen’s ZMQ REQ/REP + pickle protocol
	- speaks this repo’s TCP protocol to `nitrogen_envd`
	- provides a play loop with optional OCR / coach / recording for data collection

## Build

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j
```

## Python setup

For Python details, see [python/README.md](python/README.md).

Typical setup:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Notes:
- Pickle over the network is unsafe for untrusted peers; assume localhost.
- OCR requires `pytesseract` and a system `tesseract` binary.

## Quickstart (KDE Wayland via Spectacle)

For a repeatable end-to-end checklist (DuckStation + NitroGen model server + this adapter), see:

- [docs/duckstation-wayland.md](docs/duckstation-wayland.md)

Minimal copy/paste sequence:

1) Start NitroGen server (in the NitroGen repo):

`python scripts/serve.py /path/to/ng.pt --port 5555 --ctx 1`

If you see `ValueError: VL sequence length exceeds the max sequence length`, reduce context (e.g. keep `--ctx 1`) or use a checkpoint/config that supports longer histories.

2) Start capture + controller daemon (this repo):

`./build/nitrogen_envd --listen 127.0.0.1:5556 --backend spectacle --spectacle-mode activewindow --obs-width 256 --obs-height 256 --fps 10 --ban-buttons START,SELECT`

3) Start the play loop (this repo):

`PYTHONPATH=python python python/scripts/play_linux.py --model 127.0.0.1:5555 --envd 127.0.0.1:5556 --steps 100000 --action-hz 12 --record-dir runs/run1 --record-frame-hz 2 --record-ring-hz 12 --progress-memory`

## Quickstart (X11 / XWayland capture)

X11 capture can be more stable than "active window" capture because it targets a specific window.

### Run DuckStation under XWayland (KDE Wayland)

```bash
chmod +x ~/Downloads/DuckStation-x64.AppImage
QT_QPA_PLATFORM=xcb SDL_VIDEODRIVER=x11 ~/Downloads/DuckStation-x64.AppImage
```

Verify it's on X11/XWayland:

```bash
xprop
```

...then click the DuckStation window. If you get output, you're good.

### Start `nitrogen_envd`

Title substring (simple, but titles can change per-game):

```bash
./build/nitrogen_envd \
	--listen 127.0.0.1:5556 \
	--backend x11 \
	--title "Resident Evil" \
	--obs-width 256 --obs-height 256 \
	--fps 30 \
	--ban-buttons START,SELECT
```

Or target a specific X11 window id:

```bash
xprop -root _NET_ACTIVE_WINDOW
```

Then:

```bash
./build/nitrogen_envd \
	--listen 127.0.0.1:5556 \
	--backend x11 \
	--window-id 0x123456 \
	--obs-width 256 --obs-height 256 \
	--fps 30 \
	--ban-buttons START,SELECT
```

Smoke test:

```bash
./build/nitrogen_client --connect 127.0.0.1:5556 --frames 30 --write-ppm out
```

## Data & ML (recording for future retraining)

The Python play loop can record enough structure to build training datasets later.
The intent is to keep a lightweight "always-on" log, and also dump dense, training-ready **failure segments** when something goes wrong.

### Recommended run flags

```bash
PYTHONPATH=python python python/scripts/play_linux.py \
	--model 127.0.0.1:5555 \
	--envd 127.0.0.1:5556 \
	--steps 100000 \
	--action-hz 12 \
	--record-dir runs/run1 \
	--record-frame-hz 2 \
	--record-ring-hz 10 \
	--progress-memory
```

Notes:
- `--record-frame-hz` is for low-rate monitoring frames (smaller disk footprint).
- `--record-ring-hz` keeps an in-memory ring buffer so when a failure is detected, the surrounding dense frames can be dumped to disk.
- `--progress-memory` persists a simple "which nudge tends to change state" memory under the run directory (useful for stuck recovery and later analysis).

### Optional helpers (OCR / coach / planner)

If you're collecting data in games where the agent frequently opens menus or gets stuck, the play loop supports optional helpers:

- `--ocr` enables basic OCR UI detection (requires the system `tesseract` binary)
- `--coach re3` enables RE3-specific heuristics to close common menus
- `--planner walkthrough` + `--walkthrough-rag` can use OCR text to retrieve relevant walkthrough chunks

Walkthrough text is user-provided: pass a plain-text walkthrough file path via `--walkthrough-path`.

### Teleop recording (optional)

There is also a manual control recorder in `python/scripts/teleop_record.py`. If you use it, you may need extra deps from `requirements-teleop.txt`.

### What gets written under `--record-dir`

The run directory is intended to be self-contained:

- `events.jsonl`: actions + coach/planner/OCR/progress-memory events
- `frames/`: low-rate monitoring frames
- `failures/<timestamp>_<reason>/`:
	- `segment.json`: metadata for the failure
	- `ring_frames/`: dense JPEG frames extracted from the ring buffer
	- `label.txt`: auto-prefilled label when possible

### Labeling failure segments

Batch auto-label (fills `label.txt` when possible):

`PYTHONPATH=python python python/scripts/auto_label_failures.py --record-dir runs/run1`

Manual labeling helper:

`PYTHONPATH=python python python/scripts/label_failures.py --record-dir runs/run1`

### Exporting a portable dataset

Export a portable failure dataset (easy to copy to a training machine):

`PYTHONPATH=python python python/scripts/export_failure_dataset.py --record-dir runs/run1 --out runs/run1/export_failures`

## Action space

Matches NitroGen's unified layout:

- **16 binary buttons**: 4 d-pad, 4 face, LB/RB, LT/RT, L3/R3, Start, Back
- **4 continuous axes**: left stick (x,y), right stick (x,y)

In this repo's wire protocol we send:

- buttons as a 16-bit bitmask
- axes as signed int16 in the range [-32767, 32767]

Button bit order (LSB→MSB):

0. dpad_up
1. dpad_down
2. dpad_left
3. dpad_right
4. face_south
5. face_east
6. face_west
7. face_north
8. lb
9. rb
10. lt
11. rt
12. l3
13. r3
14. start
15. back

## Troubleshooting

- `envd connection closed` / `BrokenPipeError`: `nitrogen_envd` likely exited. Check its stderr first.
- Not listening on `:5556`: verify `./build/nitrogen_envd --listen 127.0.0.1:5556 ...` is running, then check `ss -ltnp | grep 5556`.
- Wayland + Spectacle: `--spectacle-mode activewindow` requires the game window to stay focused.
- uinput permissions: you may need a udev rule or root access for `/dev/uinput`.

## Notes / caveats

- X11 capture requires running under Xorg (or XWayland) and access to the window.
- uinput injection requires `/dev/uinput` access (often needs root or a udev rule).
- If the agent pauses the emulator, ban those buttons at the source with `nitrogen_envd --ban-buttons START,SELECT`. Use `--log-buttons` to verify what is being injected.

