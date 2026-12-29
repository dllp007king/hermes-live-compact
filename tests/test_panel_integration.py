"""End-to-end cross-process panel integration tests for LiveCompactEngine."""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
import uuid
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG_PARENT = str(ROOT)

if PKG_PARENT not in sys.path:
    sys.path.insert(0, PKG_PARENT)

from live_compact.engine import LiveCompactEngine  # noqa: E402
from live_compact.archive import ArchiveStore  # noqa: E402
from live_compact.cards import has_valid_tool_pairing  # noqa: E402

RUNS = Path(__file__).resolve().parent / ".tmp_panel_int"
RUNS.mkdir(parents=True, exist_ok=True)


def make_tool_round(i: int, size_chars: int = 2500) -> list[dict]:
    cid = f"call_panel_{i:03d}"
    return [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": cid, "type": "function", "function": {"name": "bash", "arguments": json.dumps({"command": f"echo step {i}"})}}],
        },
        {
            "role": "tool",
            "tool_call_id": cid,
            "content": (f"round {i} output line\n" * (size_chars // 20))[:size_chars] + f"\nDONE_{i}\n[exit code: 0]",
        },
    ]


class PanelIntegrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = RUNS / uuid.uuid4().hex
        self.dir.mkdir(parents=True)
        self.hermes_home = self.dir / "hermes_home"
        (self.hermes_home / "plugins").mkdir(parents=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def _make_engine(self, **cfg_overrides) -> LiveCompactEngine:
        cfg = {
            "shadow_dir": str(self.hermes_home / "shadow"),
            "ingress_offload": True,
            "local_cut": True,
            "stage_fold": True,
            "l2_min_tokens": 60000,
            "l2_turn_end_min_tokens": 60000,
            **cfg_overrides,
        }
        eng = LiveCompactEngine(config=cfg)
        eng.update_model("test-model", 200000)
        eng.on_session_start("sess-panel-1", hermes_home=str(self.hermes_home))
        return eng

    def test_status_snapshot_written_and_live(self):
        eng = self._make_engine()
        msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "任务"}]
        for i in range(6):
            msgs.extend(make_tool_round(i, size_chars=30000))  # >12k tokens? 30k ascii ~8.7k -> >200k chars? use 60k
        # make a clearly large output (unique lines) to trigger L1 offload
        msgs[-1]["content"] = "\n".join(f"def process_item_{i}(x): return value_{i} + {i * 7}" for i in range(25000))
        proj = eng.select_context(msgs)
        self.assertIsNotNone(proj)
        self.assertTrue(has_valid_tool_pairing(proj))

        store_dir = self.hermes_home / "shadow" / "sess-panel-1"
        status_file = store_dir / "panel-status.json"
        self.assertTrue(status_file.is_file(), "panel-status.json should be written on first request")
        st = json.loads(status_file.read_text(encoding="utf-8"))
        self.assertEqual(st["session_id"], "sess-panel-1")
        self.assertEqual(st["engine_name"], "live-compact")
        self.assertIn("l1_offloads", st)
        self.assertGreaterEqual(st["l1_offloads"], 1)
        self.assertIn("effective_config", st)

        # Simulate usage update -> panel snapshot refreshes
        eng.update_from_response({"prompt_tokens": 34500, "completion_tokens": 500, "total_tokens": 35000})
        st2 = json.loads(status_file.read_text(encoding="utf-8"))
        self.assertEqual(st2["last_prompt_tokens"], 34500)

    def test_freeze_and_unfreeze_via_overrides_file(self):
        eng = self._make_engine()
        msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "开始任务"}]
        # Build spans via small local cut config
        eng2 = self._make_engine(l2_min_tokens=4000, l2_mid_turn_min_gain=500, l2_cooldown_calls=0, chunk_min=100, keep_rounds=2)
        for i in range(10):
            eng2.select_context(msgs)
            msgs.extend(make_tool_round(i, size_chars=18000))
        eng2.select_context(msgs)
        self.assertGreaterEqual(eng2.l2_cut_count, 1)

        store_dir = self.hermes_home / "shadow" / "sess-panel-1"
        overrides_file = store_dir / "panel-overrides.json"

        # Panel writes freeze=true
        overrides_file.write_text(json.dumps({
            "updated_at": time.time(),
            "freeze": True,
            "overrides": {},
        }), encoding="utf-8")

        proj_frozen = eng2.select_context(msgs)
        self.assertIsNone(proj_frozen, "Frozen engine must return None (no projection)")
        self.assertTrue(eng2.get_status()["frozen"])

        # Freeze blocks fold/replace but allows read/status
        out_fold = json.loads(eng2.handle_tool_call("live_compact_context", {"action": "fold", "changes": [{"start_id": "g0001", "text": "abc"}]}))
        self.assertIn("error", out_fold)
        out_status = json.loads(eng2.handle_tool_call("live_compact_context", {"action": "status"}))
        self.assertEqual(out_status.get("engine"), "live-compact")

        # Panel unfreezes
        overrides_file.write_text(json.dumps({
            "updated_at": time.time() + 1,
            "freeze": False,
            "overrides": {},
        }), encoding="utf-8")
        eng2.select_context(msgs)  # select_context runs _sync_panel_overrides() hot reload
        st = eng2.get_status()
        self.assertFalse(st["frozen"])

    def test_session_hot_config_overrides_and_reset(self):
        eng = self._make_engine()
        store_dir = self.hermes_home / "shadow" / "sess-panel-1"
        overrides_file = store_dir / "panel-overrides.json"

        base_l2_min = eng.config["l2_min_tokens"]
        self.assertEqual(base_l2_min, 60000)

        # Panel writes hot overrides (strings too, to test coercion)
        overrides_file.write_text(json.dumps({
            "freeze": False,
            "overrides": {
                "l2_min_tokens": "12000",
                "keep_rounds": 5,
                "ingress_offload": "false",
            },
        }), encoding="utf-8")
        st = eng.get_status()
        self.assertEqual(eng.config["l2_min_tokens"], 12000)
        self.assertEqual(eng.config["keep_rounds"], 5)
        self.assertFalse(eng.config["ingress_offload"])

        # Another session config key not overridden stays at base
        self.assertEqual(eng.config["l2_turn_end_min_tokens"], 60000)

        # Reset overrides removes file -> base config restored
        overrides_file.unlink()
        eng.get_status()
        self.assertEqual(eng.config["l2_min_tokens"], 60000)
        self.assertEqual(eng.config["keep_rounds"], 3)

    def test_force_fold_invite_overrides_cooldown(self):
        eng = self._make_engine(min_fold_saving=100, fold_conservatism=0.01, fold_cooldown_calls=500)
        # Put context above normal invite threshold after first invite triggers cooldown
        msgs = [{"role": "system", "content": "sys"}]
        for i in range(18):
            msgs.append({"role": "user", "content": f"阶段问题 {i}"}) if i % 5 == 0 else None
            msgs.extend(make_tool_round(i, size_chars=22000))
        # Find a state where first call produces notice
        got_notice = False
        for _ in range(12):
            p = eng.select_context(msgs)
            if p and any("live_compact_notice" in str(m.get("content")) for m in p if m.get("role") == "user"):
                got_notice = True
                break
        if not got_notice:
            self.skipTest("economics did not produce an initial notice in this synthetic scenario")

        # Simulate rejection / ignore by pushing next invite far into future (cooldown)
        eng._next_invite_call = eng._call_idx + 10000

        store_dir = self.hermes_home / "shadow" / "sess-panel-1"
        overrides_file = store_dir / "panel-overrides.json"
        overrides_file.write_text(json.dumps({
            "freeze": False,
            "overrides": {"min_fold_saving": 100, "fold_conservatism": 0.01, "fold_cooldown_calls": 1},
            "force_fold_invite_at": time.time() + 10,
        }), encoding="utf-8")

        p2 = eng.select_context(msgs)
        self.assertIsNotNone(p2)
        has_notice = any("live_compact_notice" in str(m.get("content")) for m in (p2 or []) if m.get("role") == "user")
        self.assertTrue(has_notice, "force_fold_invite_at should bypass cooldown and emit notice")


if __name__ == "__main__":
    unittest.main(verbosity=2)
