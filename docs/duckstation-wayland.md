# DuckStation (PS1) + NitroGen on Fedora KDE Wayland

This is the repeatable checklist to run NitroGen driving DuckStation on a Fedora KDE Plasma **Wayland** session.

You will run three processes:

- NitroGen model server (from the NitroGen repo): ZMQ REP on `127.0.0.1:5555`
- `nitrogen_envd` (this repo): capture + input on `127.0.0.1:5556`
- `play_linux.py` (this repo): bridges frames → model → actions

## 0) One-time setup

### Build this repo

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j
```

### Python deps (this repo)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### uinput (virtual controller)

Check that `/dev/uinput` exists:

```bash
ls -l /dev/uinput
```

If it doesn’t exist:

```bash
sudo modprobe uinput
```

If `nitrogen_envd` fails with permission errors, the quick validation is to run it once with `sudo`. The durable fix is a udev rule (varies by distro policy).

## 1) Start DuckStation and bind the controller

1) Launch DuckStation and start a PS1 title.

2) Start `nitrogen_envd` once (next section). It will create a controller named `nitrogen-virtual-gamepad`.

3) In DuckStation controller settings, bind Port 1 to `nitrogen-virtual-gamepad`.

Notes:
- If DuckStation is Flatpak, it may not see `/dev/uinput` due to sandboxing. Prefer a non-Flatpak DuckStation build for easiest access.

## 2) Start capture + input daemon (this repo)

Wayland capture is done via KDE Spectacle. This backend captures the active window (or configured mode).

Terminal A:

```bash
./build/nitrogen_envd \
  --listen 127.0.0.1:5556 \
  --backend spectacle \
  --spectacle-mode activewindow \
  --obs-width 256 --obs-height 256 \
  --fps 10
```

You should see:
- `Created virtual uinput controller (nitrogen-virtual-gamepad)`

Capture mode tips:
- `activewindow`: keep DuckStation focused
- `windowundercursor`: hover DuckStation before each capture (less convenient but avoids focus requirements)

Quick validation (optional):

```bash
./build/nitrogen_client --connect 127.0.0.1:5556 --frames 30 --write-ppm out
```

## 3) Start NitroGen model server (NitroGen repo)

Terminal B (inside the NitroGen repo):

```bash
python serve.py /path/to/ng.pt --port 5555
```

## 4) Start the play loop (this repo)

Terminal C:

```bash
source .venv/bin/activate
PYTHONPATH=python python python/scripts/play_linux.py \
  --model 127.0.0.1:5555 \
  --envd 127.0.0.1:5556 \
  --steps 100000
```

What happens:
- Frames are pulled from `nitrogen_envd` as PIL Images.
- Images are sent to NitroGen server via ZMQ+pickle (`{"type":"predict","image": <PIL.Image>}`)
- Returned actions are mapped using NitroGen’s `BUTTON_ACTION_TOKENS` order and injected via uinput.

## Troubleshooting

### No controller in DuckStation

- Confirm `nitrogen_envd` printed `Created virtual uinput controller ...`
- Check `/dev/uinput` exists and permissions allow opening it.
- If DuckStation is Flatpak, try a non-Flatpak installation.

### Capturing the wrong window

- Use `--spectacle-mode activewindow` and keep DuckStation focused.
- Or use `--spectacle-mode windowundercursor` and hover DuckStation.

### Performance is slow

Spectacle is not a high-FPS capture path. Reduce `--fps` to 5–10.
