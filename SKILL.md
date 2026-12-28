---
name: visual-ratchet
description: >
  Multimodal visual QA and hill-climbing ratchet loop powered by the Gemini
  Decisions API (gemini-decision-1). Use when iteratively improving UI screens,
  presentation slides, video frames, posters/thumbnails, diagrams/charts, or
  batch-triaging raw photos and short video clips. Enforces keep/revert
  monotonic progress, SHA-256 pass caching, and hard quality gates.
---

# Visual Ratchet SOP

Use `scripts/visual_qa.py` to replace subjective self-review with calibrated
numerical scoring (`0–10`) and a strict **keep-or-revert ratchet** so visual
outputs never regress.

## 1. Gate Before Starting
- Always ship a fast **v1 preview or sample first**. Never start a multi-round
  ratchet loop unprompted.
- Ask the user once with concise options:
  - **Skip** (deliver v1 as-is)
  - **Light ratchet** (`--max-rounds 2 --threshold 8.3`)
  - **High-bar ratchet** (`--max-rounds 3 --threshold 8.7`)
  - **Batch triage** (`--mode triage`, sorts candidates into `HOT` / `WARM` / `SKIP`)
- Run the loop only after confirmation. Stop automatically once items pass or
  hit the round/plateau cap.

## 2. Select Rubric & Mode
Built-in presets in `rubrics/`:
- `web_ui` — Web/App/Dashboard/Game UI screenshots
- `slides` — PPT / Google Slides / Reveal.js / Marp slides
- `video_frame` — Remotion / Manim / edited video frames & subtitle safe zones
- `graphic_design` — Posters, thumbnails, covers, social cards
- `diagram_chart` — Data charts, scientific plots, Mermaid/SVG diagrams
- `media_triage` — Batch photo/video screening (`--mode triage`)

Optional flags:
- `--ref <style_image>` injects `style_consistency` against a target reference.
- `--context <text_or_file>` activates the `content_integrity` hard gate so
  edits cannot cheat by deleting required copy.
- `--item-key <name>` keeps one ledger entry across versioned files (`demo-v1.png` → `demo-v2.png`).

## 3. Ratchet Loop (`--mode ratchet`)
1. **Snapshot before every edit**: save a backup copy or create a `git commit`
   before modifying any code, slide, or asset.
2. **Score**:
   ```bash
   python scripts/visual_qa.py --mode ratchet --input <dir_or_file> \
     --rubric <preset> --state ./scratch/ratchet_state.json \
     --threshold <T> --max-rounds <N> --json
   ```
3. **Execute the state-machine verdict strictly per item**:
   - `CACHED_PASS`: Unchanged item already passed — **do not touch it**.
   - `PASS`: Frozen at `best_score` — **do not edit further**.
   - `REVERT`: Hard gate failed or score regressed/tied — **immediately restore
     the last `best` snapshot**, then try a different fix strategy.
   - `KEEP`: Score improved — update your saved `best` snapshot, then edit
     **only the `weakest_dimension`** of unpassed items.
   - `STOP_PLATEAU`: Gain `< min_delta` — trigger the escape valve (at most
     **1** targeted visual inspection/diagnosis of the weakest dimension), or
     lock `best` and stop.
   - `STOP_MAX_ROUNDS`: Round cap reached — lock `best` and deliver.

## 4. Batch Triage (`--mode triage`)
For bulk photo/clip screening:
```bash
python scripts/visual_qa.py --mode triage --input <folder> \
  --rubric media_triage --json
```
Report `HOT` (≥ 8.0, no hard-gate failures), `WARM` (≥ 6.0), and `SKIP` items
ranked by score.

## 5. Cost & Model Discipline
- Run the ratchet loop on a balanced mid-tier execution model; reserve frontier
  reasoning only if the plateau escape valve truly needs it.
- **Never switch `thinking_level` mid-conversation** during a ratchet run, to
  preserve implicit prompt caching across rounds.
- Always pass `--state` so passed items hit `CACHED_PASS` with zero extra API
  calls.

## 6. Final Delivery
Present a concise before-vs-after table showing `item`, `v1 score`, `final best
score`, `rounds`, and `verdict`, highlighting which weak dimensions were fixed.
