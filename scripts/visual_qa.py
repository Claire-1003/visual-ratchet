#!/usr/bin/env python3
"""visual_qa.py — Multimodal visual quality scoring & hill-climbing ratchet CLI.

Powered by the official Google Gemini Decisions API (`gemini-decision-1` via
`google-genai` SDK). Evaluates images, videos, and PDFs against structured
hard-gate (`noul`) and graded rubric (`score`) questions with SHA-256
fingerprint caching and a strict keep/revert ratchet state machine.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Ensure clean UTF-8 output on Windows consoles and redirected pipes
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

DEFAULT_MODEL = "gemini-decision-1"
DEFAULT_THRESHOLD = 8.5
DEFAULT_MAX_ROUNDS = 3
DEFAULT_MIN_DELTA = 0.05
DEFAULT_TRIAGE_HOT = 8.0
DEFAULT_TRIAGE_WARM = 6.0

SUPPORTED_MEDIA: dict[str, tuple[str, str]] = {
    ".png": ("image", "image/png"),
    ".jpg": ("image", "image/jpeg"),
    ".jpeg": ("image", "image/jpeg"),
    ".webp": ("image", "image/webp"),
    ".mp4": ("video", "video/mp4"),
    ".mov": ("video", "video/quicktime"),
    ".webm": ("video", "video/webm"),
    ".pdf": ("document", "application/pdf"),
}

RUBRICS_DIR = Path(__file__).resolve().parent.parent / "rubrics"

STYLE_CONSISTENCY_WEIGHT = 0.20
STYLE_CONSISTENCY_DIMENSION: dict[str, Any] = {
    "id": "style_consistency",
    "weight": STYLE_CONSISTENCY_WEIGHT,
    "instructions": (
        "How closely does the candidate media match the visual style, color palette, "
        "typography, and overall aesthetic tone of the provided reference style image?"
    ),
    "criteria": [
        "Completely mismatched: clashes with the reference palette, typography, and visual language.",
        "Loosely related: shares a few surface traits, but overall tone or styling feels inconsistent.",
        "Mostly consistent: aligns well with the reference palette, layout feel, and visual mood.",
        "Seamless match: looks unmistakably crafted as part of the exact same design system as the reference.",
    ],
}

CONTENT_INTEGRITY_GATE: dict[str, Any] = {
    "id": "content_integrity",
    "instructions": (
        "Does the candidate media accurately preserve all required key points specified "
        "in the required context text without omitting, truncating, or distorting essential information?"
    ),
    "true_description": (
        "All required key points from the provided context are visibly present, legible, "
        "and accurately represented in the candidate."
    ),
    "false_description": (
        "One or more required key points from the context are missing, cut off, "
        "heavily truncated, or factually altered."
    ),
    "fail_when": "false",
    "threshold": 0.75,
}


class VisualRatchetError(Exception):
    """Expected user-facing CLI error (printed cleanly without traceback)."""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def list_presets() -> list[str]:
    if not RUBRICS_DIR.is_dir():
        return []
    return sorted(p.stem for p in RUBRICS_DIR.glob("*.json"))


def load_rubric(rubric_spec: str) -> tuple[dict[str, Any], str]:
    """Load a preset name or custom JSON file path, validate schema, and return (rubric, sha256)."""
    candidate = Path(rubric_spec)
    if candidate.is_file():
        rubric_path = candidate.resolve()
    else:
        preset_path = RUBRICS_DIR / f"{rubric_spec}.json"
        if preset_path.is_file():
            rubric_path = preset_path.resolve()
        else:
            presets = ", ".join(list_presets()) or "(none found)"
            raise VisualRatchetError(
                f"Rubric '{rubric_spec}' not found as a file or built-in preset. "
                f"Available presets: {presets}"
            )

    raw_bytes = rubric_path.read_bytes()
    try:
        data = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise VisualRatchetError(f"Invalid JSON in rubric '{rubric_path}': {exc}") from exc

    validate_rubric(data, str(rubric_path))
    rubric_hash = hashlib.sha256(raw_bytes).hexdigest()
    return data, rubric_hash


def validate_rubric(rubric: dict[str, Any], source: str = "<rubric>") -> None:
    if not isinstance(rubric, dict):
        raise VisualRatchetError(f"Rubric {source} must be a JSON object.")

    hard_gates = rubric.get("hard_gates", [])
    dimensions = rubric.get("dimensions", [])

    if not isinstance(hard_gates, list):
        raise VisualRatchetError(f"Rubric {source}: 'hard_gates' must be a list.")
    if not isinstance(dimensions, list) or not dimensions:
        raise VisualRatchetError(f"Rubric {source}: 'dimensions' must be a non-empty list.")

    seen_ids: set[str] = set()
    for gate in hard_gates:
        if not isinstance(gate, dict):
            raise VisualRatchetError(f"Rubric {source}: each hard_gate must be an object.")
        gid = gate.get("id")
        if not gid or not isinstance(gid, str):
            raise VisualRatchetError(f"Rubric {source}: hard_gate missing string 'id'.")
        if gid in seen_ids:
            raise VisualRatchetError(f"Rubric {source}: duplicate question id '{gid}'.")
        seen_ids.add(gid)
        if not gate.get("instructions"):
            raise VisualRatchetError(f"Rubric {source}: hard_gate '{gid}' missing 'instructions'.")
        fail_when = gate.get("fail_when", "true")
        if fail_when not in ("true", "false"):
            raise VisualRatchetError(
                f"Rubric {source}: hard_gate '{gid}' has invalid fail_when '{fail_when}' (expected 'true' or 'false')."
            )
        threshold = _get_gate_threshold(gate)
        if not (0.01 <= threshold <= 0.99):
            raise VisualRatchetError(
                f"Rubric {source}: hard_gate '{gid}' threshold {threshold} must be within [0.01, 0.99]."
            )

    weight_sum = 0.0
    for dim in dimensions:
        if not isinstance(dim, dict):
            raise VisualRatchetError(f"Rubric {source}: each dimension must be an object.")
        did = dim.get("id")
        if not did or not isinstance(did, str):
            raise VisualRatchetError(f"Rubric {source}: dimension missing string 'id'.")
        if did in seen_ids:
            raise VisualRatchetError(f"Rubric {source}: duplicate question id '{did}'.")
        seen_ids.add(did)
        if not dim.get("instructions"):
            raise VisualRatchetError(f"Rubric {source}: dimension '{did}' missing 'instructions'.")
        criteria = dim.get("criteria")
        if not isinstance(criteria, list) or len(criteria) < 2 or not all(
            isinstance(c, str) and c.strip() for c in criteria
        ):
            raise VisualRatchetError(
                f"Rubric {source}: dimension '{did}' must have a list of at least 2 non-empty criteria strings."
            )
        weight = dim.get("weight")
        if not isinstance(weight, (int, float)) or weight <= 0:
            raise VisualRatchetError(
                f"Rubric {source}: dimension '{did}' must have a positive numeric 'weight'."
            )
        weight_sum += float(weight)

    if abs(weight_sum - 1.0) > 1e-4:
        raise VisualRatchetError(
            f"Rubric {source}: dimension weights must sum to 1.0 (got {weight_sum:.4f})."
        )


def _get_gate_threshold(gate: dict[str, Any]) -> float:
    fail_when = gate.get("fail_when", "true")
    if "threshold" in gate:
        return float(gate["threshold"])
    if fail_when == "true" and "fail_threshold" in gate:
        return float(gate["fail_threshold"])
    if fail_when == "false" and "pass_threshold" in gate:
        return float(gate["pass_threshold"])
    return 0.25 if fail_when == "true" else 0.75


def resolve_context(context_arg: str | None) -> tuple[str | None, str]:
    """Resolve --context as a file path (if it exists) or literal text, returning (text, hash)."""
    if not context_arg:
        return None, ""
    maybe_path = Path(context_arg)
    if maybe_path.is_file():
        text = maybe_path.read_text(encoding="utf-8").strip()
    else:
        text = context_arg.strip()
    if not text:
        return None, ""
    return text, hashlib.sha256(text.encode("utf-8")).hexdigest()


def resolve_ref(ref_arg: str | None) -> tuple[Path | None, str]:
    """Validate optional --ref style image path and return (path, sha256)."""
    if not ref_arg:
        return None, ""
    ref_path = Path(ref_arg).resolve()
    if not ref_path.is_file():
        raise VisualRatchetError(f"Reference image not found: {ref_arg}")
    ext = ref_path.suffix.lower()
    if ext not in SUPPORTED_MEDIA or SUPPORTED_MEDIA[ext][0] != "image":
        raise VisualRatchetError(
            f"Reference file '{ref_arg}' must be an image (.png, .jpg, .jpeg, .webp)."
        )
    return ref_path, hashlib.sha256(ref_path.read_bytes()).hexdigest()


def discover_inputs(input_args: list[str], recursive: bool = False) -> list[Path]:
    """Discover supported media files from one or more file/directory paths."""
    found: list[Path] = []
    seen: set[Path] = set()
    for raw in input_args:
        p = Path(raw)
        if not p.exists():
            raise VisualRatchetError(f"Input path does not exist: {raw}")
        if p.is_file():
            ext = p.suffix.lower()
            if ext not in SUPPORTED_MEDIA:
                raise VisualRatchetError(
                    f"Unsupported media type '{ext}' for file: {p}. "
                    f"Supported: {', '.join(sorted(SUPPORTED_MEDIA))}"
                )
            rp = p.resolve()
            if rp not in seen:
                seen.add(rp)
                found.append(rp)
        elif p.is_dir():
            iterator = p.rglob("*") if recursive else p.glob("*")
            dir_files = sorted(
                (f.resolve() for f in iterator if f.is_file() and f.suffix.lower() in SUPPORTED_MEDIA),
                key=lambda x: str(x).lower(),
            )
            for rp in dir_files:
                if rp not in seen:
                    seen.add(rp)
                    found.append(rp)
    if not found:
        raise VisualRatchetError(
            f"No supported media files found in: {', '.join(input_args)}. "
            f"Supported extensions: {', '.join(sorted(SUPPORTED_MEDIA))}"
        )
    return found


def make_item_key(file_path: Path, base_dir: Path | None = None) -> str:
    """Stable POSIX-style key for state ledger entries."""
    anchor = base_dir or Path.cwd()
    try:
        return file_path.resolve().relative_to(anchor.resolve()).as_posix()
    except ValueError:
        return file_path.name


def compute_fingerprint(
    file_bytes: bytes,
    rubric_hash: str,
    ref_hash: str = "",
    context_hash: str = "",
) -> str:
    h = hashlib.sha256()
    h.update(file_bytes)
    h.update(b"|rubric:")
    h.update(rubric_hash.encode("utf-8"))
    h.update(b"|ref:")
    h.update(ref_hash.encode("utf-8"))
    h.update(b"|ctx:")
    h.update(context_hash.encode("utf-8"))
    return h.hexdigest()


def build_effective_rubric(
    base_rubric: dict[str, Any],
    has_ref: bool = False,
    has_context: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build active hard_gates and dimensions, dynamically injecting ref/context checks."""
    hard_gates = [dict(g) for g in base_rubric.get("hard_gates", [])]
    dimensions = [dict(d) for d in base_rubric.get("dimensions", [])]

    if has_context and not any(g["id"] == CONTENT_INTEGRITY_GATE["id"] for g in hard_gates):
        hard_gates.append(dict(CONTENT_INTEGRITY_GATE))

    if has_ref and not any(d["id"] == STYLE_CONSISTENCY_DIMENSION["id"] for d in dimensions):
        scale = 1.0 - STYLE_CONSISTENCY_WEIGHT
        for d in dimensions:
            d["weight"] = float(d["weight"]) * scale
        dimensions.append(dict(STYLE_CONSISTENCY_DIMENSION))

    return hard_gates, dimensions


def build_questions_payload(
    hard_gates: list[dict[str, Any]],
    dimensions: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Build the `questions` dictionary for `client.decisions.create`."""
    questions: dict[str, dict[str, Any]] = {}
    for gate in hard_gates:
        q: dict[str, Any] = {
            "type": "noul",
            "instructions": gate["instructions"],
        }
        if gate.get("true_description") and gate.get("false_description"):
            q["criteria"] = {
                "true_description": gate["true_description"],
                "false_description": gate["false_description"],
            }
        questions[gate["id"]] = q

    for dim in dimensions:
        questions[dim["id"]] = {
            "type": "score",
            "instructions": dim["instructions"],
            "criteria": list(dim["criteria"]),
        }
    return questions


def _encode_media_block(file_path: Path, resolution: str | None = None) -> dict[str, Any]:
    ext = file_path.suffix.lower()
    block_type, mime_type = SUPPORTED_MEDIA[ext]
    b64_data = base64.b64encode(file_path.read_bytes()).decode("ascii")
    block: dict[str, Any] = {
        "type": block_type,
        "data": b64_data,
        "mime_type": mime_type,
    }
    if resolution and block_type in ("image", "video"):
        if block_type == "video" and resolution == "ultra_high":
            resolution = "high"
        block["resolution"] = resolution
    return block


def build_input_blocks(
    target_path: Path,
    ref_path: Path | None = None,
    context_text: str | None = None,
    resolution: str | None = None,
) -> list[dict[str, Any]]:
    """Construct multimodal `input` Content[] blocks for Gemini Decisions API."""
    blocks: list[dict[str, Any]] = []
    if ref_path is not None:
        blocks.append({"type": "text", "text": "Reference style image:"})
        blocks.append(_encode_media_block(ref_path, resolution=resolution))
    if context_text:
        blocks.append(
            {
                "type": "text",
                "text": f"Required key content that must be preserved accurately in the candidate:\n{context_text}",
            }
        )
    if ref_path is not None or context_text:
        blocks.append({"type": "text", "text": "Candidate media to evaluate:"})
    blocks.append(_encode_media_block(target_path, resolution=resolution))
    return blocks


def _extract_attr(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def parse_decision_response(
    response: Any,
    hard_gates: list[dict[str, Any]],
    dimensions: list[dict[str, Any]],
) -> dict[str, Any]:
    """Parse Decisions API response into hard-gate failures, normalized 0-10 scores, and weighted total."""
    prompt_feedback = _extract_attr(response, "prompt_feedback")
    if prompt_feedback is not None:
        block_reason = _extract_attr(prompt_feedback, "block_reason")
        if block_reason:
            raise VisualRatchetError(f"Decisions API blocked input: {block_reason}")

    answers = _extract_attr(response, "answers")
    if not answers:
        raise VisualRatchetError("Decisions API returned empty answers.")

    gate_results: dict[str, dict[str, Any]] = {}
    failed_gates: list[dict[str, Any]] = []

    for gate in hard_gates:
        gid = gate["id"]
        ans = answers[gid] if isinstance(answers, dict) else getattr(answers, gid, None)
        if ans is None:
            raise VisualRatchetError(f"Missing answer for hard gate '{gid}'.")
        prob = float(_extract_attr(ans, "noul"))
        conf = _extract_attr(ans, "confidence")
        fail_when = gate.get("fail_when", "true")
        threshold = _get_gate_threshold(gate)
        failed = (prob >= threshold) if fail_when == "true" else (prob < threshold)
        entry = {
            "noul": round(prob, 4),
            "confidence": round(float(conf), 4) if conf is not None else None,
            "fail_when": fail_when,
            "threshold": threshold,
            "failed": failed,
        }
        gate_results[gid] = entry
        if failed:
            failed_gates.append({"id": gid, **entry})

    dim_scores: dict[str, dict[str, Any]] = {}
    weighted_total = 0.0
    weakest_dim: str | None = None
    weakest_score = float("inf")

    for dim in dimensions:
        did = dim["id"]
        ans = answers[did] if isinstance(answers, dict) else getattr(answers, did, None)
        if ans is None:
            raise VisualRatchetError(f"Missing answer for dimension '{did}'.")
        raw_score = float(_extract_attr(ans, "score"))
        conf = _extract_attr(ans, "confidence")
        max_idx = max(1, len(dim["criteria"]) - 1)
        norm_score = max(0.0, min(10.0, (raw_score / max_idx) * 10.0))
        weight = float(dim["weight"])
        weighted_total += norm_score * weight

        dim_scores[did] = {
            "score_10": round(norm_score, 2),
            "raw_score": round(raw_score, 4),
            "weight": round(weight, 4),
            "confidence": round(float(conf), 4) if conf is not None else None,
        }
        if norm_score < weakest_score:
            weakest_score = norm_score
            weakest_dim = did

    return {
        "total_score": round(weighted_total, 2),
        "hard_gates": gate_results,
        "failed_gates": failed_gates,
        "dimensions": dim_scores,
        "weakest_dimension": weakest_dim,
        "weakest_score": round(weakest_score, 2) if weakest_dim is not None else None,
    }


def load_state(state_path: Path | None) -> dict[str, Any]:
    if state_path is None or not state_path.is_file():
        return {"version": 1, "items": {}}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("items"), dict):
            return data
    except Exception:
        pass
    return {"version": 1, "items": {}}


def save_state(state_path: Path | None, state: dict[str, Any]) -> None:
    if state_path is None:
        return
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def decide_ratchet_action(
    entry: dict[str, Any],
    evaluation: dict[str, Any],
    fingerprint: str,
    threshold: float,
    max_rounds: int,
    min_delta: float,
) -> tuple[str, dict[str, Any], str]:
    """Apply the keep/revert hill-climbing ratchet state machine for one item.

    Returns (decision, updated_entry, reason).
    """
    prev_best = float(entry.get("best_score", 0.0))
    prev_best_fp = entry.get("best_fingerprint")
    round_num = int(entry.get("round", 0)) + 1
    history = list(entry.get("history", []))

    total = float(evaluation["total_score"])
    failed_gates = evaluation["failed_gates"]
    weakest_dim = evaluation["weakest_dimension"]
    weakest_score = evaluation["weakest_score"]

    new_best = prev_best
    new_best_fp = prev_best_fp
    delta = round(total - prev_best, 2) if prev_best > 0 else round(total, 2)

    if failed_gates:
        decision = "REVERT"
        gate_names = ", ".join(f"{g['id']}={g['noul']}" for g in failed_gates)
        reason = f"Hard gate failed ({gate_names}); revert to best snapshot."
    elif total >= threshold:
        decision = "PASS"
        new_best = total
        new_best_fp = fingerprint
        reason = f"Reached target threshold ({total:.2f} >= {threshold:.2f}); frozen."
    elif prev_best > 0 and total <= prev_best:
        decision = "REVERT"
        reason = f"Score regressed or tied ({total:.2f} <= best {prev_best:.2f}); revert to best snapshot and try a different approach."
    elif prev_best > 0 and (total - prev_best) < min_delta:
        new_best = total
        new_best_fp = fingerprint
        decision = "STOP_PLATEAU"
        reason = (
            f"Score gain plateaued (+{total - prev_best:.2f} < min_delta {min_delta:.2f}); "
            f"run 1 targeted visual diagnosis or ship best ({new_best:.2f})."
        )
    elif round_num >= max_rounds:
        if total > prev_best:
            new_best = total
            new_best_fp = fingerprint
        decision = "STOP_MAX_ROUNDS"
        reason = f"Reached max rounds ({round_num}/{max_rounds}); lock best ({new_best:.2f}) and ship."
    else:
        new_best = total
        new_best_fp = fingerprint
        decision = "KEEP"
        reason = (
            f"Improved to {total:.2f} (best updated); target weakest dimension "
            f"'{weakest_dim}' ({weakest_score:.2f}/10) next."
        )

    history.append(
        {
            "round": round_num,
            "timestamp": utc_now_iso(),
            "fingerprint": fingerprint,
            "total_score": total,
            "delta": delta,
            "decision": decision,
            "failed_gates": [g["id"] for g in failed_gates],
            "weakest_dimension": weakest_dim,
        }
    )

    updated_entry = {
        "best_score": round(new_best, 2),
        "best_fingerprint": new_best_fp,
        "last_fingerprint": fingerprint,
        "round": round_num,
        "status": decision,
        "last_total_score": total,
        "weakest_dimension": weakest_dim,
        "history": history,
    }
    return decision, updated_entry, reason


def classify_triage_bucket(
    evaluation: dict[str, Any],
    hot_threshold: float = DEFAULT_TRIAGE_HOT,
    warm_threshold: float = DEFAULT_TRIAGE_WARM,
) -> str:
    if evaluation["failed_gates"]:
        return "SKIP"
    total = float(evaluation["total_score"])
    if total >= hot_threshold:
        return "HOT"
    if total >= warm_threshold:
        return "WARM"
    return "SKIP"


def create_genai_client() -> Any:
    """Create the official google-genai client with clear, friendly error messages."""
    try:
        from google import genai
    except ImportError as exc:
        raise VisualRatchetError(
            "Missing dependency 'google-genai'. Install it with: pip install -U google-genai"
        ) from exc

    if not os.environ.get("GEMINI_API_KEY") and not os.environ.get("GOOGLE_API_KEY"):
        raise VisualRatchetError(
            "GEMINI_API_KEY is not set. Set it before running (e.g. $env:GEMINI_API_KEY='your-key' on PowerShell or export GEMINI_API_KEY='your-key')."
        )

    client = genai.Client(http_options={"api_version": "v1beta"})
    if not hasattr(client, "decisions"):
        raise VisualRatchetError(
            "Your installed 'google-genai' SDK does not include `client.decisions`. "
            "Upgrade with: pip install -U google-genai (requires >= 3.2.0)."
        )
    return client


def evaluate_file(
    client: Any,
    model: str,
    file_path: Path,
    hard_gates: list[dict[str, Any]],
    dimensions: list[dict[str, Any]],
    ref_path: Path | None = None,
    context_text: str | None = None,
    resolution: str | None = None,
) -> dict[str, Any]:
    input_blocks = build_input_blocks(
        target_path=file_path,
        ref_path=ref_path,
        context_text=context_text,
        resolution=resolution,
    )
    questions = build_questions_payload(hard_gates, dimensions)
    response = client.decisions.create(
        model=model,
        input=input_blocks,
        questions=questions,
    )
    return parse_decision_response(response, hard_gates, dimensions)


def run_cli(argv: list[str] | None = None, client_override: Any = None) -> dict[str, Any]:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    model = args.model or os.environ.get("VISUAL_RATCHET_MODEL") or DEFAULT_MODEL
    rubric, rubric_hash = load_rubric(args.rubric)
    ref_path, ref_hash = resolve_ref(args.ref)
    context_text, context_hash = resolve_context(args.context)
    files = discover_inputs(args.input, recursive=args.recursive)
    hard_gates, dimensions = build_effective_rubric(
        rubric,
        has_ref=ref_path is not None,
        has_context=context_text is not None,
    )

    if args.item_key and len(files) != 1:
        raise VisualRatchetError(
            f"--item-key can only be used with a single input file (found {len(files)} files)."
        )

    state_path = Path(args.state).resolve() if args.state else None
    state = load_state(state_path) if args.mode == "ratchet" else {"version": 1, "items": {}}

    if args.dry_run:
        questions = build_questions_payload(hard_gates, dimensions)
        sample_blocks = [
            {k: (f"<base64:{len(v)} chars>" if k == "data" else v) for k, v in b.items()}
            for b in build_input_blocks(
                files[0], ref_path=ref_path, context_text=context_text, resolution=args.resolution
            )
        ]
        return {
            "dry_run": True,
            "mode": args.mode,
            "model": model,
            "rubric": rubric.get("name", args.rubric),
            "rubric_hash": rubric_hash[:12],
            "files_discovered": len(files),
            "files": [args.item_key] if args.item_key else [make_item_key(f) for f in files],
            "ref": str(ref_path) if ref_path else None,
            "context_active": context_text is not None,
            "hard_gates": [g["id"] for g in hard_gates],
            "dimensions": {d["id"]: round(float(d["weight"]), 4) for d in dimensions},
            "question_count": len(questions),
            "sample_input_blocks": sample_blocks,
        }

    client = client_override if client_override is not None else create_genai_client()
    results: list[dict[str, Any]] = []

    if args.mode == "ratchet":
        items_state = state.setdefault("items", {})
        for file_path in files:
            key = args.item_key or make_item_key(file_path)
            file_bytes = file_path.read_bytes()
            fp = compute_fingerprint(file_bytes, rubric_hash, ref_hash, context_hash)
            prev_entry = items_state.get(key, {})

            if (
                not args.no_cache
                and prev_entry.get("status") == "PASS"
                and prev_entry.get("best_fingerprint") == fp
            ):
                results.append(
                    {
                        "item": key,
                        "path": str(file_path),
                        "decision": "CACHED_PASS",
                        "total_score": prev_entry.get("best_score"),
                        "best_score": prev_entry.get("best_score"),
                        "round": prev_entry.get("round", 0),
                        "fingerprint": fp[:12],
                        "reason": "Unchanged file already passed; skipped API call.",
                        "weakest_dimension": prev_entry.get("weakest_dimension"),
                        "failed_gates": [],
                        "dimensions": {},
                    }
                )
                continue

            evaluation = evaluate_file(
                client=client,
                model=model,
                file_path=file_path,
                hard_gates=hard_gates,
                dimensions=dimensions,
                ref_path=ref_path,
                context_text=context_text,
                resolution=args.resolution,
            )
            decision, updated_entry, reason = decide_ratchet_action(
                entry=prev_entry,
                evaluation=evaluation,
                fingerprint=fp,
                threshold=args.threshold,
                max_rounds=args.max_rounds,
                min_delta=args.min_delta,
            )
            items_state[key] = updated_entry
            results.append(
                {
                    "item": key,
                    "path": str(file_path),
                    "decision": decision,
                    "total_score": evaluation["total_score"],
                    "best_score": updated_entry["best_score"],
                    "round": updated_entry["round"],
                    "fingerprint": fp[:12],
                    "reason": reason,
                    "weakest_dimension": evaluation["weakest_dimension"],
                    "weakest_score": evaluation["weakest_score"],
                    "failed_gates": evaluation["failed_gates"],
                    "hard_gates": evaluation["hard_gates"],
                    "dimensions": evaluation["dimensions"],
                }
            )

        save_state(state_path, state)
        summary_counts: dict[str, int] = {}
        for r in results:
            d = r["decision"]
            summary_counts[d] = summary_counts.get(d, 0) + 1

        return {
            "mode": "ratchet",
            "model": model,
            "rubric": rubric.get("name", args.rubric),
            "threshold": args.threshold,
            "max_rounds": args.max_rounds,
            "min_delta": args.min_delta,
            "state_file": str(state_path) if state_path else None,
            "summary": summary_counts,
            "results": results,
        }

    # Triage mode
    for file_path in files:
        key = args.item_key or make_item_key(file_path)
        evaluation = evaluate_file(
            client=client,
            model=model,
            file_path=file_path,
            hard_gates=hard_gates,
            dimensions=dimensions,
            ref_path=ref_path,
            context_text=context_text,
            resolution=args.resolution,
        )
        bucket = classify_triage_bucket(
            evaluation,
            hot_threshold=args.hot_threshold,
            warm_threshold=args.warm_threshold,
        )
        results.append(
            {
                "item": key,
                "path": str(file_path),
                "bucket": bucket,
                "total_score": evaluation["total_score"],
                "weakest_dimension": evaluation["weakest_dimension"],
                "failed_gates": evaluation["failed_gates"],
                "dimensions": evaluation["dimensions"],
            }
        )

    results.sort(key=lambda r: (r["bucket"] != "HOT", r["bucket"] != "WARM", -r["total_score"]))
    buckets = {
        "HOT": [r["item"] for r in results if r["bucket"] == "HOT"],
        "WARM": [r["item"] for r in results if r["bucket"] == "WARM"],
        "SKIP": [r["item"] for r in results if r["bucket"] == "SKIP"],
    }
    return {
        "mode": "triage",
        "model": model,
        "rubric": rubric.get("name", args.rubric),
        "hot_threshold": args.hot_threshold,
        "warm_threshold": args.warm_threshold,
        "counts": {k: len(v) for k, v in buckets.items()},
        "buckets": buckets,
        "results": results,
    }


def format_human_report(payload: dict[str, Any]) -> str:
    lines: list[str] = []
    if payload.get("dry_run"):
        lines.append(f"[DRY RUN] visual-ratchet ({payload['mode']} mode)")
        lines.append(f"  Model      : {payload['model']}")
        lines.append(f"  Rubric     : {payload['rubric']} ({payload['rubric_hash']})")
        lines.append(f"  Files ({payload['files_discovered']}) : {', '.join(payload['files'])}")
        lines.append(f"  Hard Gates : {', '.join(payload['hard_gates']) or '(none)'}")
        dims_str = ", ".join(f"{k}={v:.2f}" for k, v in payload["dimensions"].items())
        lines.append(f"  Dimensions : {dims_str}")
        if payload.get("ref"):
            lines.append(f"  Style Ref  : {payload['ref']}")
        if payload.get("context_active"):
            lines.append("  Context    : active (content_integrity gate enabled)")
        lines.append("  Status     : OK (schema and inputs validated; no API call made)")
        return "\n".join(lines)

    mode = payload["mode"]
    lines.append(f"visual-ratchet | mode={mode} | rubric={payload['rubric']} | model={payload['model']}")
    lines.append("-" * 72)

    if mode == "ratchet":
        for r in payload["results"]:
            lines.append(
                f"[{r['decision']:<15}] {r['item']} | score={r['total_score']}/10 "
                f"(best={r['best_score']}) | round={r['round']}"
            )
            lines.append(f"    -> {r['reason']}")
            if r.get("dimensions"):
                dim_summary = " | ".join(
                    f"{k}:{v['score_10']:.1f}" for k, v in r["dimensions"].items()
                )
                lines.append(f"    dims: {dim_summary}")
        lines.append("-" * 72)
        summary_str = ", ".join(f"{k}={v}" for k, v in payload["summary"].items())
        lines.append(f"Summary: {summary_str}")
    else:
        for r in payload["results"]:
            gate_note = ""
            if r["failed_gates"]:
                gate_note = " | FAILED: " + ", ".join(g["id"] for g in r["failed_gates"])
            lines.append(f"[{r['bucket']:<4}] {r['total_score']:>5.2f}/10 | {r['item']}{gate_note}")
        lines.append("-" * 72)
        c = payload["counts"]
        lines.append(f"Buckets: HOT={c['HOT']}, WARM={c['WARM']}, SKIP={c['SKIP']}")

    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="visual_qa.py",
        description="Multimodal visual QA & hill-climbing ratchet powered by Gemini Decisions API.",
    )
    parser.add_argument(
        "--mode",
        choices=["ratchet", "triage"],
        default="ratchet",
        help="Execution mode: 'ratchet' (iterative hill-climbing) or 'triage' (batch screening).",
    )
    parser.add_argument(
        "--input",
        action="append",
        required=True,
        help="Media file or directory path (repeatable). Supports png/jpg/webp/mp4/mov/webm/pdf.",
    )
    parser.add_argument(
        "--recursive",
        action="store_true",
        help="Recursively scan directories passed to --input.",
    )
    parser.add_argument(
        "--rubric",
        default="web_ui",
        help=f"Built-in preset name ({', '.join(list_presets())}) or path to custom JSON rubric.",
    )
    parser.add_argument(
        "--ref",
        default=None,
        help="Optional reference style image; dynamically adds a style_consistency score dimension.",
    )
    parser.add_argument(
        "--context",
        default=None,
        help="Optional required key text (or UTF-8 file path); enables anti-truncation content_integrity gate.",
    )
    parser.add_argument(
        "--model",
        default=None,
        help=f"Decisions API model name (default: $VISUAL_RATCHET_MODEL or '{DEFAULT_MODEL}').",
    )
    parser.add_argument(
        "--resolution",
        choices=["low", "medium", "high", "ultra_high"],
        default=None,
        help="Optional media resolution hint for image/video blocks.",
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=DEFAULT_THRESHOLD,
        help=f"Target pass score on 0-10 scale in ratchet mode (default: {DEFAULT_THRESHOLD}).",
    )
    parser.add_argument(
        "--max-rounds",
        type=int,
        default=DEFAULT_MAX_ROUNDS,
        help=f"Maximum ratchet rounds per item before STOP_MAX_ROUNDS (default: {DEFAULT_MAX_ROUNDS}).",
    )
    parser.add_argument(
        "--min-delta",
        type=float,
        default=DEFAULT_MIN_DELTA,
        help=f"Minimum score gain required to avoid STOP_PLATEAU (default: {DEFAULT_MIN_DELTA}).",
    )
    parser.add_argument(
        "--hot-threshold",
        type=float,
        default=DEFAULT_TRIAGE_HOT,
        help=f"Minimum score for HOT bucket in triage mode (default: {DEFAULT_TRIAGE_HOT}).",
    )
    parser.add_argument(
        "--warm-threshold",
        type=float,
        default=DEFAULT_TRIAGE_WARM,
        help=f"Minimum score for WARM bucket in triage mode (default: {DEFAULT_TRIAGE_WARM}).",
    )
    parser.add_argument(
        "--state",
        default=None,
        help="Path to ratchet state ledger JSON (e.g., ./scratch/ratchet_state.json).",
    )
    parser.add_argument(
        "--item-key",
        default=None,
        help="Optional stable ledger key for a single input file (e.g., 'poster' across demo-v1.png -> demo-v2.png).",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Ignore SHA-256 fingerprint cache and re-evaluate all items.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate inputs, rubric schema, and payload structure offline without calling the API.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output structured JSON for programmatic agent consumption.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        payload = run_cli(argv)
    except VisualRatchetError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Unexpected error: {exc}", file=sys.stderr)
        return 1

    if "--json" in (argv if argv is not None else sys.argv[1:]):
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(format_human_report(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
