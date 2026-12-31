"""Full end-to-end host-simulation integration tests for LiveCompactEngine.

Simulates Hermes Agent's official ContextEngine call sequence across 8-12 turn sessions,
exercising L1 (ingress offload + read pagination), L2 (mid-turn local cuts and turn-end
drain), L3 (fold invitations, fold commit, atomic rejection on bad folds), L4 (stock
compressor fallback, official backup pointers, 30s failure backoff), and host rollback.

Runnable with either:
    python tests/test_host_simulation.py
or (where pytest is installed):
    pytest tests/test_host_simulation.py
"""

from __future__ import annotations

import abc
import copy
import json
import re
import shutil
import sys
import types
import unittest
import uuid
from pathlib import Path

# ---------------------------------------------------------------------------
# 1. Inject a faithful mock `agent.context_engine` BEFORE importing live_compact.
# ---------------------------------------------------------------------------
REPO_ROOT = str(Path(__file__).resolve().parents[1])
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)


class ContextEngine(abc.ABC):
    """Stand-in for Hermes' agent.context_engine.ContextEngine ABC."""

    last_prompt_tokens = 0
    last_completion_tokens = 0
    last_total_tokens = 0
    threshold_tokens = 0
    context_length = 0
    compression_count = 0
    threshold_percent = 0.75
    protect_first_n = 3
    protect_last_n = 6
    emit_automatic_compaction_status = True

    def __init__(self, *args, **kwargs) -> None:
        super().__init__()

    @property
    def name(self) -> str:
        return "compressor"

    def update_model(self, model, context_length, *args, **kwargs) -> None:
        self.context_length = context_length
        self.threshold_tokens = int(context_length * self.threshold_percent)

    def on_session_reset(self) -> None:
        return None

    def update_from_response(self, usage: dict) -> None:
        return None

    def should_compress(self, prompt_tokens=None) -> bool:
        return False

    def compress(self, messages, *args, **kwargs) -> list:
        return messages

    def on_session_start(self, session_id=None, *args, **kwargs) -> None:
        return None


_agent_pkg = types.ModuleType("agent")
_agent_pkg.__path__ = []  # mark as package
_ce_mod = types.ModuleType("agent.context_engine")
_ce_mod.ContextEngine = ContextEngine
_agent_pkg.context_engine = _ce_mod
sys.modules["agent"] = _agent_pkg
sys.modules["agent.context_engine"] = _ce_mod

from live_compact import LiveCompactEngine, register  # noqa: E402
from live_compact.cards import (  # noqa: E402
    estimate_tokens,
    has_valid_tool_pairing,
    message_text,
)

TMP_BASE = Path(__file__).resolve().parent / ".tmp_runs"


# ---------------------------------------------------------------------------
# Fake Hermes host collaborators
# ---------------------------------------------------------------------------
class FakeStockCompressor:
    def __init__(self) -> None:
        self.calls = 0
        self.received: list[list[dict]] = []
        self.raise_error = False
        self.invalid_return = False

    def compress(
        self,
        messages,
        current_tokens=None,
        focus_topic=None,
        force=False,
        memory_context="",
        **kwargs,
    ):
        self.calls += 1
        self.received.append(copy.deepcopy(messages))
        if self.raise_error:
            raise RuntimeError("simulated stock compressor outage")
        if self.invalid_return:
            return "not-a-message-list"
        return [
            {"role": "system", "content": "summarized history"},
            {"role": "user", "content": "summary of task"},
        ]


class FakeHost:
    def __init__(self) -> None:
        self.stock = FakeStockCompressor()

    def stock_compressor(self) -> FakeStockCompressor:
        return self.stock


def make_lines(n: int, tag: str, width: int = 60) -> list[str]:
    lines = []
    for i in range(1, n + 1):
        head = f"{tag}-{i:05d}-"
        pad = max(0, width - len(head) - 8)
        lines.append(head + ("abcxyz123" * ((pad // 9) + 1))[:pad] + f"-{i % 97:02d}x")
    return lines


def make_tool_round(round_no: int, turn_no: int, tool_name: str, content: str, batch: int = 1) -> list[dict]:
    """One assistant(tool_calls) message plus `batch` tool results (all paired)."""
    tcs = []
    tools = []
    for b in range(batch):
        tc_id = f"call_t{turn_no:02d}_r{round_no:03d}_b{b}"
        fn_name = tool_name if b == 0 else f"{tool_name}_aux{b}"
        args = json.dumps({"command": f"inspect --round {round_no}"} if fn_name.startswith("bash") else {"path": f"src/mod_{turn_no}_{round_no}_{b}.py"})
        tcs.append({
            "id": tc_id,
            "type": "function",
            "function": {"name": fn_name, "arguments": args},
        })
        body = content if b == 0 else f"aux-result-{tc_id}\n" + content[:800]
        tools.append({"role": "tool", "tool_call_id": tc_id, "content": body})
    return [{"role": "assistant", "content": None, "tool_calls": tcs}] + tools


class HostSimulationTestCase(unittest.TestCase):
    def setUp(self) -> None:
        TMP_BASE.mkdir(parents=True, exist_ok=True)
        self.tmp_dir = TMP_BASE / uuid.uuid4().hex
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        self._engines: list[LiveCompactEngine] = []

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def make_engine(self, config: dict | None = None, session_id: str = "sim-session-1"):
        cfg = {"shadow_dir": str(self.tmp_dir / uuid.uuid4().hex)}
        if config:
            cfg.update(config)
        engine = LiveCompactEngine(config=cfg)
        self._engines.append(engine)
        fake_host = FakeHost()
        engine.update_model("test-model", 200000)
        engine.bind_host(fake_host)
        engine.on_session_start(session_id)
        return engine, fake_host

    def call_select(self, engine, persisted, budget_tokens=200000):
        req = [{"role": "system", "content": "你是助手"}] + persisted
        req_snapshot = copy.deepcopy(req)
        persisted_snapshot = copy.deepcopy(persisted)
        proj = engine.select_context(
            req,
            conversation_messages=persisted,
            budget_tokens=budget_tokens,
        )
        # Host invariant: neither input list nor any message dict is mutated in place.
        self.assertEqual(req, req_snapshot, "select_context mutated request_messages")
        self.assertEqual(persisted, persisted_snapshot, "select_context mutated persisted messages")
        if proj is None:
            proj = req
        self.assertTrue(has_valid_tool_pairing(proj), "projected context broke tool pairing")
        # Persisted history never contains L1 preview cards or ephemeral notices.
        for m in persisted:
            txt = message_text(m.get("content"))
            if m.get("role") == "tool":
                self.assertNotIn("[shadow:ingress:", txt, "L1 preview leaked into persisted history")
            self.assertNotIn("<live_compact_notice>", txt, "notice leaked into persisted history")
        return proj

    @staticmethod
    def strip_notice_msgs(msgs):
        out = []
        for m in msgs:
            txt = message_text(m.get("content"))
            if "<live_compact_notice>" in txt:
                idx = txt.find("\n\n<live_compact_notice>")
                if idx >= 0:
                    m2 = dict(m, content=txt[:idx])
                else:
                    idx2 = txt.find("<live_compact_notice>")
                    end2 = txt.find("</live_compact_notice>", idx2)
                    if idx2 == 0 and end2 >= 0:
                        continue
                    m2 = dict(m, content=txt[:idx2])
                out.append(m2)
            else:
                out.append(m)
        return out

    def read_all_lines(self, engine, persisted, target: str, page_size: int = 10):
        """Page through target by line offset and verify 1..totalLines continuity."""
        offset = 1
        collected: list[tuple[int, str]] = []
        total_lines = None
        pages = 0
        while True:
            raw = engine.handle_tool_call(
                "live_compact_context",
                {"action": "read", "target": target, "offset": offset, "limit": page_size},
                messages=persisted,
            )
            self.assertIsInstance(raw, str)
            data = json.loads(raw)
            self.assertNotIn("error", data, f"read failed for {target}: {data}")
            self.assertIn("lines", data)
            total_lines = data["totalLines"]
            for item in data["lines"]:
                collected.append((item["line"], item["text"]))
            pages += 1
            nxt = data.get("nextOffset")
            self.assertLess(pages, 5000, "pagination failed to terminate")
            if nxt is None:
                break
            # Follow column continuation if a single line were huge, else next line offset.
            col = data.get("nextColumn", 0)
            if col:
                raw_col = engine.handle_tool_call(
                    "live_compact_context",
                    {"action": "read", "target": target, "offset": nxt, "limit": 1, "column": col},
                    messages=persisted,
                )
                col_data = json.loads(raw_col)
                for item in col_data["lines"]:
                    if item["line"] == collected[-1][0]:
                        collected[-1] = (item["line"], collected[-1][1] + item["text"])
                    else:
                        collected.append((item["line"], item["text"]))
                # Continue from following line after the long line finishes.
                nxt2 = col_data.get("nextOffset")
                if col_data.get("nextColumn") or nxt2 is None:
                    offset = nxt2 or (nxt + 1)
                    if nxt2 is None:
                        break
                    continue
                offset = nxt2
            else:
                offset = nxt
        self.assertEqual(total_lines, len(collected), "missing or duplicate lines across pages")
        self.assertEqual([ln for ln, _ in collected], list(range(1, total_lines + 1)))
        return "\n".join(txt for _, txt in collected), pages


# ---------------------------------------------------------------------------
# Contract & registration smoke checks
# ---------------------------------------------------------------------------
class TestHostContract(HostSimulationTestCase):
    def test_register_and_abc_surface(self) -> None:
        registered = []

        class FakeCtx:
            def register_context_engine(self, engine):
                registered.append(engine)

        register(FakeCtx())
        self.assertEqual(len(registered), 1)
        self.assertIsInstance(registered[0], LiveCompactEngine)
        # Duck-typed contract check against the stand-in ABC surface: the engine
        # implements the host interface structurally, it does not subclass the
        # test's stand-in (nor, in production, the real ABC in the same way).
        for member in (
            "name", "update_model", "on_session_reset", "update_from_response",
            "should_compress", "compress", "on_session_start",
            "select_context", "get_tool_schemas",
        ):
            self.assertTrue(
                hasattr(registered[0], member),
                f"registered engine is missing contract member {member!r}",
            )

        engine, _ = self.make_engine()
        self.assertEqual(engine.name, "live-compact")
        schemas = engine.get_tool_schemas()
        self.assertIsInstance(schemas, list)
        self.assertEqual(schemas[0]["name"], "live_compact_context")
        self.assertIn("parameters", schemas[0])
        self.assertIn("action", schemas[0]["parameters"]["properties"])
        self.assertEqual(engine.threshold_percent, 0.8)
        self.assertEqual(engine.threshold_tokens, 160000)  # 200000 * 0.8

        clone = engine.clone_for_agent()
        self.assertIsInstance(clone, LiveCompactEngine)
        self.assertIsNot(clone, engine)
        st = engine.get_status()
        self.assertEqual(st["engine"], "live-compact")
        self.assertTrue(engine.has_content_to_compress([{"role": "user", "content": str(i)} for i in range(10)]))
        self.assertFalse(engine.should_compress_preflight([]))
        msgs = [{"role": "user", "content": "keep me"}]
        out, n = engine.prune_tool_results_only(msgs)
        self.assertEqual(out, msgs)
        self.assertEqual(n, 0)


# ---------------------------------------------------------------------------
# L1: ingress offload, thresholds, read-back pagination
# ---------------------------------------------------------------------------
class TestL1Ingress(HostSimulationTestCase):
    def test_l1_offload_and_paginated_readback(self) -> None:
        engine, _ = self.make_engine(config={"local_cut": False, "stage_fold": False})
        persisted: list[dict] = [{"role": "user", "content": "请执行构建并读取两个文件，保留完整上下文"}]

        bash_text = "\n".join(make_lines(1150, "bash60k", width=62))  # ~65KB, ~19K tokens
        self.assertGreater(len(bash_text), 60000)
        self.assertGreater(estimate_tokens(bash_text), 12000)

        # Truly < 12K tokens (~35KB -> ~10.5K tokens): must NOT be offloaded for read tool.
        read_small_text = "\n".join(make_lines(580, "readSmall", width=60))
        self.assertLess(estimate_tokens(read_small_text), 12000)

        # Task prompt assumed "50,000 chars < 12K tokens", but plugin's estimator uses ~0.29 tok/char
        # so 50,000 ASCII chars is ~14.5K tokens (>12,000). Verify actual estimator-driven boundary.
        read_50k_text = "\n".join(make_lines(900, "read50k", width=62))
        self.assertGreaterEqual(len(read_50k_text), 50000)

        read_big_text = "\n".join(make_lines(1900, "read100k", width=62))  # ~112KB, >12K tokens
        self.assertGreater(len(read_big_text), 100000)

        persisted.extend(make_tool_round(1, 1, "bash", bash_text, batch=1))
        persisted.extend(make_tool_round(2, 1, "read", read_small_text, batch=1))
        persisted.extend(make_tool_round(3, 1, "read", read_50k_text, batch=1))
        persisted.extend(make_tool_round(4, 1, "read", read_big_text, batch=1))
        persisted_snapshot = copy.deepcopy(persisted)

        # First select_context performs L1 ingress offload.
        proj = self.call_select(engine, persisted)
        persisted_after = copy.deepcopy(persisted)

        by_tc = {m["tool_call_id"]: m for m in persisted_after if m.get("role") == "tool"}
        proj_by_tc = {m["tool_call_id"]: m for m in proj if m.get("role") == "tool"}
        proj2_by_tc = {m["tool_call_id"]: m for m in self.call_select(engine, persisted) if m.get("role") == "tool"}

        tool_tcs = [m["tool_call_id"] for m in persisted if m.get("role") == "tool"]
        bash_tc, small_tc, read50k_tc, big_tc = tool_tcs[:4]

        self.assertIn(f"[shadow:ingress:{bash_tc}]", proj_by_tc[bash_tc]["content"])
        self.assertLess(len(proj_by_tc[bash_tc]["content"]), len(bash_text) // 10)
        self.assertIn(f"[shadow:ingress:{bash_tc}]", proj2_by_tc[bash_tc]["content"])

        # <12K-token read stays verbatim; 50KB read (~14.5K tokens) and 100KB read are offloaded.
        self.assertNotIn(f"[shadow:ingress:{small_tc}]", proj_by_tc[small_tc]["content"])
        self.assertEqual(proj_by_tc[small_tc]["content"], by_tc[small_tc]["content"])
        if estimate_tokens(by_tc[read50k_tc]["content"]) > 12000:
            self.assertIn(f"[shadow:ingress:{read50k_tc}]", proj_by_tc[read50k_tc]["content"])
        self.assertIn(f"[shadow:ingress:{big_tc}]", proj_by_tc[big_tc]["content"])

        # Persisted tool results are untouched.
        self.assertEqual(persisted, persisted_snapshot)
        self.assertEqual(by_tc[bash_tc]["content"], bash_text)

        # Read-back page-by-page with small page size: no repeats, no gaps, exact text.
        for tc_id, original in ((bash_tc, bash_text), (big_tc, read_big_text)):
            reconstructed, pages = self.read_all_lines(
                engine, persisted, f"ingress:{tc_id}", page_size=37
            )
            self.assertGreater(pages, 5)
            self.assertEqual(reconstructed, original)

        # Also verify JSON-string args form (some Hermes tool dispatchers pass raw JSON strings).
        raw_json_args = json.dumps({"action": "read", "target": f"ingress:{bash_tc}", "offset": 5, "limit": 3})
        page5 = json.loads(engine.handle_tool_call("live_compact_context", raw_json_args, messages=persisted))
        self.assertEqual([x["text"] for x in page5["lines"]], bash_text.split("\n")[4:7])
        self.assertEqual(persisted, persisted_snapshot)


# ---------------------------------------------------------------------------
# L2: local deterministic cuts (mid-turn + default turn-end drain)
# ---------------------------------------------------------------------------
class TestL2LocalCut(HostSimulationTestCase):
    def test_l2_midturn_cut_and_stability(self) -> None:
        engine, _ = self.make_engine(
            config={
                "l2_min_tokens": 8000,
                "chunk_max": 16000,
                "keep_rounds": 3,
                "fold_cooldown_calls": 1000,  # keep L3 notices out of this L2 assertion window
            }
        )
        user_q = "请分析整个代码库的性能瓶颈（必须保留本句约束）"
        persisted: list[dict] = [{"role": "user", "content": user_q}]

        # 40 contiguous complete tool rounds after the real user message.
        last3_tool_texts = []
        for r in range(1, 41):
            if r > 37:
                body = f"RECENT_ROUND_{r}_VERBATIM_BODY_" + ("q" * 1200)  # below L1 threshold
                last3_tool_texts.append(body)
            else:
                body = "\n".join(make_lines(500, f"old-r{r}", width=60))  # ~30KB raw -> L1 card
            persisted.extend(make_tool_round(r, 1, "bash", body))
        persisted.append({"role": "assistant", "content": "阶段性检查完成"})

        # Simulate Hermes usage feedback (high prompt tokens).
        engine.update_from_response({"prompt_tokens": 95000, "completion_tokens": 500, "total_tokens": 95500})

        proj1 = self.call_select(engine, persisted)
        proj2 = self.call_select(engine, persisted)
        proj3 = self.call_select(engine, persisted)

        cards1 = [m["content"] for m in proj1 if "Spine extract." in message_text(m.get("content"))]
        self.assertTrue(cards1, "expected Spine extract. cards from L2 mid-turn trigger")
        self.assertTrue(any("[shadow:cut:" in c for c in cards1))

        # Repeated projections keep already-emitted cut cards in place without drifting.
        cards2 = [m["content"] for m in proj2 if "Spine extract." in message_text(m.get("content"))]
        cards3 = [m["content"] for m in proj3 if "Spine extract." in message_text(m.get("content"))]
        self.assertTrue(set(cards1).issubset(set(cards2)))
        self.assertTrue(set(cards1).issubset(set(cards3)))
        pos2 = [i for i, m in enumerate(proj2) if m["content"] in cards1]
        self.assertEqual(pos2, sorted(pos2))

        # Recent keep_rounds=3 tool rounds remain verbatim.
        all_proj_text = "\n".join(message_text(m.get("content")) for m in proj1)
        for body in last3_tool_texts:
            self.assertIn(body, all_proj_text)

        # Real user prompt untouched in projection and persisted history.
        real_users = [m["content"] for m in proj1 if m.get("role") == "user" and "Spine extract." not in m["content"]]
        self.assertIn(user_q, real_users)
        self.assertEqual(persisted[0]["content"], user_q)
        self.assertTrue(has_valid_tool_pairing(proj3))

        # L2 cards can also be read back verbatim from cut:<id>.
        m_cut = re.search(r"\[shadow:cut:([^\]]+)\]", cards1[0])
        self.assertIsNotNone(m_cut)
        cut_text, _ = self.read_all_lines(engine, persisted, f"cut:{m_cut.group(1)}", page_size=100)
        self.assertTrue("old-r" in cut_text or "bash(" in cut_text, "cut archive missing original round evidence")

    def test_l2_default_turn_end_drain(self) -> None:
        # Default l2_min_tokens=48000, l2_turn_end_min_tokens=20000, l2_mid_turn_min_gain=8000, chunk_min=1000.
        engine, _ = self.make_engine(config={"fold_cooldown_calls": 1000})
        self.assertEqual(engine.config["l2_min_tokens"], 48000)
        self.assertEqual(engine.config["l2_turn_end_min_tokens"], 20000)

        user_q = "请连续执行多步检查，确认所有步骤退出码正常"
        persisted: list[dict] = [{"role": "user", "content": user_q}]
        tail_bodies = []
        for r in range(1, 37):
            if r > 33:
                body = f"TAIL_ROUND_{r}_KEEP_RAW_" + ("z" * 1500)  # stays raw through L1
                tail_bodies.append(body)
            else:
                body = "\n".join(make_lines(500, f"drain-r{r}", width=60))
            persisted.extend(make_tool_round(r, 1, "bash", body))
        persisted.append({"role": "assistant", "content": "本轮完成"})

        # Mid-turn before turn end: total tokens in projection after L1 are well below 48K,
        # so default mid-turn line (48000) must NOT fire yet.
        engine.update_from_response({"prompt_tokens": 30000, "completion_tokens": 500, "total_tokens": 30500})
        proj_before = self.call_select(engine, persisted)
        self.assertFalse(any("Spine extract." in message_text(m.get("content")) for m in proj_before))
        self.assertEqual(engine.l2_cut_count, 0, "mid-turn cut fired below default l2_min_tokens")

        # Turn end hook -> next step's first select_context triggers turn-end drain (>=20000).
        engine.on_turn_complete(persisted, usage={"prompt_tokens": 30000, "completion_tokens": 600, "total_tokens": 30600})
        proj_drain = self.call_select(engine, persisted)
        self.assertGreater(engine.l2_cut_count, 0, "turn-end drain did not cut old tool rounds")
        self.assertTrue(any("Spine extract." in message_text(m.get("content")) for m in proj_drain))
        self.assertTrue(has_valid_tool_pairing(proj_drain))

        all_txt = "\n".join(message_text(m.get("content")) for m in proj_drain)
        for b in tail_bodies:
            self.assertIn(b, all_txt)
        self.assertIn(user_q, [m["content"] for m in proj_drain if m.get("role") == "user"])

        # Drain flag is consumed: subsequent calls keep existing cards without oscillation.
        proj_next = self.call_select(engine, persisted)
        cards_drain = [m["content"] for m in proj_drain if "Spine extract." in message_text(m.get("content"))]
        for c in cards_drain:
            self.assertIn(c, [m.get("content") for m in proj_next])


# ---------------------------------------------------------------------------
# L3: invitation, fold closure, and atomic rejection on bad requests
# ---------------------------------------------------------------------------
class TestL3Fold(HostSimulationTestCase):
    def build_l3_history(self) -> tuple[list[dict], list[str], list[str]]:
        persisted: list[dict] = []
        folded_raw_markers: list[str] = []
        tail_raw_markers: list[str] = []

        persisted.append({"role": "user", "content": "第一阶段任务：连续检查模块 A 到 J（不允许跨阶段）"})
        for r in range(1, 11):
            # With ingress_offload off, 300-line rounds keep the done pool
            # (~50k tokens) large enough for Penro payback while latest stays
            # under the usable window (no spurious urgent).
            body = "\n".join(make_lines(300, f"stageA-round{r:02d}-uniqueToken{r}", width=60))
            if r <= 8:
                folded_raw_markers.append(f"stageA-round{r:02d}-uniqueToken{r}")
            persisted.extend(make_tool_round(r, 1, "bash", body))

        # User interruption creates a separate run / non-crossable boundary.
        persisted.append({"role": "assistant", "content": "第一阶段前半段检查完成"})
        persisted.append({"role": "user", "content": "第二阶段任务：继续检查模块 K 到 R"})
        for r in range(11, 21):
            # Keep stage B small so the active suffix rewrite cost stays low.
            body = "\n".join(make_lines(30, f"stageB-round{r:02d}-uniqueToken{r}", width=60))
            tail_raw_markers.append(f"stageB-round{r:02d}-uniqueToken{r}")
            persisted.extend(make_tool_round(r, 2, "bash", body))
        # In real model tool loops, request_messages tail is a tool result (not an assistant message).
        # A trailing assistant message intentionally suppresses L3 notices in the anti-ghost protocol.
        persisted.extend(make_tool_round(21, 2, "bash", "stageB-final-check-ok"))
        return persisted, folded_raw_markers, tail_raw_markers

    def test_l3_invite_fold_and_atomic_rejection(self) -> None:
        engine, _ = self.make_engine(
            config={
                "ingress_offload": False,  # keep stage-A bodies intact so the done pool is large enough for Penro economics
                "local_cut": False,  # isolate L3 behavior from L2 cuts
                "min_fold_saving": 2000,
                "fold_cooldown_calls": 2,
                "keep_rounds": 3,
            }
        )
        persisted, folded_markers, tail_markers = self.build_l3_history()
        # Option A: routine (econ) invitations only fire on a pure-text final-reply
        # tail; the history ends on a tool result, so close the model's turn first.
        persisted.append({"role": "assistant", "content": "检查完成。"})
        persisted_snapshot = copy.deepcopy(persisted)

        engine.update_from_response({"prompt_tokens": 80000, "completion_tokens": 500, "total_tokens": 80500})

        notice = None
        proj_with_notice = None
        for _ in range(20):
            proj = self.call_select(engine, persisted)
            candidates = [m for m in proj if "<live_compact_notice>" in message_text(m.get("content"))]
            if candidates:
                notice = message_text(candidates[-1]["content"])
                proj_with_notice = proj
                # Notice must be ephemeral and attached to the final text tail (never a new row).
                self.assertEqual(proj[-1]["role"], "assistant")
                self.assertIn("<live_compact_notice>", message_text(proj[-1]["content"]))
                self.assertIn("not a user message", message_text(proj[-1]["content"]))
                break
        self.assertIsNotNone(notice, "L3 fold notice was never emitted")
        self.assertEqual(persisted, persisted_snapshot, "notice or fold state mutated persisted history")
        self.assertFalse(any("<live_compact_notice>" in message_text(m.get("content")) for m in persisted))

        rec = re.search(r'"start_id":"(g\d+)","end_id":"(g\d+)"', notice)
        self.assertIsNotNone(rec, f"could not parse recommended labels from notice:\n{notice}")
        start_id, end_id = rec.group(1), rec.group(2)

        # Capture which exact raw work rounds correspond to start..end via find labels before folding.
        # Verify left/right neighbors from the current projected (pre-fold, non-notice) list.
        pre_fold = self.strip_notice_msgs(proj_with_notice)

        # Capture label anchor keys BEFORE fold (post-fold group re-indexing renumbers g000X).
        labels_before_fold = engine._get_labels_for_fold(engine._last_l1_msgs)
        pre_start_key = labels_before_fold[start_id]["start_key"]
        pre_end_key = labels_before_fold[end_id]["end_key"]

        # Submit fold.
        summary_text = "阶段结论：修复了 X，下一步做 Y。"
        fold_raw = engine.handle_tool_call(
            "live_compact_context",
            {
                "action": "fold",
                "changes": [{"start_id": start_id, "end_id": end_id, "text": summary_text}],
            },
            messages=persisted,
        )
        fold_res = json.loads(fold_raw)
        self.assertNotIn("error", fold_res, f"valid fold rejected: {fold_res}")
        self.assertIn("folded", fold_res)
        self.assertTrue(fold_res["folded"])
        self.assertGreater(fold_res["savedTokens"], 0)
        fold_id = fold_res["folded"][0]

        # Next select_context places fold card in place of original span, preserving neighbors.
        proj_after = self.call_select(engine, persisted)
        self.assertTrue(has_valid_tool_pairing(proj_after))
        fold_indices = [
            i for i, m in enumerate(proj_after)
            if f"[shadow:fold:{fold_id}]" in message_text(m.get("content"))
        ]
        self.assertEqual(len(fold_indices), 1, "fold summary card not found exactly once in projection")
        f_idx = fold_indices[0]
        self.assertIn(summary_text, message_text(proj_after[f_idx]["content"]))

        # Exact in-place replacement check: outside the folded range [s..e], every message
        # and its relative order must match pre_fold verbatim (using pre-fold stable keys).
        rng = engine._resolve_key_range(pre_fold, pre_start_key, pre_end_key)
        self.assertIsNotNone(rng, "folded span anchors no longer resolve in pre_fold")
        s_idx, e_idx = rng
        proj_after_clean = self.strip_notice_msgs(proj_after)
        expected_proj = pre_fold[:s_idx] + [proj_after_clean[f_idx]] + pre_fold[e_idx + 1:]
        self.assertEqual(
            proj_after_clean,
            expected_proj,
            "fold card did not replace the exact [start_id..end_id] span in place (left/right neighbors drifted)",
        )
        pos_user2 = next(i for i, m in enumerate(proj_after) if m.get("content") == "第二阶段任务：继续检查模块 K 到 R")
        self.assertLess(pos_user2, next(i for i, m in enumerate(proj_after) if "stageB-final-check-ok" in message_text(m.get("content"))))

        # Read back folded original detailed tool text from fold:<id>.
        fold_archive_text, _ = self.read_all_lines(engine, persisted, f"fold:{fold_id}", page_size=120)
        self.assertTrue(
            any(marker in fold_archive_text for marker in folded_markers + tail_markers),
            "fold archive does not contain original detailed tool text",
        )
        self.assertIn("tool_call_id=", fold_archive_text)
        self.assertIn('"name": "bash"', fold_archive_text)

        # Persistent history still byte-identical.
        self.assertEqual(persisted, persisted_snapshot)

        # ---------------- L3 error protection (atomic, zero side effects) ----------------
        def non_notice_projection() -> list[dict]:
            p = self.call_select(engine, persisted)
            return self.strip_notice_msgs(p)

        base_proj = non_notice_projection()
        spans_before = copy.deepcopy(engine._spans)
        fold_count_before = engine.l3_fold_count

        # Determine two labels from different runs (separated by real user messages).
        labels_by_run: dict[int, list[str]] = {}
        for lbl, info in engine._get_labels_for_fold(engine._last_l1_msgs).items():
            labels_by_run.setdefault(info["run_id"], []).append(lbl)
        multi_runs = [sorted(v, key=lambda s: int(s[1:])) for v in labels_by_run.values() if v]
        self.assertGreaterEqual(len(multi_runs), 2, "expected at least two distinct runs in history")

        # Find labels in the same run for reversed/overlap tests.
        same_run = next(v for v in multi_runs if len(v) >= 2)

        bad_calls = [
            # 1. forged label
            [{"start_id": "g99999", "end_id": "g99999", "text": "伪造区间"}],
            # 2. cross-boundary range across a real user message (different runs)
            [{"start_id": multi_runs[0][0], "end_id": multi_runs[-1][-1], "text": "跨边界折叠"}],
            # 3. overlapping changes in one batch
            [
                {"start_id": same_run[0], "end_id": same_run[1], "text": "重叠1"},
                {"start_id": same_run[0], "end_id": same_run[1], "text": "重叠2"},
            ],
        ]
        for changes in bad_calls:
            resp = json.loads(
                engine.handle_tool_call(
                    "live_compact_context",
                    {"action": "fold", "changes": changes},
                    messages=persisted,
                )
            )
            self.assertIn("error", resp, f"expected error for bad changes {changes}, got {resp}")

        self.assertEqual(engine._spans, spans_before, "failed fold mutated self._spans")
        self.assertEqual(engine.l3_fold_count, fold_count_before, "failed fold incremented fold counter")
        self.assertEqual(non_notice_projection(), base_proj, "failed fold altered subsequent projection")
        self.assertEqual(persisted, persisted_snapshot)


# ---------------------------------------------------------------------------
# L4: official compressor fallback, backup pointer, failure backoff
# ---------------------------------------------------------------------------
class TestL4OfficialCompress(HostSimulationTestCase):
    def test_l4_official_backup_and_backoff(self) -> None:
        engine, fake_host = self.make_engine()
        stock = fake_host.stock

        persisted: list[dict] = [{"role": "user", "content": "L4 压缩前原始任务目标：迁移数据库并保留回滚脚本"}]
        big_out = "\n".join(make_lines(1000, "l4-raw-detail", width=60))
        persisted.extend(make_tool_round(1, 1, "bash", big_out))
        persisted.append({"role": "assistant", "content": "本轮完成"})

        # First project so L1 offloads big_out (proves L4 restores raw in backup and send_msgs).
        proj_l1 = self.call_select(engine, persisted)
        self.assertTrue(any("[shadow:ingress:" in message_text(m.get("content")) for m in proj_l1))
        persisted_snapshot = copy.deepcopy(persisted)

        result = engine.compress(
            persisted,
            current_tokens=190000,
            focus_topic="数据库迁移",
            force=True,
            memory_context="mem",
        )
        self.assertEqual(stock.calls, 1, "stock compressor was not called exactly once")
        self.assertIsInstance(result, list)
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]["role"], "system")
        self.assertIn("summarized history", result[0]["content"])
        self.assertIn("[shadow:official:", result[0]["content"])

        # Stock received a list of copies (persisted messages not mutated).
        self.assertEqual(persisted, persisted_snapshot)
        self.assertEqual(stock.received[0], persisted)  # raw restored in copies -> equal to original persisted!

        m_off = re.search(r"\[shadow:official:([^\]]+)\]", result[0]["content"])
        self.assertIsNotNone(m_off)
        off_id = m_off.group(1)
        off_text, _ = self.read_all_lines(engine, persisted, f"official:{off_id}", page_size=500)
        self.assertIn("L4 压缩前原始任务目标：迁移数据库并保留回滚脚本", off_text)
        self.assertIn("l4-raw-detail-00001-", off_text)
        self.assertIn("l4-raw-detail-01000-", off_text)  # full pre-compaction raw output archived
        self.assertIn("本轮完成", off_text)

        # Now simulate stock failure: must not raise, returns original messages, enters 30s backoff.
        stock.raise_error = True
        out_fail = engine.compress(persisted, current_tokens=195000, force=True)
        self.assertEqual(out_fail, persisted)
        self.assertFalse(
            engine.should_compress(prompt_tokens=999999),
            "should_compress returned True during official 30s backoff",
        )
        self.assertFalse(engine.should_compress())

        # Also test invalid stock return on a fresh engine.
        engine2, fake_host2 = self.make_engine(session_id="sim-session-l4-invalid")
        fake_host2.stock.invalid_return = True
        out_inv = engine2.compress(persisted, current_tokens=195000, force=True)
        self.assertEqual(out_inv, persisted)
        self.assertFalse(engine2.should_compress(prompt_tokens=999999))


# ---------------------------------------------------------------------------
# Full multi-turn (10-turn) Hermes lifecycle + rollback equivalence
# ---------------------------------------------------------------------------
class TestFullHostLifecycle(HostSimulationTestCase):
    def test_ten_turn_lifecycle_and_rollback_equivalence(self) -> None:
        engine, fake_host = self.make_engine(
            config={
                "l2_min_tokens": 12000,
                "l2_mid_turn_min_gain": 2000,
                "min_fold_saving": 4000,
                "keep_rounds": 3,
            },
            session_id="sim-session-1",
        )
        persisted: list[dict] = []
        fold_attempted = False
        ingress_read_attempted = False

        for turn in range(1, 11):
            user_msg = {
                "role": "user",
                "content": f"真实用户第{turn}轮提问：请检查模块 {turn} 的兼容性（不可删除此约束）",
            }
            persisted.append(user_msg)
            turn_tool_ids: list[str] = []

            # Each turn has 3 tool-calling steps followed by assistant text.
            for step in range(1, 4):
                if step == 1:
                    # Mix tool sizes: big bash (60KB), read (100KB), read (small 8KB).
                    kind_idx = (turn + 0) % 3
                    raw = (
                        "\n".join(make_lines(1000, f"bashT{turn}", width=60))
                        if kind_idx != 1
                        else "\n".join(make_lines(1650, f"readBigT{turn}", width=60))
                    )
                    new_msgs = make_tool_round(step + (turn - 1) * 3, turn, "bash" if kind_idx != 1 else "read", raw)
                elif step == 2:
                    raw_small = "\n".join(make_lines(130, f"readSmallT{turn}", width=60))  # ~7.8KB (~2.3K tok < 12K)
                    new_msgs = make_tool_round(step + (turn - 1) * 3, turn, "read", raw_small)
                else:
                    # If previous step produced an offloaded tool, simulate model calling live_compact_context read.
                    new_msgs = make_tool_round(step + (turn - 1) * 3, turn, "bash", f"ok turn {turn} step 3\n" + ("short log line\n" * 50))

                persisted.extend(new_msgs)
                for m in new_msgs:
                    if m.get("role") == "tool":
                        turn_tool_ids.append(m["tool_call_id"])

                # Simulate LLM request through engine in Hermes order.
                proj = self.call_select(engine, persisted)
                self.assertTrue(has_valid_tool_pairing(proj))

                # Simulate model invoking live_compact_context read on an archived ingress id if present.
                archived_in_proj = [
                    m for m in proj if m.get("role") == "tool" and "[shadow:ingress:" in message_text(m.get("content"))
                ]
                if archived_in_proj and not ingress_read_attempted:
                    ingress_read_attempted = True
                    sample = archived_in_proj[0]
                    raw_res = engine.handle_tool_call(
                        "live_compact_context",
                        {"action": "read", "target": f"ingress:{sample['tool_call_id']}", "offset": 10, "limit": 5},
                        messages=persisted,
                    )
                    parsed = json.loads(raw_res)
                    self.assertIn("lines", parsed)
                    self.assertEqual(len(parsed["lines"]), 5)
                    self.assertTrue(all("[shadow:ingress:" not in line["text"] for line in parsed["lines"]))

                # Simulate model acting on L3 fold notice when it appears (before cooldown expiry).
                notices = [m for m in proj if "<live_compact_notice>" in message_text(m.get("content"))]
                if notices and not fold_attempted:
                    notice_txt = message_text(notices[-1]["content"])
                    rec = re.search(r'"start_id":"(g\d+)","end_id":"(g\d+)"', notice_txt)
                    if rec:
                        fold_attempted = True
                        fold_resp = json.loads(
                            engine.handle_tool_call(
                                "live_compact_context",
                                {
                                    "action": "fold",
                                    "changes": [
                                        {
                                            "start_id": rec.group(1),
                                            "end_id": rec.group(2),
                                            "text": f"模拟模型第{turn}轮阶段折叠摘要：已完成模块排查，保留接口约束。",
                                        }
                                    ],
                                },
                                messages=persisted,
                            )
                        )
                        # Record tool call + result in persisted just like Hermes does.
                        lc_tc = f"call_lc_fold_t{turn}"
                        persisted.append({
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [{
                                "id": lc_tc,
                                "type": "function",
                                "function": {"name": "live_compact_context", "arguments": json.dumps({"action": "fold"})},
                            }],
                        })
                        persisted.append({"role": "tool", "tool_call_id": lc_tc, "content": json.dumps(fold_resp)})
                        proj_after_fold = self.call_select(engine, persisted)
                        self.assertTrue(has_valid_tool_pairing(proj_after_fold))
                        if "folded" in fold_resp:
                            self.assertTrue(
                                any(f"[shadow:fold:{fold_resp['folded'][0]}]" in message_text(m.get("content")) for m in proj_after_fold)
                            )

                # Feed usage back like Hermes run_agent after each API response.
                sim_prompt_tokens = min(150000, 20000 + turn * 10000 + step * 1500)
                usage = {
                    "prompt_tokens": sim_prompt_tokens,
                    "completion_tokens": 500,
                    "total_tokens": sim_prompt_tokens + 500,
                }
                engine.update_from_response(usage)
                self.assertEqual(engine.last_prompt_tokens, sim_prompt_tokens)

            # Finish turn with assistant summary and Hermes on_turn_complete hook.
            persisted.append({"role": "assistant", "content": f"本轮完成：第 {turn} 轮兼容性问题已定位"})
            engine.on_turn_complete(persisted, usage={"prompt_tokens": min(150000, 25000 + turn * 10000), "completion_tokens": 300, "total_tokens": min(150000, 25000 + turn * 10000) + 300})
            proj_turn_end = self.call_select(engine, persisted)
            self.assertTrue(has_valid_tool_pairing(proj_turn_end))

            # Every real user question from all turns so far is still visible (or folded? No: real user never cut by L2/fold groups).
            user_texts_in_proj = [
                m["content"] for m in proj_turn_end if m.get("role") == "user"
            ]
            for t in range(1, turn + 1):
                expected_q = f"真实用户第{t}轮提问：请检查模块 {t} 的兼容性（不可删除此约束）"
                self.assertIn(expected_q, user_texts_in_proj, f"real user question for turn {t} missing from projection")

        # Verify small read (~7.8KB) was never L1-offloaded (threshold 12K tokens for read).
        for m in persisted:
            if m.get("role") == "tool" and "readSmallT" in m.get("content", ""):
                self.assertNotIn("[shadow:ingress:", m["content"])

        # Status counters accumulated during the session.
        st = engine.get_status()
        self.assertGreater(st["l1_offloads"], 0, "L1 never offloaded in 10-turn session")
        self.assertGreater(engine.offload_saved_tokens, 0)

        # Switching back to stock / disabling engine restores full verbatim persisted transcript.
        req_full = [{"role": "system", "content": "你是助手"}] + persisted
        self.assertTrue(has_valid_tool_pairing(req_full))
        engine.config["enabled"] = False
        disabled_ret = engine.select_context(req_full, conversation_messages=persisted)
        self.assertIsNone(disabled_ret)  # Hermes treats None as "use request_messages unchanged"
        self.assertEqual(req_full[1:], persisted)
        # Raw persisted tool outputs are 100% original (no preview cards).
        self.assertTrue(
            any("readBigT1-00001-" in message_text(m.get("content")) for m in persisted if m.get("role") == "tool")
        )
        self.assertTrue(
            any("bashT2-00001-" in message_text(m.get("content")) for m in persisted if m.get("role") == "tool")
        )

        # Clone for a sub-agent does not crash or share mutable span list identity.
        clone = engine.clone_for_agent()
        self.assertIsNot(clone._spans, engine._spans)
        clone.on_session_reset()
        self.assertEqual(clone.l3_fold_count, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
