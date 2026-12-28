#!/usr/bin/env python3
"""Unit tests for visual_qa.py (mocking Gemini Decisions API)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import visual_qa as vqa  # noqa: E402

# Minimal valid 1x1 PNG bytes for test fixtures
TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


class MockDecisionsClient:
    """Deterministic fake for `google.genai.Client.decisions.create`."""

    def __init__(self, handler):
        self.calls: list[dict[str, Any]] = []
        self.decisions = SimpleNamespace(create=self._create)
        self._handler = handler

    def _create(self, *, model: str, input: Any, questions: dict[str, Any]) -> Any:
        call_record = {"model": model, "input": input, "questions": questions}
        self.calls.append(call_record)
        answers_raw = self._handler(call_record, len(self.calls))
        answers = {
            qid: SimpleNamespace(**val) if isinstance(val, dict) else val
            for qid, val in answers_raw.items()
        }
        return SimpleNamespace(answers=answers, prompt_feedback=None)


def make_answers(
    questions: dict[str, Any],
    *,
    gate_probs: dict[str, float] | None = None,
    dim_scores_10: dict[str, float] | None = None,
    default_score_10: float = 7.0,
) -> dict[str, dict[str, Any]]:
    """Build mock Decisions API answers matching a questions payload."""
    gate_probs = gate_probs or {}
    dim_scores_10 = dim_scores_10 or {}
    out: dict[str, dict[str, Any]] = {}
    for qid, q in questions.items():
        if q["type"] == "noul":
            default_prob = 0.95 if qid == "content_integrity" else 0.05
            prob = gate_probs.get(qid, default_prob)
            out[qid] = {"type": "noul", "noul": prob, "confidence": 0.95}
        elif q["type"] == "score":
            s10 = dim_scores_10.get(qid, default_score_10)
            max_idx = len(q["criteria"]) - 1
            raw = (s10 / 10.0) * max_idx
            out[qid] = {"type": "score", "score": raw, "confidence": 0.90}
    return out


class TestRubrics(unittest.TestCase):
    def test_all_six_builtin_rubrics_valid(self) -> None:
        presets = vqa.list_presets()
        expected = {
            "diagram_chart",
            "graphic_design",
            "media_triage",
            "slides",
            "video_frame",
            "web_ui",
        }
        self.assertEqual(set(presets), expected)
        for name in presets:
            rubric, rhash = vqa.load_rubric(name)
            self.assertEqual(len(rhash), 64)
            weight_sum = sum(d["weight"] for d in rubric["dimensions"])
            self.assertAlmostEqual(weight_sum, 1.0, places=5, msg=f"{name} weights != 1.0")
            for dim in rubric["dimensions"]:
                self.assertEqual(len(dim["criteria"]), 4, msg=f"{name}.{dim['id']} should have 4 criteria")


class TestRatchetStateMachine(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.img = self.tmp_path / "screen.png"
        self.img.write_bytes(TINY_PNG + b"v1")
        self.state = self.tmp_path / "ratchet_state.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_keep_revert_pass_and_cached_pass(self) -> None:
        # Round 1: 7.0 -> KEEP (weakest = typography_and_readability at 5.5)
        # Round 2: 6.5 -> REVERT (regression; best stays 7.0)
        # Round 3: 8.8 -> PASS (best becomes 8.8)
        # Round 4 (same file bytes): CACHED_PASS (API NOT called!)
        schedule = [
            (
                {},
                {
                    "visual_hierarchy": 7.5,
                    "layout_and_alignment": 7.5,
                    "typography_and_readability": 5.5,
                    "aesthetic_craft_and_polish": 7.2,
                },
            ),
            ({}, {"visual_hierarchy": 6.5, "layout_and_alignment": 6.5, "typography_and_readability": 6.5, "aesthetic_craft_and_polish": 6.5}),
            ({}, {"visual_hierarchy": 9.0, "layout_and_alignment": 8.8, "typography_and_readability": 8.6, "aesthetic_craft_and_polish": 8.8}),
        ]

        def handler(call: dict[str, Any], call_idx: int) -> dict[str, Any]:
            gates, dims = schedule[call_idx - 1]
            return make_answers(call["questions"], gate_probs=gates, dim_scores_10=dims)

        client = MockDecisionsClient(handler)
        base_args = [
            "--input", str(self.img),
            "--rubric", "web_ui",
            "--state", str(self.state),
            "--threshold", "8.5",
            "--max-rounds", "5",
        ]

        # Round 1 -> KEEP
        res1 = vqa.run_cli(base_args, client_override=client)
        r1 = res1["results"][0]
        self.assertEqual(r1["decision"], "KEEP")
        self.assertEqual(r1["weakest_dimension"], "typography_and_readability")
        self.assertAlmostEqual(r1["best_score"], 7.03, places=2)

        # Round 2 (file changed, score drops) -> REVERT, best remains 7.03
        self.img.write_bytes(TINY_PNG + b"v2-worse")
        res2 = vqa.run_cli(base_args, client_override=client)
        r2 = res2["results"][0]
        self.assertEqual(r2["decision"], "REVERT")
        self.assertAlmostEqual(r2["best_score"], 7.03, places=2)

        # Round 3 (file changed, score >= 8.5) -> PASS
        self.img.write_bytes(TINY_PNG + b"v3-great")
        res3 = vqa.run_cli(base_args, client_override=client)
        r3 = res3["results"][0]
        self.assertEqual(r3["decision"], "PASS")
        self.assertGreaterEqual(r3["best_score"], 8.5)
        self.assertEqual(len(client.calls), 3)

        # Round 4 (unchanged file) -> CACHED_PASS without calling API
        res4 = vqa.run_cli(base_args, client_override=client)
        r4 = res4["results"][0]
        self.assertEqual(r4["decision"], "CACHED_PASS")
        self.assertEqual(len(client.calls), 3)

        # With --no-cache -> re-evaluates via API
        schedule.append(({}, {"visual_hierarchy": 9.0, "layout_and_alignment": 8.8, "typography_and_readability": 8.6, "aesthetic_craft_and_polish": 8.8}))
        res5 = vqa.run_cli(base_args + ["--no-cache"], client_override=client)
        self.assertEqual(res5["results"][0]["decision"], "PASS")
        self.assertEqual(len(client.calls), 4)

    def test_hard_gate_forces_revert(self) -> None:
        def handler(call: dict[str, Any], _idx: int) -> dict[str, Any]:
            return make_answers(
                call["questions"],
                gate_probs={"text_overlap_or_clipping": 0.62},
                default_score_10=9.4,
            )

        client = MockDecisionsClient(handler)
        res = vqa.run_cli(
            ["--input", str(self.img), "--rubric", "web_ui", "--state", str(self.state)],
            client_override=client,
        )
        r = res["results"][0]
        self.assertEqual(r["decision"], "REVERT")
        self.assertEqual(r["best_score"], 0.0)
        self.assertEqual(r["failed_gates"][0]["id"], "text_overlap_or_clipping")

    def test_stop_plateau(self) -> None:
        scores = [7.0, 7.03]

        def handler(call: dict[str, Any], idx: int) -> dict[str, Any]:
            return make_answers(call["questions"], default_score_10=scores[idx - 1])

        client = MockDecisionsClient(handler)
        args = [
            "--input", str(self.img),
            "--rubric", "web_ui",
            "--state", str(self.state),
            "--min-delta", "0.05",
            "--max-rounds", "5",
        ]
        res1 = vqa.run_cli(args, client_override=client)
        self.assertEqual(res1["results"][0]["decision"], "KEEP")

        self.img.write_bytes(TINY_PNG + b"v2-tiny-gain")
        res2 = vqa.run_cli(args, client_override=client)
        r2 = res2["results"][0]
        self.assertEqual(r2["decision"], "STOP_PLATEAU")
        self.assertAlmostEqual(r2["best_score"], 7.03, places=2)

    def test_stop_max_rounds(self) -> None:
        scores = [6.5, 7.4]

        def handler(call: dict[str, Any], idx: int) -> dict[str, Any]:
            return make_answers(call["questions"], default_score_10=scores[idx - 1])

        client = MockDecisionsClient(handler)
        args = [
            "--input", str(self.img),
            "--rubric", "web_ui",
            "--state", str(self.state),
            "--max-rounds", "2",
            "--threshold", "8.5",
        ]
        res1 = vqa.run_cli(args, client_override=client)
        self.assertEqual(res1["results"][0]["decision"], "KEEP")

        self.img.write_bytes(TINY_PNG + b"v2")
        res2 = vqa.run_cli(args, client_override=client)
        r2 = res2["results"][0]
        self.assertEqual(r2["decision"], "STOP_MAX_ROUNDS")
        self.assertAlmostEqual(r2["best_score"], 7.4, places=2)


class TestTriageRefContextAndDryRun(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_triage_bucketing_and_sorting(self) -> None:
        (self.tmp_path / "a_hot.png").write_bytes(TINY_PNG + b"a")
        (self.tmp_path / "b_warm.png").write_bytes(TINY_PNG + b"b")
        (self.tmp_path / "c_low.png").write_bytes(TINY_PNG + b"c")
        (self.tmp_path / "d_blurry_high.png").write_bytes(TINY_PNG + b"d")

        # Files are discovered alphabetically: a, b, c, d
        plan = [
            ({}, 8.6),
            ({}, 6.8),
            ({}, 4.5),
            ({"unusable_blur_or_exposure": 0.72}, 8.9),
        ]

        def handler(call: dict[str, Any], idx: int) -> dict[str, Any]:
            gates, score = plan[idx - 1]
            return make_answers(call["questions"], gate_probs=gates, default_score_10=score)

        client = MockDecisionsClient(handler)
        res = vqa.run_cli(
            ["--mode", "triage", "--input", str(self.tmp_path), "--rubric", "media_triage"],
            client_override=client,
        )
        self.assertEqual(res["counts"], {"HOT": 1, "WARM": 1, "SKIP": 2})
        self.assertEqual(res["results"][0]["bucket"], "HOT")
        self.assertIn("a_hot.png", res["results"][0]["item"])
        self.assertEqual(res["results"][1]["bucket"], "WARM")
        self.assertIn("b_warm.png", res["results"][1]["item"])

    def test_ref_and_context_injection(self) -> None:
        target = self.tmp_path / "slide.png"
        ref = self.tmp_path / "style_ref.png"
        ctx = self.tmp_path / "key_points.txt"
        target.write_bytes(TINY_PNG + b"slide")
        ref.write_bytes(TINY_PNG + b"ref")
        ctx.write_text("Must include: Q3 revenue $4.2M and 38% YoY growth.", encoding="utf-8")

        def handler(call: dict[str, Any], _idx: int) -> dict[str, Any]:
            # Verify style_consistency and content_integrity were dynamically injected
            self.assertIn("style_consistency", call["questions"])
            self.assertIn("content_integrity", call["questions"])
            # Verify both images and context text are in input blocks
            types = [b["type"] for b in call["input"]]
            self.assertEqual(types.count("image"), 2)
            self.assertTrue(any("Q3 revenue" in b.get("text", "") for b in call["input"]))
            # Fail content_integrity (noul < 0.75) to test fail_when == "false"
            return make_answers(
                call["questions"],
                gate_probs={"content_integrity": 0.40},
                default_score_10=9.0,
            )

        client = MockDecisionsClient(handler)
        res = vqa.run_cli(
            [
                "--input", str(target),
                "--rubric", "slides",
                "--ref", str(ref),
                "--context", str(ctx),
            ],
            client_override=client,
        )
        r = res["results"][0]
        self.assertEqual(r["decision"], "REVERT")
        self.assertEqual(r["failed_gates"][0]["id"], "content_integrity")
        self.assertIn("style_consistency", r["dimensions"])
        total_weight = sum(d["weight"] for d in r["dimensions"].values())
        self.assertAlmostEqual(total_weight, 1.0, places=3)

    def test_dry_run_offline(self) -> None:
        img = self.tmp_path / "chart.png"
        img.write_bytes(TINY_PNG)
        res = vqa.run_cli(["--input", str(img), "--rubric", "diagram_chart", "--dry-run"])
        self.assertTrue(res["dry_run"])
        self.assertEqual(res["files_discovered"], 1)
        self.assertEqual(res["rubric"], "diagram_chart")
        self.assertEqual(res["question_count"], 7)

    def test_item_key_across_versioned_files(self) -> None:
        v1 = self.tmp_path / "demo-v1.png"
        v2 = self.tmp_path / "demo-v2.png"
        v1.write_bytes(TINY_PNG + b"v1")
        v2.write_bytes(TINY_PNG + b"v2")
        state = self.tmp_path / "ratchet_state.json"

        scores = [7.46, 7.86]

        def handler(call: dict[str, Any], idx: int) -> dict[str, Any]:
            return make_answers(call["questions"], default_score_10=scores[idx - 1])

        client = MockDecisionsClient(handler)
        r1 = vqa.run_cli(
            [
                "--input", str(v1),
                "--item-key", "cover_poster",
                "--rubric", "graphic_design",
                "--state", str(state),
                "--threshold", "8.7",
                "--max-rounds", "3",
            ],
            client_override=client,
        )["results"][0]
        self.assertEqual(r1["item"], "cover_poster")
        self.assertEqual(r1["round"], 1)
        self.assertEqual(r1["decision"], "KEEP")

        r2 = vqa.run_cli(
            [
                "--input", str(v2),
                "--item-key", "cover_poster",
                "--rubric", "graphic_design",
                "--state", str(state),
                "--threshold", "8.7",
                "--max-rounds", "3",
            ],
            client_override=client,
        )["results"][0]
        self.assertEqual(r2["item"], "cover_poster")
        self.assertEqual(r2["round"], 2)
        self.assertEqual(r2["decision"], "KEEP")
        self.assertAlmostEqual(r2["best_score"], 7.86, places=2)

        with self.assertRaises(vqa.VisualRatchetError):
            vqa.run_cli(
                ["--input", str(self.tmp_path), "--item-key", "cover_poster", "--dry-run"]
            )


if __name__ == "__main__":
    unittest.main()
