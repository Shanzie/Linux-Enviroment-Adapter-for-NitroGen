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

`python scripts/serve.py /path/to/ng.pt --port 5555`

2) Start capture + controller daemon (this repo):

`./build/nitrogen_envd --listen 127.0.0.1:5556 --backend spectacle --spectacle-mode activewindow --obs-width 256 --obs-height 256 --fps 10`

3) Start the play loop (this repo):

`PYTHONPATH=python python python/scripts/play_linux.py --model 127.0.0.1:5555 --envd 127.0.0.1:5556 --steps 100000`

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

1) Start your game/emulator (example: DuckStation)

2) Easiest option: match by window title substring:

```bash
./build/nitrogen_envd --listen 127.0.0.1:5556 --title DuckStation --obs-width 256 --obs-height 256 --fps 30
```

If you prefer an explicit window id, you can use `xwininfo` (if installed) and then:

```bash
./build/nitrogen_envd --window-id 0x123456 --listen 127.0.0.1:5556 --obs-width 256 --obs-height 256 --fps 30
```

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

# Linux-Enviroment-Adapter-for-NitroGen
