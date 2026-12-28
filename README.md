[English](README.md) | [简体中文](README_CN.md)

# Visual Ratchet (`visual-ratchet`)

**An open-source Agent Skill that brings calibrated visual QA, hard quality gates, and a monotonic Keep/Revert hill-climbing ratchet to coding and creative AI agents.**

> Your coding agent has unit tests for logic, linters for style, and compilers for types. **Why is it still shipping UI, slides, and video frames blind?**

---

## Before → After: Real 3-Round Visual Hill-Climbing

Real 3-round run on this repository's own 1280×640 GitHub cover poster (`graphic_design` rubric + `--context` anti-truncation gate, threshold `8.7`, max `3` rounds):

<table>
  <thead>
    <tr>
      <th width="33%" align="center">Round 1 · <code>v1</code><br/><code>7.46 / 10</code> · <code>KEEP</code></th>
      <th width="33%" align="center">Round 2 · <code>v2</code><br/><code>7.86 / 10</code> (<code>+0.40</code>) · <code>KEEP</code></th>
      <th width="33%" align="center">Round 3 · <code>v3</code><br/><code>8.01 / 10</code> (<code>+0.15</code>) · <code>LOCKED</code></th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td width="33%" align="center"><img src="assets/demo-v1.png" width="100%" alt="v1 baseline" /></td>
      <td width="33%" align="center"><img src="assets/demo-v2.png" width="100%" alt="v2 mid-climb" /></td>
      <td width="33%" align="center"><img src="assets/demo-v3.png" width="100%" alt="v3 locked best" /></td>
    </tr>
    <tr>
      <td width="33%" align="center">Weakest: <code>stopping_power</code> (6.74)</td>
      <td width="33%" align="center">Weakest: <code>stopping_power</code> (7.21)</td>
      <td width="33%" align="center">All 3 gates clean · Locked (<code>8.01</code>)</td>
    </tr>
  </tbody>
</table>

Real CLI progression from the 3-round run (`content_integrity` ≥ 0.89 every round, zero copy dropped):

```text
visual-ratchet | mode=ratchet | rubric=graphic_design | model=gemini-decision-1
------------------------------------------------------------------------
[KEEP           ] cover_poster | score=7.46/10 (best=7.46) | round=1
    -> Improved to 7.46 (best updated); target weakest dimension 'stopping_power_and_focal_point' (6.74/10) next.
[KEEP           ] cover_poster | score=7.86/10 (best=7.86) | round=2
    -> Improved to 7.86 (best updated); target weakest dimension 'stopping_power_and_focal_point' (7.21/10) next.
[STOP_MAX_ROUNDS] cover_poster | score=8.01/10 (best=8.01) | round=3
    -> Reached max rounds (3/3); lock best (8.01) and ship.
```

---

## 1-Minute Quick Start

### Install the Skill

```bash
# Option A: Install via skills CLI
npx skills add Claire-1003/visual-ratchet

# Option B: Manual clone into your agent's skills directory
git clone https://github.com/Claire-1003/visual-ratchet.git ~/.agents/skills/visual-ratchet
```

### Install Dependency & Run Zero-Friction Dry Run

```bash
pip install -r requirements.txt
python scripts/visual_qa.py --input path/to/preview.png --rubric web_ui --dry-run
```

### Run Live Scoring (Requires `GEMINI_API_KEY`)

> [!TIP]
> **Free tier is more than enough for daily use.** `gemini-decision-1` is available on the **Gemini API Free Tier** (get a free key in [Google AI Studio](https://aistudio.google.com/apikey), no credit card needed) and generates **0 output tokens**. Even on the Paid Tier, input is only `$0.10 / 1M tokens` — a typical multi-round polish costs fractions of a cent.

```bash
# PowerShell
$env:GEMINI_API_KEY="your-gemini-api-key"
python scripts/visual_qa.py --input path/to/preview.png --rubric web_ui --state ./scratch/ratchet_state.json

# macOS / Linux
export GEMINI_API_KEY="your-gemini-api-key"
python scripts/visual_qa.py --input path/to/preview.png --rubric web_ui --state ./scratch/ratchet_state.json
```

---

## How It Works: Visual + Hill-Climb + Ratchet

Powered by the official **Google Gemini Decisions API** (`gemini-decision-1` via `google-genai`), every evaluation runs in a single forward pass with **zero generated text tokens**, returning calibrated probabilities for:
1. **Hard Gates (`noul`)**: Binary defect or completeness checks (e.g., text overlap, clipped subtitles, deleted copy). Any triggered gate forces an immediate `REVERT`.
2. **Rubric Dimensions (`score`)**: Weighted 4-level criteria normalized to `0–10`, pinpointing the exact `weakest_dimension` to fix next.
3. **SHA-256 Fingerprint Cache**: Passed items (`PASS`) whose file bytes, rubric, reference, and context haven't changed return `CACHED_PASS` with zero API calls.

```mermaid
flowchart LR
    V1["Render Candidate"] --> FP{"Unchanged &<br/>already PASS?"}
    FP -- "Yes" --> CP["CACHED_PASS<br/>(0 API calls)"]
    FP -- "No" --> API["Gemini Decisions API<br/>(Hard Gates + 0-10 Score)"]
    API --> GATE{"Any Hard Gate<br/>Failed?"}
    GATE -- "Yes" --> REV["REVERT to Best<br/>Try Different Fix"]
    GATE -- "No" --> THR{"Score >=<br/>Threshold?"}
    THR -- "Yes" --> PASS["PASS & Freeze"]
    THR -- "No" --> IMP{"Score > Best<br/>by >= min_delta?"}
    IMP -- "No (Regressed)" --> REV
    IMP -- "No (Plateau)" --> PLAT["STOP_PLATEAU<br/>(1 Diagnosis or Ship Best)"]
    IMP -- "Yes" --> CAP{"Round >=<br/>Max Rounds?"}
    CAP -- "Yes" --> MAX["STOP_MAX_ROUNDS<br/>(Ship Best)"]
    CAP -- "No" --> KEEP["KEEP & Update Best<br/>Fix Weakest Dimension"]
    KEEP --> V1
    REV --> V1
```

---

## Two Modes & Six Built-In Rubrics

| Mode | Flag | Purpose |
| :--- | :--- | :--- |
| **Ratchet** (default) | `--mode ratchet` | Iterative visual hill-climbing with `KEEP` / `REVERT` / `PASS` / `CACHED_PASS` / `STOP_PLATEAU` / `STOP_MAX_ROUNDS`. |
| **Triage** | `--mode triage` | One-shot batch screening of dozens/hundreds of images or short clips into `HOT` (≥ 8.0), `WARM` (≥ 6.0), and `SKIP`. |

| Preset (`--rubric`) | Best For | Hard Gates (`noul`) | Scored Dimensions (`score`) |
| :--- | :--- | :--- | :--- |
| `web_ui` | Web apps, dashboards, landing pages, mobile/game UIs | Overlap/clipping, broken layout/assets, unreadable contrast | Visual hierarchy, layout & alignment, typography, aesthetic craft |
| `slides` | PPT, Google Slides, Keynote, Reveal.js, Marp | Overflow/overlap, wall-of-text, placeholders/broken visuals | Focal clarity, whitespace & balance, typography, visual storytelling |
| `video_frame` | Remotion, Manim, screencasts, edited clips | Subtitle safe zone, overlay collision, render artifacts | Composition, caption legibility, color/lighting, production polish |
| `graphic_design` | Posters, thumbnails, covers, social cards | Headline clipping/legibility, severe visual artifacts | Stopping power, composition, display typography, color harmony |
| `diagram_chart` | Data charts, scientific plots, Mermaid/SVG diagrams | Label overlap, missing/illegible labels, broken connectors | Clarity & comprehension, structural flow, labeling, visual encoding |
| `media_triage` | Batch photo & raw clip screening (`--mode triage`) | Severe blur/exposure, corrupted/obstructed frame | Subject clarity, composition, lighting/color, visual appeal |

---

## CLI Usage & Custom Rubrics

### Common Examples

```bash
# 1. Slide deck polish with style reference + anti-truncation context guard
python scripts/visual_qa.py \
  --input ./renders/slide_03.png \
  --rubric slides \
  --ref ./brand/cover_style.png \
  --context ./notes/slide_03_keypoints.txt \
  --threshold 8.7 --max-rounds 3 \
  --state ./scratch/ratchet_state.json --json

# 2. Batch triage a folder of generated images or video clips
python scripts/visual_qa.py \
  --mode triage \
  --input ./raw_candidates \
  --recursive \
  --rubric media_triage --json

# 3. Track versioned renders (demo-v1.png -> demo-v2.png) under one ledger key
python scripts/visual_qa.py \
  --input ./assets/demo-v2.png \
  --item-key cover_poster \
  --rubric graphic_design \
  --state ./scratch/ratchet_state.json

# 4. Override model via flag or environment variable
python scripts/visual_qa.py --input ./ui.png --rubric web_ui --model gemini-decision-1
```

### Custom Rubric JSON Schema

Pass any custom JSON file via `--rubric ./my_rubric.json`. Dimension weights must sum to `1.0`:

```json
{
  "name": "my_custom_rubric",
  "description": "Custom visual rubric.",
  "hard_gates": [
    {
      "id": "no_watermark",
      "instructions": "Does the image contain an unintended stock watermark?",
      "true_description": "A visible stock watermark or diagonal text overlay appears.",
      "false_description": "No unintended watermark is present.",
      "fail_when": "true",
      "threshold": 0.25
    }
  ],
  "dimensions": [
    {
      "id": "clarity",
      "weight": 0.5,
      "instructions": "How crisp and clear is the primary visual subject?",
      "criteria": [
        "Poor: muddy or confusing.",
        "Fair: recognizable but rough.",
        "Good: clean and clear.",
        "Excellent: sharp, publication-ready."
      ]
    },
    {
      "id": "polish",
      "weight": 0.5,
      "instructions": "How refined is the overall visual finish?",
      "criteria": [
        "Raw draft.",
        "Workable prototype.",
        "Polished design.",
        "Crafted studio quality."
      ]
    }
  ]
}
```

---

## Installing Across AI Coding Agents

`SKILL.md` follows the open Agent Skills specification and works out of the box with:
- **Antigravity / Codex**: place in `~/.agents/skills/visual-ratchet/` (or `<project>/.agents/skills/visual-ratchet/`).
- **Claude Code**: place in `~/.claude/skills/visual-ratchet/` (or `<project>/.claude/skills/visual-ratchet/`).
- **Cursor / OpenCode**: place in your workspace skills directory and reference `SKILL.md`.

---

## Optional Enhancements

### 1. Lightweight Global Trigger Rule (`GEMINI.md` / `CLAUDE.md` / `AGENTS.md`)

Add these 4 lines to your global agent instructions so your agent always produces a fast `v1` first and asks once before starting a ratchet loop:

```markdown
## Visual Ratchet Trigger
- For visual/multimodal deliverables (UI, slides, video frames, posters, charts, media triage), ship a fast v1 preview first; never start a multi-round loop unprompted.
- After v1, ask the user once with short options whether to run `visual-ratchet` (Skip / Light 2 rounds >= 8.3 / High-bar 3 rounds >= 8.7 / Batch triage).
- Load `visual-ratchet` only after confirmation; ask once per task and stop automatically on pass or cap.
```

### 2. Optional Phase 2: Unattended `Stop` Hook (`.agents/hooks.json`)

For autonomous CI or overnight batch polishing where you want the agent to verify visual gates before stopping (optional — not required for interactive use):

```json
{
  "hooks": {
    "Stop": [
      {
        "matcher": "",
        "hooks": [
          {
            "type": "command",
            "command": "python ~/.agents/skills/visual-ratchet/scripts/visual_qa.py --input ./renders --rubric web_ui --state ./scratch/ratchet_state.json --threshold 8.5 --json"
          }
        ]
      }
    ]
  }
}
```

---

## License

MIT License — see [LICENSE](LICENSE).
