# Archived launch commands (snapshot 2025-12-30)

This file is a manual archive of a previously working setup. Keep it around in case you need to revert quickly.

---

# Local launch commands (NOT COMMITTED)

This file is intentionally gitignored so you can keep machine-specific paths here.

## Quickstart (4 terminals)

### 1) Start NitroGen model server (NitroGen repo)

```bash
cd /home/Shanzie/Documents/Projects/NitroGen

# If you get: ModuleNotFoundError: No module named 'nitrogen'
# run ONE of these in the NitroGen repo first:
#   pip install -e .
# or (common src-layout fallback):
#   PYTHONPATH=src

python scripts/serve.py \
  /home/Shanzie/.cache/huggingface/hub/models--nvidia--NitroGen/snapshots/df04e6f6c84548bcbc66824c99d8895f151af23c/ng.pt \
  --port 5555 \
  --ctx 1
```

### 2) Start DuckStation under XWayland (KDE Wayland)

```bash
chmod +x /home/Shanzie/Downloads/DuckStation-x64.AppImage
QT_QPA_PLATFORM=xcb SDL_VIDEODRIVER=x11 /home/Shanzie/Downloads/DuckStation-x64.AppImage
```

### 3) Start env daemon (NitroGen-Linux repo)

```bash
cd /home/Shanzie/Documents/Projects/NitroGen-Linux

# Recommended: window-id targeting (stable even if the title changes)
xprop -root _NET_ACTIVE_WINDOW

./build/nitrogen_envd \
  --listen 127.0.0.1:5556 \
  --backend x11 \
  --window-id 0x4c0000a \
  --ban-buttons START,SELECT \
  --obs-width 256 --obs-height 256 \
  --fps 30
```

### 4) Start play loop (NitroGen-Linux repo)

```bash
cd /home/Shanzie/Documents/Projects/NitroGen-Linux

# One-time OCR dependency (recommended):
sudo dnf install -y tesseract
pip install -r requirements.txt

PYTHONPATH=python python python/scripts/play_linux.py \
  --model 127.0.0.1:5555 \
  --envd 127.0.0.1:5556 \
  --steps 100000 \
  --action-hz 12 \
  --coach re3 \
  --coach-verbose \
  --coach-confirm SOUTH \
  --coach-cancel NORTH \
  --ban-buttons START,BACK,LEFT_TRIGGER \
  --ocr \
  --planner walkthrough \
  --walkthrough-path docs/RE3-Text-Walkthrough.md \
  --walkthrough-rag \
  --walkthrough-topk 3 \
  --record-dir runs/re3_run1 \
  --record-ring-hz 12 \
  --progress-memory \
  --color on
```

## If needed

- Label failure segments: `PYTHONPATH=python python python/scripts/label_failures.py --record-dir runs/re3_run1`
- Auto-label failure segments (batch): `PYTHONPATH=python python python/scripts/auto_label_failures.py --record-dir runs/re3_run1`
- Manual label editor (optional): `PYTHONPATH=python python python/scripts/label_failures.py --record-dir runs/re3_run1`
- Export failure dataset (portable): `PYTHONPATH=python python python/scripts/export_failure_dataset.py --record-dir runs/re3_run1 --out runs/re3_run1/export_failures`
- If actions look too twitchy: `--action-hz 8`
- If it feels unresponsive: `--action-hz 15`
- Teleop (optional): `pip install -r requirements-teleop.txt` (may require `sudo dnf install -y gcc python3-devel`)
