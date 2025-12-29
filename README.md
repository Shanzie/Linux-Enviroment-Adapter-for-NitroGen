# NitroGen Linux Environment Adapter (C++)

Unofficial, community Linux environment adapter to run **NitroGen-style vision→action agents** against games/emulators on Linux.

This repo is not affiliated with NVIDIA/MineDojo; it’s a practical bridge so you can:
- capture frames from a running game/emulator on Linux (Wayland-friendly option included)
- inject standardized “gamepad” actions via a virtual controller
- connect to NitroGen’s existing ZMQ+pickle inference server (`serve.py`) without changing the model side

What you get right now:

- `nitrogen_envd`: a small daemon that
  - captures observations as **single RGB frames** from an **X11 window** (e.g., DuckStation)
  - accepts **gamepad actions** (16 buttons + 4 stick axes) over a small TCP protocol
  - (optionally) injects actions into the OS via a **virtual uinput gamepad**
- `nitrogen_client`: a tiny client used for smoke tests (connect, receive frames, optionally send actions)

This is intentionally minimal and backend-driven so you can later replace the X11/uinput pieces with a tighter DuckStation integration (or a Wayland/PipeWire capture backend).

## DuckStation quickstart (Wayland)

For a repeatable end-to-end checklist (DuckStation + NitroGen model server + this adapter), see:

- [docs/duckstation-wayland.md](docs/duckstation-wayland.md)

Minimal copy/paste sequence (KDE Wayland):

1) Start NitroGen server (in the NitroGen repo):

`python scripts/serve.py /path/to/ng.pt --port 5555 --ctx 1`

Important: the public `ng.pt` checkpoint currently reports `tokenizer_cfg.max_sequence_length = 256` and `num_visual_tokens_per_frame = 256`, which means the server will error if it accumulates more than 1 frame of history (you’ll see `ValueError: VL sequence length exceeds the max sequence length`).
So for this checkpoint, keep `--ctx 1` unless you’re willing to patch NitroGen itself / use a different checkpoint.

2) Start capture + controller daemon (this repo):

`./build/nitrogen_envd --listen 127.0.0.1:5556 --backend spectacle --spectacle-mode activewindow --obs-width 256 --obs-height 256 --fps 10 --ban-buttons START,SELECT`

3) Start the play loop (this repo):

`PYTHONPATH=python python python/scripts/play_linux.py --model 127.0.0.1:5555 --envd 127.0.0.1:5556 --steps 100000 --action-hz 12 --progress-memory --record-dir runs/run1 --record-frame-hz 2 --record-ring-hz 12`

If the agent keeps opening menus (common in RE-style games), try enabling the coach and banning known menu/map buttons for your control scheme:

`PYTHONPATH=python python python/scripts/play_linux.py --model 127.0.0.1:5555 --envd 127.0.0.1:5556 --steps 100000 --action-hz 12 --coach re3 --coach-verbose --ban-buttons START,BACK,LEFT_TRIGGER --ocr --planner walkthrough --walkthrough-path docs/RE3-Text-Walkthrough.md --walkthrough-rag --record-dir runs/re3_run1 --record-frame-hz 2 --record-ring-hz 12 --progress-memory --color on`

Notes:
- `--ban-buttons` in the play loop prevents those tokens from being sent.
- `--ban-buttons START,SELECT` in `nitrogen_envd` prevents DuckStation pause at the source.

Automatic labeling + dataset export:

- Auto-label failure segments: `PYTHONPATH=python python python/scripts/auto_label_failures.py --record-dir runs/re3_run1`
- Export a portable failure dataset: `PYTHONPATH=python python python/scripts/export_failure_dataset.py --record-dir runs/re3_run1 --out runs/re3_run1/export_failures`

If you want to play manually *while* still using the virtual controller (and record frames/actions for templates or demos), see the “Manual control + recording (teleop)” section in `launch-commands.md`.

For lower-manual-effort runs, there is an optional OCR + "stuck" recovery + coarse walkthrough planner path (all opt-in) that can automatically close pause/map/inventory screens and dump short failure segments for labeling.
This requires `pytesseract` plus the system `tesseract-ocr` binary.

If you enable `--walkthrough-rag`, the planner will also retrieve the most relevant walkthrough chunk(s) using OCR text and use that to pick small "nudges" when the agent is stuck (it still does not script full routes).

## Action space

Matches the paper’s unified layout:

- **16 binary buttons**: 4 d-pad, 4 face, LB/RB, LT/RT, L3/R3, Start, Back
- **4 continuous axes**: left stick (x,y), right stick (x,y)

In this repo’s wire protocol we send:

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

## Build

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j
```

## Run (X11)

### Running DuckStation AppImage under XWayland (KDE Wayland)

If you want X11 capture (no “active window” requirement), run DuckStation via XWayland.
With the AppImage at `~/Downloads/DuckStation-x64.AppImage`:

```bash
chmod +x ~/Downloads/DuckStation-x64.AppImage
QT_QPA_PLATFORM=xcb SDL_VIDEODRIVER=x11 ~/Downloads/DuckStation-x64.AppImage
```

Quick verification: run `xprop` and click the DuckStation window. If you get output, it’s on X11/XWayland.

1) Start your game/emulator (example: DuckStation)

2) Easiest option: match by window title substring:

Note: DuckStation often sets the window title to the *current game title* (e.g. "Resident Evil 3 - Nemesis"), not the string "DuckStation".
Use any substring you see in `WM_NAME` / `_NET_WM_NAME`.

```bash
./build/nitrogen_envd --listen 127.0.0.1:5556 --title DuckStation --obs-width 256 --obs-height 256 --fps 30
```

Example for the title shown in your `xprop` output:

```bash
./build/nitrogen_envd --listen 127.0.0.1:5556 --backend x11 --title "Resident Evil" --obs-width 256 --obs-height 256 --fps 30
```

If you prefer an explicit window id, you can use `xwininfo` (if installed) and then:

```bash
./build/nitrogen_envd --window-id 0x123456 --listen 127.0.0.1:5556 --obs-width 256 --obs-height 256 --fps 30
```

You can also grab the focused X11 window id like this:

```bash
xprop -root _NET_ACTIVE_WINDOW
```

Then pass the hex id (e.g. `0x4c0000a`) to `--window-id`.

3) In another terminal, connect the demo client:

```bash
./build/nitrogen_client --connect 127.0.0.1:5556 --frames 30 --write-ppm out
```

## Run (KDE Wayland via Spectacle)

On Fedora KDE Plasma Wayland, native window capture typically goes through portals/PipeWire.
This repo includes a pragmatic backend that uses KDE **Spectacle** to capture frames.

1) Focus the game window you want to capture.

2) Run:

```bash
./build/nitrogen_envd --listen 127.0.0.1:5556 --backend spectacle --spectacle-mode activewindow --obs-width 256 --obs-height 256 --fps 10
```

3) Connect the demo client:

```bash
./build/nitrogen_client --connect 127.0.0.1:5556 --frames 30 --write-ppm out
```

This should write `out_0000.ppm`, `out_0001.ppm`, ...

## Notes / caveats

- X11 capture requires running under Xorg (or XWayland) and access to the window.
- uinput injection requires `/dev/uinput` access (often needs root or a udev rule). `nitrogen_envd` will now create the virtual controller on startup when uinput is enabled.
- The paper describes a “frame-by-frame” simulator by intercepting the engine clock; this repo currently implements a **real-time** adapter loop. If you want clock-hook stepping on Linux, we can add an `LD_PRELOAD` backend for `clock_gettime`/`gettimeofday` later, but it is game-dependent.

