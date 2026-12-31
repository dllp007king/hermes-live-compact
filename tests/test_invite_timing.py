"""L3 econ invitation timing: routine (econ) invitations only on a final text turn."""

import pathlib
import sys
import unittest
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from test_live_compact import (  # noqa: E402
    _BaseTestCase,
    assert_tool_pairs_valid,
    make_round,
    message_text,
)


class InviteTimingTests(_BaseTestCase):
    def _session(self, **over: Any):
        cfg: dict[str, Any] = {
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
        cfg.update(over)
        engine, _shadow, _sid = self.make_engine(cfg)
        engine._call_idx = 1
        msgs: list[dict[str, Any]] = [
            {"role": "user", "content": "Implement caching layer and tests."}
        ]
        for i in range(1, 21):
            msgs.extend(make_round(i, 6000))
        assert_tool_pairs_valid(msgs)
        return engine, msgs

    @staticmethod
    def _has_notice(proj: Any) -> bool:
        return bool(proj) and "<live_compact_notice>" in message_text(proj[-1].get("content"))

    @staticmethod
    def _final_text_msgs(msgs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [*msgs, {"role": "assistant", "content": "Done — final reply."}]

    def test_is_final_text_turn_helper(self) -> None:
        from live_compact.engine import LiveCompactEngine

        check = LiveCompactEngine._is_final_text_turn
        self.assertFalse(check([]))
        self.assertFalse(check([{"role": "tool", "tool_call_id": "c1", "content": "x"}]))
        self.assertFalse(check([{
            "role": "assistant", "content": "",
            "tool_calls": [{"id": "c1", "type": "function",
                            "function": {"name": "bash", "arguments": "{}"}}],
        }]))
        self.assertTrue(check([{"role": "assistant", "content": "done"}]))
        self.assertTrue(check([{"role": "assistant", "content": "done", "tool_calls": []}]))
        # Real Hermes flow: a fresh request ends with the new user message.
        self.assertTrue(check([{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}]))
        self.assertTrue(check([
            {"role": "user", "content": "task"},
            {"role": "assistant", "content": "finished text"},
            {"role": "user", "content": "next task"},
        ]))
        self.assertFalse(check([
            {"role": "user", "content": "task"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]},
            {"role": "user", "content": "interrupt"},
        ]))
        self.assertFalse(check([
            {"role": "assistant", "content": "text"},
            {"role": "tool", "tool_call_id": "c1", "content": "x"},
            {"role": "user", "content": "reminder"},
        ]))

    def test_econ_suppressed_on_tool_tail(self) -> None:
        engine, msgs = self._session()
        proj = [dict(m) for m in msgs]
        self.assertEqual(proj[-1]["role"], "tool")
        out = engine._maybe_stage_fold_notice(msgs, proj)
        self.assertIs(out, proj)
        self.assertFalse(self._has_notice(out))
        self.assertEqual(engine.notice_count, 0)
        self.assertIsNone(engine._grant)
        self.assertEqual(engine._next_invite_call, 0)
        self.assertEqual(engine._ignore_streak, 0)

    def test_econ_emitted_on_assistant_text_tail(self) -> None:
        engine, msgs = self._session()
        msgs = self._final_text_msgs(msgs)
        proj = [dict(m) for m in msgs]
        out = engine._maybe_stage_fold_notice(msgs, proj)
        self.assertTrue(self._has_notice(out))
        self.assertEqual(out[-1]["role"], "assistant")
        self.assertTrue(message_text(out[-1].get("content")).startswith("Done — final reply."))
        self.assertEqual(len(out), len(proj))
        self.assertEqual(engine.notice_count, 1)
        self.assertIsNotNone(engine._grant)
        assert engine._grant is not None
        self.assertEqual(engine._grant.get("mode"), "econ")
        self.assertEqual(engine._next_invite_call, engine._call_idx + 1)

    def test_urgent_still_emits_on_tool_tail(self) -> None:
        engine, msgs = self._session()
        # Force urgent: usable=1000, latest=999 -> headroom 1 <= braking margin.
        engine.threshold_tokens = 1000
        engine.last_prompt_tokens = 999
        proj = [dict(m) for m in msgs]
        self.assertEqual(proj[-1]["role"], "tool")
        out = engine._maybe_stage_fold_notice(msgs, proj)
        self.assertTrue(self._has_notice(out))
        self.assertEqual(engine.notice_count, 1)
        self.assertIsNotNone(engine._grant)
        assert engine._grant is not None
        self.assertEqual(engine._grant.get("mode"), "urgent")
        self.assertTrue(engine._grant.get("urgent"))

    def test_econ_timing_suppression_does_not_consume_cooldown(self) -> None:
        engine, msgs = self._session()
        # Mid-turn (tool tail): suppressed, no grant / cooldown / count consumed.
        tool_proj = [dict(m) for m in msgs]
        out1 = engine._maybe_stage_fold_notice(msgs, tool_proj)
        self.assertFalse(self._has_notice(out1))
        self.assertEqual(engine.notice_count, 0)
        self.assertIsNone(engine._grant)
        self.assertEqual(engine._next_invite_call, 0)

        # Next final-text turn on the same engine is still eligible.
        final_msgs = self._final_text_msgs(msgs)
        proj = [dict(m) for m in final_msgs]
        out2 = engine._maybe_stage_fold_notice(final_msgs, proj)
        self.assertTrue(self._has_notice(out2))
        self.assertEqual(engine.notice_count, 1)
        self.assertIsNotNone(engine._grant)
        self.assertEqual(engine._next_invite_call, engine._call_idx + 1)

    def test_econ_emitted_on_new_user_turn_tail(self) -> None:
        """Real host flow: next request starts with the new user message tail."""
        engine, msgs = self._session()
        turn_msgs = [*self._final_text_msgs(msgs), {"role": "user", "content": "next task"}]
        proj = [dict(m) for m in turn_msgs]
        out = engine._maybe_stage_fold_notice(turn_msgs, proj)
        self.assertTrue(self._has_notice(out))
        self.assertEqual(out[-1]["role"], "user")
        self.assertEqual(len(out), len(proj))
        self.assertEqual(engine.notice_count, 1)
        self.assertIsNotNone(engine._grant)


if __name__ == "__main__":
    unittest.main()
