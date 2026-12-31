"""Fold counter split tests (P1-1): range count vs. call count.

``l3_fold_count`` counts folded ranges; ``fold_call_count`` counts successful
``_tool_fold`` calls. One call folding three ranges must move the first by 3
and the second by exactly 1; rejected folds move neither.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from test_live_compact import (  # noqa: E402
    LiveCompactEngine,
    _BaseTestCase,
    assert_tool_pairs_valid,
    make_round,
)


class FoldCounterTests(_BaseTestCase):
    def _l3_config(self) -> dict[str, Any]:
        return {
            "ingress_offload": True,
            "ingress_min_tokens": 4000,
            "local_cut": False,
            "stage_fold": True,
            "min_fold_saving": 2000,
            "rewrite_penalty_ratio": 0.01,
            "fold_conservatism": 1.0,
            "fold_cooldown_calls": 1,
            "keep_rounds": 2,
        }

    def _make_l3_session(
        self, cfg: dict[str, Any] | None = None, rounds: int = 20, chars: int = 6000
    ) -> tuple[LiveCompactEngine, Path, str, list[dict[str, Any]]]:
        engine, shadow, sid = self.make_engine(cfg or self._l3_config())
        msgs: list[dict[str, Any]] = [{"role": "user", "content": "Implement caching layer and tests."}]
        for i in range(1, rounds + 1):
            msgs.extend(make_round(i, chars))
        assert_tool_pairs_valid(msgs)
        return engine, shadow, sid, msgs

    def _drive_until_grant(self, engine: LiveCompactEngine, msgs: list[dict[str, Any]], max_calls: int = 60):
        """Drive select_context until a grant exists.

        First try with the original tail (urgent grants attach to tool/user
        tails); if no grant appears, append a pure-text assistant tail and
        drive again (econ grants only fire on a final-text turn).
        """
        result = None
        for _ in range(max_calls):
            result = engine.select_context(msgs)
            if engine._grant is not None:
                return result
        if not msgs or msgs[-1].get("role") != "assistant" or msgs[-1].get("tool_calls"):
            msgs.append({"role": "assistant", "content": "Done."})
        for _ in range(max_calls):
            result = engine.select_context(msgs)
            if engine._grant is not None:
                return result
        return result

    def _three_range_changes(self, engine: LiveCompactEngine, msgs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Build three disjoint two-label ranges from the grant issued by select_context."""
        result = self._drive_until_grant(engine, msgs)
        self.assertIsNotNone(result)
        grant = engine._grant
        self.assertIsNotNone(grant, "select_context must issue a fold grant")
        labels = grant["labels"]  # type: ignore[index]
        ordered = sorted(labels, key=lambda lbl: (int(lbl[1:]), lbl) if lbl[1:].isdigit() else (10**9, lbl))
        # First run with at least six labels -> three disjoint same-run pairs.
        run: list[str] = []
        for lbl in ordered:
            if run and labels[lbl].get("run_id") != labels[run[-1]].get("run_id"):
                if len(run) >= 6:
                    break
                run = [lbl]
            else:
                run.append(lbl)
        self.assertGreaterEqual(len(run), 6, f"need >=6 labels in one run, got {run}")
        six = run[:6]
        return [
            {"start_id": six[i], "end_id": six[i + 1], "text": f"Stage summary {i // 2 + 1}: cache work done."}
            for i in (0, 2, 4)
        ]

    def _fold(self, engine: LiveCompactEngine, msgs: list[dict[str, Any]], changes: list[dict[str, Any]]) -> dict[str, Any]:
        raw = engine.handle_tool_call(
            "live_compact_context", {"action": "fold", "changes": changes}, messages=msgs
        )
        data = json.loads(raw)
        self.assertIsInstance(data, dict)
        return data

    def test_fold_three_ranges_in_one_call_counts_ranges_and_one_call(self) -> None:
        engine, shadow, sid, msgs = self._make_l3_session()
        self.assertEqual(engine.l3_fold_count, 0)
        self.assertEqual(engine.fold_call_count, 0)

        data = self._fold(engine, msgs, self._three_range_changes(engine, msgs))
        self.assertNotIn("error", data, f"3-range fold failed: {data}")
        self.assertEqual(len(data.get("folded") or []), 3)
        self.assertEqual(data.get("changes"), 3)

        self.assertEqual(engine.l3_fold_count, 3)
        self.assertEqual(engine.fold_call_count, 1)

        st = engine.get_status()
        self.assertEqual(st.get("l3_folds"), 3)
        self.assertEqual(st.get("l3_fold_calls"), 1)

        engine.on_turn_complete(msgs, usage=None)
        panel = json.loads((shadow / sid / "panel-status.json").read_text(encoding="utf-8"))
        self.assertEqual(panel.get("l3_folds"), 3)
        self.assertEqual(panel.get("l3_fold_calls"), 1)

    def test_rejected_fold_does_not_increment_fold_counters(self) -> None:
        engine, _shadow, _sid, msgs = self._make_l3_session()
        self.assertIsNotNone(engine.select_context(msgs))

        bad_label = self._fold(engine, msgs, [{"start_id": "g9999", "text": "Valid summary text."}])
        self.assertIn("error", bad_label)
        self.assertEqual(engine.l3_fold_count, 0)
        self.assertEqual(engine.fold_call_count, 0)

        empty = self._fold(engine, msgs, [])
        self.assertIn("error", empty)
        self.assertEqual(engine.l3_fold_count, 0)
        self.assertEqual(engine.fold_call_count, 0)
        st = engine.get_status()
        self.assertEqual(st.get("l3_folds"), 0)
        self.assertEqual(st.get("l3_fold_calls"), 0)

    def test_state_save_load_roundtrip_preserves_fold_call_count(self) -> None:
        engine, shadow, sid, msgs = self._make_l3_session()
        data = self._fold(engine, msgs, self._three_range_changes(engine, msgs))
        self.assertNotIn("error", data, f"fold failed: {data}")
        self.assertEqual((engine.l3_fold_count, engine.fold_call_count), (3, 1))

        state_path = shadow / sid / "state.json"
        self.assertTrue(state_path.is_file())
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["counters"]["l3_fold_count"], 3)
        self.assertEqual(saved["counters"]["fold_call_count"], 1)

        restored = LiveCompactEngine(config={
            "shadow_dir": str(shadow),
            "shadow_max_mb": 64,
            "engine_mode": "cloud",
            "enabled": True,
        })
        restored.on_session_start(sid, hermes_home=str(shadow.parent / "hermes_home"))
        self.assertEqual(restored.l3_fold_count, 3)
        self.assertEqual(restored.fold_call_count, 1)

    def test_old_state_without_fold_call_count_loads_zero(self) -> None:
        engine, shadow, sid = self.make_engine(self._l3_config())
        engine.on_turn_complete([{"role": "user", "content": "seed"}], usage=None)
        state_path = shadow / sid / "state.json"
        self.assertTrue(state_path.is_file())
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state.setdefault("counters", {})["l3_fold_count"] = 5
        state["counters"].pop("fold_call_count", None)
        state_path.write_text(json.dumps(state), encoding="utf-8")

        restored = LiveCompactEngine(config={
            "shadow_dir": str(shadow),
            "shadow_max_mb": 64,
            "engine_mode": "cloud",
            "enabled": True,
        })
        restored.on_session_start(sid, hermes_home=str(shadow.parent / "hermes_home"))
        self.assertEqual(restored.l3_fold_count, 5)
        self.assertEqual(restored.fold_call_count, 0)

    def test_clone_and_session_reset_fold_call_count(self) -> None:
        engine, _shadow, _sid = self.make_engine(self._l3_config())
        engine.l3_fold_count = 4
        engine.fold_call_count = 2
        clone = engine.clone_for_agent()
        self.assertEqual(clone.l3_fold_count, 4)
        self.assertEqual(clone.fold_call_count, 2)
        engine.on_session_reset()
        self.assertEqual(engine.l3_fold_count, 0)
        self.assertEqual(engine.fold_call_count, 0)


if __name__ == "__main__":
    unittest.main()
