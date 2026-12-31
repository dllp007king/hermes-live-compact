"""P0-2: per-mode fold batch limits (routine 4 / urgent 8, retry inherits).

Reuses the offline stub + helpers from tests/test_live_compact.py (FoldTests
setup) instead of duplicating them. Run from the worktree root:

    ~/.hermes/cache/scratch/pytest-venv/bin/python -m pytest \
        tests/test_p0_maxchanges.py -q
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
import unittest
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _load_reference_tests():
    """Import tests/test_live_compact.py as a module (installs the ABC stub)."""
    path = PROJECT_ROOT / "tests" / "test_live_compact.py"
    spec = importlib.util.spec_from_file_location("test_live_compact_ref", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_tlc = _load_reference_tests()

from live_compact import LiveCompactEngine  # noqa: E402
from live_compact.engine import DEFAULTS  # noqa: E402
from live_compact.cards import message_text  # noqa: E402

make_round = _tlc.make_round
assert_tool_pairs_valid = _tlc.assert_tool_pairs_valid


class FoldMaxChangeTests(_tlc._BaseTestCase):
    def _l3_config(self) -> dict[str, Any]:
        return {
            "ingress_offload": True,
            "ingress_min_tokens": 4000,  # keep 6K-char (~1.7K token) rounds untouched by L1
            "local_cut": False,  # isolate L3 from L2 local cuts
            "stage_fold": True,
            "min_fold_saving": 2000,
            "rewrite_penalty_ratio": 0.01,
            "fold_conservatism": 1.0,
            "fold_cooldown_calls": 1,
            "keep_rounds": 2,
        }

    def _make_l3_session(
        self,
        cfg: dict[str, Any] | None = None,
        rounds: int = 20,
        chars: int = 6000,
    ) -> tuple[LiveCompactEngine, Path, str, list[dict[str, Any]]]:
        engine, shadow, sid = self.make_engine(cfg or self._l3_config())
        msgs: list[dict[str, Any]] = [{"role": "user", "content": "Implement caching layer and tests."}]
        for i in range(1, rounds + 1):
            msgs.extend(make_round(i, chars))
        assert_tool_pairs_valid(msgs)
        return engine, shadow, sid, msgs

    def _make_urgent_session(self) -> tuple[LiveCompactEngine, Path, str, list[dict[str, Any]]]:
        """L3 session pushed into the urgent zone: headroom (1K) <= braking margin (>=12K)."""
        engine, shadow, sid, msgs = self._make_l3_session()
        engine.update_model("test-model", 200_000)
        engine.threshold_percent = 0.8
        engine.threshold_tokens = int(200_000 * 0.8)  # usable window = 160_000
        engine.last_prompt_tokens = 159_000  # headroom 1_000 <= margin
        return engine, shadow, sid, msgs

    @staticmethod
    def _notice_text(proj: list[dict[str, Any]] | None) -> str:
        assert proj, "expected a projection"
        return message_text(proj[-1].get("content"))

    @staticmethod
    def _grant_labels(engine: LiveCompactEngine, n: int) -> list[str]:
        assert engine._grant is not None, "expected an active fold grant"
        labels = sorted(engine._grant["labels"].keys(), key=lambda s: int(s[1:]) if re.fullmatch(r"g\d+", s) else 10**9)
        assert len(labels) >= n, f"grant has only {len(labels)} labels, need {n}"
        return labels[:n]

    @staticmethod
    def _changes(labels: list[str]) -> list[dict[str, Any]]:
        return [{"start_id": lbl, "text": f"Stage summary for {lbl}: work done, next step recorded."} for lbl in labels]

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
        return result

    def _fold(self, engine: LiveCompactEngine, msgs: list[dict[str, Any]], changes: list[dict[str, Any]]) -> dict[str, Any]:
        return json.loads(engine.handle_tool_call(
            "live_compact_context",
            {"action": "fold", "changes": changes},
            messages=msgs,
        ))

    def test_fold_maxchange_defaults_and_schema(self) -> None:
        self.assertEqual(DEFAULTS["max_changes_econ"], 4)
        self.assertEqual(DEFAULTS["max_changes_urgent"], 8)

        engine, _, _ = self.make_engine({"max_changes_econ": 3})
        self.assertEqual(engine._fold_max_changes("econ"), 3)
        self.assertEqual(engine._fold_max_changes("urgent"), 8)
        self.assertEqual(engine._fold_max_changes("retry"), 8)  # bare retry defaults to urgent cap
        self.assertEqual(engine._fold_max_changes("retry", inherited=4), 4)  # retry inherits
        self.assertEqual(engine._fold_max_changes("retry", inherited=0), 8)  # invalid inherited falls back

        desc = engine.get_tool_schemas()[0]["parameters"]["properties"]["changes"]["description"]
        self.assertIn("1-8", desc)
        self.assertIn("routine 4", desc)
        self.assertIn("urgent or retry 8", desc)

    def test_fold_maxchange_econ_grant_rejects_5_changes(self) -> None:
        engine, _shadow, _sid, msgs = self._make_l3_session()
        proj = self._drive_until_grant(engine, msgs)
        self.assertIsNotNone(proj)
        assert proj is not None
        notice = self._notice_text(proj)
        self.assertIn("<live_compact_notice>", notice)
        self.assertIn("1~4", notice)
        self.assertNotIn("1~8", notice)
        assert engine._grant is not None
        self.assertEqual(engine._grant["mode"], "econ")
        self.assertEqual(engine._grant["max_changes"], 4)

        spans_before = engine.get_status()["active_spans"]
        data = self._fold(engine, msgs, self._changes(self._grant_labels(engine, 5)))
        self.assertIn("error", data, f"econ grant must reject 5 changes, got {data}")
        self.assertIn("cap of 4", str(data["error"]))
        self.assertIn("5 items", str(data["error"]))
        self.assertEqual(engine.get_status()["active_spans"], spans_before)

    def test_fold_maxchange_urgent_grant_accepts_8_changes(self) -> None:
        engine, _shadow, _sid, msgs = self._make_urgent_session()
        proj = self._drive_until_grant(engine, msgs)
        self.assertIsNotNone(proj)
        assert proj is not None
        notice = self._notice_text(proj)
        self.assertIn("<live_compact_notice>", notice)
        self.assertIn("1~8", notice)
        assert engine._grant is not None
        self.assertEqual(engine._grant["mode"], "urgent")
        self.assertTrue(engine._grant["urgent"])
        self.assertEqual(engine._grant["max_changes"], 8)

        data = self._fold(engine, msgs, self._changes(self._grant_labels(engine, 8)))
        self.assertNotIn("error", data, f"urgent grant must accept 8 changes, got {data}")
        self.assertEqual(len(data["folded"]), 8)

    def test_fold_maxchange_urgent_grant_rejects_9_changes(self) -> None:
        engine, _shadow, _sid, msgs = self._make_urgent_session()
        proj = self._drive_until_grant(engine, msgs)
        self.assertIsNotNone(proj)
        assert engine._grant is not None
        self.assertEqual(engine._grant["max_changes"], 8)
        # Count check fires before label resolution, so dummy labels suffice.
        data = self._fold(engine, msgs, self._changes([f"g{i:04d}" for i in range(1, 10)]))
        self.assertIn("error", data)
        self.assertIn("cap of 8", str(data["error"]))

    def test_fold_maxchange_retry_inherits_econ_cap(self) -> None:
        engine, _shadow, _sid, msgs = self._make_l3_session()
        proj = self._drive_until_grant(engine, msgs)
        self.assertIsNotNone(proj)
        assert engine._grant is not None
        self.assertEqual(engine._grant["max_changes"], 4)

        # Rejection under the econ grant earns a retry grant that must inherit 4.
        data = self._fold(engine, msgs, self._changes(self._grant_labels(engine, 5)))
        self.assertIn("error", data)
        assert engine._retry_grant is not None
        self.assertEqual(engine._retry_grant["max_changes"], 4)

        # The follow-up retry invitation must carry the inherited cap, not the urgent 8.
        # Expire the superseded grant by hand: handle_tool_call does not advance
        # _call_idx, so a retry grant would otherwise lapse with the original grant.
        engine._grant = None
        if msgs and msgs[-1].get("role") == "assistant" and msgs[-1].get("content") == "Done.":
            msgs.pop()  # retry notices attach to tool/user tails only
        proj2 = engine.select_context(msgs)  # retry grant lives one call only
        self.assertIsNotNone(proj2)
        assert proj2 is not None
        notice = self._notice_text(proj2)
        self.assertIn("<live_compact_notice>", notice)
        self.assertIn("1~4", notice)
        assert engine._grant is not None
        self.assertEqual(engine._grant["mode"], "retry")
        self.assertEqual(engine._grant["max_changes"], 4)

        # 5 is still over the inherited cap; 4 is accepted.
        over = self._fold(engine, msgs, self._changes(self._grant_labels(engine, 5)))
        self.assertIn("error", over)
        self.assertIn("cap of 4", str(over["error"]))
        # Rejection refreshed the retry grant (still 4); re-invite, then fold 4.
        engine._grant = None
        if msgs and msgs[-1].get("role") == "assistant" and msgs[-1].get("content") == "Done.":
            msgs.pop()  # retry notices attach to tool/user tails only
        proj3 = engine.select_context(msgs)  # retry grant lives one call only
        self.assertIsNotNone(proj3)
        assert engine._grant is not None
        self.assertEqual(engine._grant["max_changes"], 4)
        ok = self._fold(engine, msgs, self._changes(self._grant_labels(engine, 4)))
        self.assertNotIn("error", ok, f"retry grant must accept 4 changes, got {ok}")
        self.assertEqual(len(ok["folded"]), 4)

    def test_fold_maxchange_retry_inherits_urgent_cap(self) -> None:
        engine, _shadow, _sid, msgs = self._make_urgent_session()
        proj = self._drive_until_grant(engine, msgs)
        self.assertIsNotNone(proj)
        assert engine._grant is not None
        self.assertEqual(engine._grant["max_changes"], 8)

        # Any fold rejection (here: unknown label) must hand the retry grant the urgent cap.
        data = self._fold(engine, msgs, [{"start_id": "g9999", "text": "Valid summary text."}])
        self.assertIn("error", data)
        assert engine._retry_grant is not None
        self.assertEqual(engine._retry_grant["max_changes"], 8)

    def test_fold_maxchange_no_grant_defaults_to_econ_cap(self) -> None:
        engine, _shadow, _sid, msgs = self._make_l3_session()
        # No select_context: no grant at all, so the econ cap applies.
        self.assertIsNone(engine._grant)
        data = self._fold(engine, msgs, self._changes([f"g{i:04d}" for i in range(1, 6)]))
        self.assertIn("error", data)
        self.assertIn("cap of 4", str(data["error"]))


if __name__ == "__main__":
    unittest.main()
