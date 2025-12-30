# Coach Architecture Plan (NitroGen-Linux)

Date: 2025-12-30

This document turns the “two-loop coach” vision into an implementable roadmap for this repo, grounded in what already exists today.

## 0) Where we are today (actual implementation)

The current system already contains several key pieces of the vision, but they live primarily in the Python play loop.

### Current control loop

- Frame capture + action injection: `nitrogen_envd` (C++)
  - Streams RGB frames to a client.
  - Accepts actions (buttons bitmask + 4 axes) over TCP.
- Planning/acting loop: `python/scripts/play_linux.py`
  - Calls NitroGen ZMQ inference (`NitroGenZmqClient`).
  - Executes model action chunks at `--action-hz` (default 12 Hz) and applies `ratio` repeats.
  - Optionally runs OCR at `--ocr-hz` (default 1.5 Hz).

### Current “coach” functionality

Already implemented (and worth keeping):

- **Control gating / shaping (RE3)**: `python/nitrogen_linux_adapter/coach/re3_coach.py`
  - Hard button bans
  - Anti-menu-thrash (detect predicted menu-button spam → enter “menu_escape” → spam cancel)
  - UI close hold with inventory cooldown
  - Stick shaping to reduce right-stick spin (`right_deadzone`, `right_scale`)
  - Small “nudge macros” (`interact_sweep`, `camera_sweep`, `move_forward_then_turn`) triggered externally
- **UI/Text layer (minimal, OCR)**: `python/nitrogen_linux_adapter/coach/ocr_ui.py`
  - OCR is optional, low-rate, and conservative.
  - Extracts a few high-signal UI states (pause/map/item/equip/yesno/game_over).
- **Progress memory (episodic-lite)**: `python/nitrogen_linux_adapter/progress_memory.py`
  - State hash: 64-bit dHash on the full frame
  - “Progress” proxy: state hash changed
  - Learns which nudge tends to cause state change from that state (simple bandit-ish success rates)
- **Stuck detection** (visual similarity over time): `python/scripts/play_linux.py`
  - Computes MAD on a 64×64 grayscale vector.
  - If MAD stays below `--stuck-threshold` for `--stuck-seconds`, triggers a nudge.
- **Failure segments + always-on logging**: `python/nitrogen_linux_adapter/recording.py`
  - `events.jsonl` + low-rate frames + optional high-rate in-memory ring buffer
  - Dumps dense “failure segments” on stuck/game-over signals.

Also present (good scaffolding, but not the “slow LLM planner” yet):

- **Walkthrough planner**: `python/nitrogen_linux_adapter/coach/walkthrough_planner.py`
  - Coarse milestones; suggests nudges when stuck.
- **Lightweight walkthrough retrieval** (“RAG-ish”): `python/nitrogen_linux_adapter/coach/walkthrough_rag.py`
  - Local TF-IDF retrieval over walkthrough chunks.
  - Maps retrieved text to a small nudge choice.

### Gap vs your vision

Your vision adds (or strengthens):

- A real **progress engine** (scalar score, loop detection, novelty spikes, cut/load detection).
- A crisp **two-loop architecture**:
  - **Fast loop** (30–60 FPS-ish) computes signals + enforces constraints/skills.
  - **Slow loop** (0.5–2 Hz) picks intent + emits a short “policy snippet”.
- A true **skill library** (Coach chooses skills, not raw sticks) and a 3-mode controller:
  - NitroGen free
  - NitroGen constrained
  - Coach override
- A more explicit **episodic memory** (state/ocr/intent/skill/progress outcome) that can be queried.
- **Multibox** support as a first-class design constraint.

This plan keeps what works and incrementally upgrades the missing pieces without breaking the existing run pipeline.

## 1) Target architecture (two-loop, multibox-friendly)

### Processes and responsibilities

For each game instance ("box"):

1) `nitrogen_envd` (C++)
   - Captures frames at a configured FPS.
   - Injects actions via uinput.
   - Streams frames to a client.

2) **Fast Coach Loop** (initially Python, later migrate hot path to C++)
   - Runs at 10–30 Hz (practically) while envd captures at 30–60.
   - Computes progress/stuck/UI signals.
   - Maintains short-term rolling windows (3–10 seconds).
   - Applies the 3-mode control handoff and enforces constraints.
   - Executes skills/macro overrides deterministically.

3) NitroGen inference client
   - Produces raw continuous actions (sticks + buttons) as a “default exploration driver”.

Shared across instances (optional, but recommended for multibox):

4) **Slow Planner** (local LLM, 0.5–2 Hz)
   - Consumes compact “perceptual summaries” from each box.
   - Produces a short “policy snippet” per box (intent + constraints + micro-goals + preferred skills).

5) Dataset/event writer (can be per-box or centralized)
   - You already have per-box recording under `--record-dir`.
   - A central writer becomes useful when multiboxing many runs.

### Key design principle: stable contracts

To avoid rewrites, define two explicit JSON(-serializable) contracts:

- **Fast loop emits** `PerceptualSummary` (cheap, stable, no raw frames).
- **Slow loop emits** `PolicySnippet` (constraints + skill directives, never raw sticks).

Everything else can change internally without breaking the system.

## 2) Fast loop: Progress Engine v1 (RE3-friendly, pixel-only)

RE3 PS1 is perfect for progress via *cuts/transitions/UI changes*, not optical flow.

### Features to compute (cheap)

Compute these continuously (most can run on a 160×120 or 128×96 grayscale downsample):

- `scene_hash`: 64-bit dHash (you already have this, but compute on a fixed downscale)
- `novelty_mad`: MAD between consecutive downscaled grayscale frames (you already do this)
- `hist_change`: coarse histogram delta (e.g., 16 bins) between frames
- `scene_revisit_count`: count of current `scene_hash` in last N seconds
- `ui_ocr_signals`: from OCR (low rate) (you already have minimal signals)
- `text_stability_s`: time since OCR text meaningfully changed

Optional later (only if needed):

- `edge_density` in ROIs to detect menu boxes
- `letterbox_score` (cutscene)

### Progress score (first concrete formula)

Maintain rolling windows over the last 3–5 seconds:

Let:

- `new_scene` = current `scene_hash` not seen in last 5s
- `motion` = EMA of `novelty_mad`
- `hist_spike` = `hist_change` above threshold
- `ocr_changed` = OCR text changed meaningfully since last OCR tick
- `looping` = `scene_revisit_count` > N (e.g., >8 in 60s)
- `spin_signature` = high right-stick magnitude + low `motion` (model spinning)

Score (example, tune per run):

- `+2` if `new_scene`
- `+1` if `motion` above threshold for ≥0.4s
- `+1` if `hist_spike` (door fade/cut)
- `+1` if `ocr_changed`
- `-2` if `looping`
- `-2` if `spin_signature`

Then define:

- `progress_ok = score >= +1` (hysteresis recommended)
- `progress_bad = score <= -1`

This is intentionally “chunky” and event-driven for RE3.

### Replace “stuck” with “stuck modes”

Instead of a single stuck condition, classify into a few actionable modes:

- `stuck_geometry`: low motion + no scene change while forward intent/actions applied
- `stuck_ui`: OCR UI signals present OR OCR text stable and high UI heuristics
- `stuck_loop`: same scene revisited repeatedly across a longer window
- `stuck_spin`: low motion + high right-stick action over time

Each maps to a different intervention (skills).

## 3) Skill library and 3-mode controller (concrete)

### Skill library (v1)

Convert the existing nudge macros into a first-class skill library.

**Core skills (RE3-first but game-agnostic):**

- `InteractTap(repeat=1..3, spacing_ticks)`
- `MoveForward(seconds)`
- `TurnScan(direction, seconds, speed)`
- `Backtrack(seconds)`
- `UnstuckSequence()` (back → turn → forward)
- `MenuBackSpam(ticks)`
- `MenuConfirm()` / `MenuCancel()`
- `NoOp(seconds)` (useful when UI/cutscene detected)

Rules:

- Skills output *deterministic action traces* (buttons/axes over ticks).
- Skills must be safe with bans (`START`, `SELECT`).
- Skills must be interruptible (UI closed / progress detected).

### 3-mode handoff controller

Keep your exact desired states:

1) **NitroGen Free**
   - Pass-through (with safety bans).

2) **NitroGen Constrained**
   - Apply constraints to the model output:
     - clamp right-stick rotation rate
     - bias forward exploration slightly
     - suppress menu-open buttons outside UI
   - Your existing stick shaping + inventory suppression is already part of this.

3) **Coach Override**
   - Execute a skill for a short burst.
   - Exit early on progress events (new scene, door fade, OCR change).

Hysteresis / anti-ping-pong:

- After any override, enforce a cooldown window (e.g., 0.5–1.5s) before another override.
- Require `progress_bad` for M consecutive ticks to enter override.
- Require `progress_ok` for K consecutive ticks to return to Free.

## 4) Slow planner (local LLM) — what it outputs

### Inputs (from fast loop)

The slow planner should *never* see raw frames.

Feed it a compact `PerceptualSummary`, for example:

```json
{
  "box_id": "re3_box_01",
  "t": 123.4,
  "mode": "constrained",
  "progress_score": -2,
  "stuck_mode": "stuck_ui",
  "scene_hash": "a1b2c3d4e5f67890",
  "scene_revisit_60s": 9,
  "motion_ema": 0.004,
  "ocr": {
    "ok": true,
    "signals": {"yesno": true, "map": false, "pause": false, "game_over": false},
    "text": "..."
  },
  "recent_actions": ["NitroGen", "MenuBackSpam"],
  "memory": {
    "best_nudge": {"name": "interact_sweep", "score": 0.71, "total": 14}
  }
}
```

### Output: PolicySnippet

The slow planner returns a small, enforceable snippet:

```json
{
  "intent": "interact",
  "constraints": {
    "ban_buttons": ["START", "SELECT"],
    "suppress_menu_open": true,
    "max_right_x": 0.35,
    "forward_bias": 0.15
  },
  "preferred_skills": [
    {"name": "MenuCancel", "priority": 1},
    {"name": "InteractTap", "priority": 2, "params": {"repeat": 1}}
  ],
  "micro_goal": "Resolve YES/NO prompt safely",
  "ttl_s": 3.0,
  "why": "OCR indicates YES/NO; progress_score negative"
}
```

Fast loop responsibilities:

- Validate schema.
- Enforce TTL.
- Only allow a whitelist of skills/constraints.

## 5) Memory (make learning real without weights)

You already have the seed of this: `ProgressMemory` + `events.jsonl`.

Upgrade it into an explicit episodic store:

- Keyed by `scene_hash` (and optionally a secondary hash for UI ROIs)
- Stores compact episodes:
  - timestamps
  - OCR signals/text (truncated)
  - intent/skill chosen
  - progress delta / outcome

Two immediate payoffs:

1) Better loop detection (“we’ve seen this scene 12 times and tried 3 skills”).
2) Better action-value memory (“in this hash + YES/NO, cancel worked”).

Implementation approach:

- Keep writing to `events.jsonl`.
- Maintain an in-memory index for the current run.
- Persist a small JSON summary alongside `progress_memory.json`.

## 6) Multibox plan (do this early, but minimal)

Multibox requirements:

- Deterministic targeting per instance:
  - Separate envd ports (`5556`, `5557`, …)
  - Separate uinput devices
  - Separate DuckStation `--userdir` and memory cards
- Per-box run directories:
  - `runs/re3_box_01_runA/…`

Recommendation:

- Start with 2 boxes, then scale.
- Keep OCR at 1–2 Hz per box.
- Keep fast loop feature compute at 10–15 Hz per box (Python OK initially).

## 7) Roadmap (phased, “don’t drown”)

### Phase 1 — “Great coach without LLM” (1–3 days of focused work)

Goal: eliminate the bulk of aimless wandering and menu loops.

Deliverables:

- Progress Engine v1 (score + stuck-mode classification) integrated into the play loop.
- 3-mode controller with hysteresis.
- Skill library v1 (formalize existing macros + add Unstuck + menu skills).
- Recording: log `progress_score`, `stuck_mode`, `mode_transitions` to `events.jsonl`.

Success criteria (RE3):

- Stuck segments drop sharply (fewer “stuck” dumps per 10 minutes).
- Menu thrash is rare and resolves quickly.
- Camera spinning is visibly reduced.

#### Status (implemented)

Phase 1 is now implemented in this repo as a **game-agnostic** coach path, with RE3 as the first testbed.

Code locations:

- Progress engine: `python/nitrogen_linux_adapter/coach/progress_engine.py`
- Skill library: `python/nitrogen_linux_adapter/coach/skills.py`
- 3-mode controller: `python/nitrogen_linux_adapter/coach/controller.py`
- Wiring + recording fields: `python/scripts/play_linux.py`

Recommended RE3 test command (single box):

```bash
PYTHONPATH=python python python/scripts/play_linux.py \
  --model 127.0.0.1:5555 \
  --envd 127.0.0.1:5556 \
  --steps 100000 \
  --action-hz 12 \
  --coach general \
  --coach-verbose \
  --coach-confirm SOUTH \
  --coach-cancel EAST \
  --ban-buttons START,SELECT \
  --ocr \
  --planner walkthrough \
  --walkthrough-path docs/RE3-Text-Walkthrough.md \
  --walkthrough-rag \
  --record-dir runs/re3_phase1_general \
  --record-ring-hz 12 \
  --progress-memory \
  --color on
```

What to watch:

- Console:
  - “Hey, I’m making progress” messages should correlate with door/cut/UI transitions.
  - “Help, I’m stuck!” messages should be rare and should immediately trigger a recovery skill.
- `events.jsonl` under `--record-dir`:
  - `type=progress`: `score`, `stuck_mode`, `scene`, `motion_ema`, `ui`
  - `type=action`: includes `controller.mode`, `controller.skill`, and `progress.score`
  - `type=stuck`: includes `stuck_mode` and the current `scene`

### Phase 2 — Add the slow Intent Planner (local LLM) (3–7 days)

Goal: choose better high-level behaviors and avoid repeating bad recovery moves.

Deliverables:

- Define `PerceptualSummary` + `PolicySnippet` schema (JSON) and enforce in fast loop.
- Implement a slow planner stub first (rule-based), then swap in a local LLM.
- Memory summaries: fast loop sends last N episode summaries to the planner.

Success criteria:

- Planner reduces repeated recovery loops (e.g., doesn’t spam interact forever).
- Planner can recognize UI/cutscene and request `NoOp`/`MenuCancel` appropriately.

### Phase 3 — Optional RAG (walkthrough) as a “hint tool” (1–3 days)

You already have TF-IDF retrieval.

Deliverables:

- Tighten the trigger: only query when loop/stuck persists beyond X minutes or Y stuck events.
- Map hits into skills/micro-goals (never scripts).

Success criteria:

- RAG is rarely used but helpful when used.

### Phase 4 — Move hot path to C++ fast loop (when multibox stresses Python)

Goal: scale to many boxes and higher FPS.

Two viable approaches:

A) Keep protocol as-is; keep fast loop in Python but optimize and lower rates.
- Simplest; often sufficient.

B) Add optional “frame metadata” in C++ (recommended for 8+ boxes)
- Extend the TCP protocol (backward-compatible) so `nitrogen_envd` can optionally send:
  - downscaled grayscale
  - scene hash
  - histogram
  - timestamps
- Python reads metadata instead of recomputing.

Success criteria:

- Stable throughput at target box count (CPU bounded but predictable).

## 8) What to do next (very concrete)

If you want the shortest path to visible gains in RE3:

1) Implement Progress Engine v1 in Python (reuse existing MAD + dHash; add scene revisit windows + histogram delta + spin signature).
2) Refactor nudges into `Skill` objects and implement the 3-mode controller with hysteresis.
3) Log mode transitions and progress_score.

Then iterate thresholds with your recorded failure segments.

---

## Appendix: Recommended initial settings for RE3 multibox

- `nitrogen_envd` capture FPS: 30 (X11 backend) or 10–15 (Spectacle backend)
- `--action-hz`: 10–12
- OCR: `--ocr-hz 1.0–2.0`
- Recording: `--record-frame-hz 2`, `--record-ring-hz 10–12`

Frame sizes:

- Model input: 256×192 or 256×256 for throughput
- Fast-loop analysis: 160×120 or 128×96 grayscale (internal)
- OCR: crop from the original captured frame (don’t OCR the tiny analysis frame)
