"""Regression tests for anti-ghost-directive L3 notice delivery (tool/user tail merge)."""

import json
import pathlib
import sys
import tempfile
import unittest
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
PKG_PARENT = HERE.parent / "live_compact"
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from test_live_compact import LiveCompactEngine, message_text, make_round  # noqa: E402


class AntiGhostNoticeTests(unittest.TestCase):
    def _make_engine_with_notice(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg: dict[str, Any] = {
            "enabled": True,
            "ingress_offload": False,
            "local_cut": False,
            "stage_fold": True,
            "min_fold_saving": 500,
            "fold_conservatism": 0.01,
            "fold_cooldown_calls": 1,
            "hermes_home": tmp.name,
        }
        import inspect
        sig = inspect.signature(LiveCompactEngine.__init__)
        kwargs = {}
        if "config" in sig.parameters:
            kwargs["config"] = cfg
        eng = LiveCompactEngine(**kwargs)
        eng.config.update(cfg)
        return eng

    def test_notice_attaches_to_tail_user_without_adding_messages(self):
        eng = self._make_engine_with_notice()
        msgs: list[dict[str, Any]] = [{"role": "user", "content": "第一阶段：帮我清理旧模型文件"}]
        for i in range(14):
            msgs.extend(make_round(i + 1, 6000))
        msgs.append({"role": "user", "content": "别管清理了，请帮我写个快速排序函数。"})
        # Option A: routine (econ) invitations only fire on a pure-text final-reply
        # tail, so the model's finished turn must be the last message.
        msgs.append({"role": "assistant", "content": "Done."})

        found = False
        for _ in range(20):
            proj = eng.select_context(msgs)
            self.assertIsNotNone(proj)
            assert proj is not None
            joined = "\n".join(message_text(m.get("content")) for m in proj)
            if "<live_compact_notice>" in joined:
                found = True
                # Never adds an extra standalone message row
                self.assertEqual(len(proj), len(msgs))
                self.assertEqual(proj[-1]["role"], "assistant")
                self.assertTrue(proj[-1]["content"].startswith("Done."))
                self.assertIn("<live_compact_notice>", proj[-1]["content"])
                self.assertIn("not a user message", proj[-1]["content"])
                # The assistant tail dict must NOT be mutated in place either
                self.assertEqual(msgs[-1]["content"], "Done.")
                break
        self.assertTrue(found, "expected notice to be emitted for worthwhile obsolete spans")

    def test_notice_attaches_to_tool_tail(self):
        eng = self._make_engine_with_notice()
        msgs: list[dict[str, Any]] = [{"role": "user", "content": "帮我跑命令"}]
        for i in range(16):
            msgs.extend(make_round(i + 1, 6000))
        proj = eng.select_context(msgs)
        self.assertIsNotNone(proj)
        assert proj is not None
        joined = "\n".join(message_text(m.get("content")) for m in proj)
        if "<live_compact_notice>" in joined:
            self.assertEqual(len(proj), len(msgs))
            self.assertEqual(proj[-1]["role"], "tool")
            self.assertIn("<live_compact_notice>", proj[-1]["content"])

    def test_notice_skipped_when_tail_is_assistant(self):
        proj = [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
        ]
        out = LiveCompactEngine._attach_notice_to_tail(proj, "<live_compact_notice>test</live_compact_notice>")
        self.assertEqual(out, proj)
        self.assertNotIn("<live_compact_notice>", json.dumps(out))

    def test_notice_strips_stale_api_content_sidecar(self):
        proj = [
            {"role": "user", "content": "real user text", "api_content": "stale sidecar"},
        ]
        out = LiveCompactEngine._attach_notice_to_tail(proj, "<live_compact_notice>meta</live_compact_notice>")
        self.assertEqual(len(out), 1)
        self.assertNotIn("api_content", out[-1])
        self.assertIn("real user text", out[-1]["content"])
        self.assertIn("<live_compact_notice>", out[-1]["content"])

    def test_plugin_register_includes_system_prompt_section(self):
        repo_root = HERE.parent
        sys.path.insert(0, str(repo_root))
        try:
            import live_compact  # type: ignore
            captured: dict[str, Any] = {}

            class FakeCtx:
                def register_context_engine(self, eng):
                    captured["engine"] = eng

                def register_system_prompt_section(self, id, content, **kw):
                    captured["section_id"] = id
                    captured["section"] = content

            live_compact.register(FakeCtx())
            self.assertIn("engine", captured)
            self.assertEqual(captured.get("section_id"), "live_compact")
            self.assertIn("not new user requests", captured["section"])
            self.assertIn("Continue the user's latest task", captured["section"])
        finally:
            sys.path.remove(str(repo_root))


if __name__ == "__main__":
    unittest.main(verbosity=2)
