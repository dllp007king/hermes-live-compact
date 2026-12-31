"""Offline unit tests for LiveCompactEngine (pure stdlib unittest, no network).

Run from project root:
    python -m unittest discover -s tests -v

Isolation notes:
- Injects a faithful minimal ``agent.context_engine`` ABC stub into ``sys.modules``
  before importing ``live_compact`` so tests neither depend on a Hermes installation
  nor accidentally pass against ``engine.py``'s internal fallback class.
- Uses plain ``Path.mkdir`` directories under ``tests/.tmp_runs/<uuid>`` (NOT
  ``tempfile.TemporaryDirectory``) to stay compatible with the Windows workspace
  sandbox ACL policy, and cleans them up best-effort in ``addCleanup``.
"""

from __future__ import annotations

import copy
import json
import re
import shutil
import sys
import types
import unittest
import uuid
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

TMP_ROOT = Path(__file__).resolve().parent / ".tmp_runs"
TMP_ROOT.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# Minimal Hermes ``agent.context_engine`` stub (mirrors official contract.py)
# ---------------------------------------------------------------------------
def _install_context_engine_stub() -> type:
    existing = sys.modules.get("agent.context_engine")
    if existing is not None and getattr(existing, "ContextEngine", None) is not None:
        return existing.ContextEngine

    agent_pkg = sys.modules.get("agent")
    if agent_pkg is None:
        agent_pkg = types.ModuleType("agent")
        agent_pkg.__path__ = []  # mark as package
        sys.modules["agent"] = agent_pkg

    ce_mod = types.ModuleType("agent.context_engine")

    class ContextEngine(ABC):
        """Offline stand-in matching Hermes' agent.context_engine.ContextEngine ABC."""

        last_prompt_tokens: int = 0
        last_completion_tokens: int = 0
        last_total_tokens: int = 0
        threshold_tokens: int = 0
        context_length: int = 0
        compression_count: int = 0
        threshold_percent: float = 0.75
        protect_first_n: int = 3
        protect_last_n: int = 6
        emit_automatic_compaction_status: bool = True
        awaiting_real_usage_after_compression: bool = False

        @property
        @abstractmethod
        def name(self) -> str:
            raise NotImplementedError

        @abstractmethod
        def update_from_response(self, usage: dict[str, Any]) -> None:
            raise NotImplementedError

        @abstractmethod
        def should_compress(self, prompt_tokens: int | None = None) -> bool:
            raise NotImplementedError

        @abstractmethod
        def compress(
            self,
            messages: list[dict[str, Any]],
            current_tokens: int | None = None,
            focus_topic: str | None = None,
            force: bool = False,
            memory_context: str = "",
        ) -> list[dict[str, Any]]:
            raise NotImplementedError

        # ---- Non-abstract default methods (matching official defaults) ----
        def should_compress_info(self, prompt_tokens: int | None = None) -> tuple[bool, str | None]:
            return self.should_compress(prompt_tokens), None

        def prune_tool_results_only(
            self,
            messages: list[dict[str, Any]],
            current_tokens: int | None = None,
            **kwargs: Any,
        ) -> tuple[list[dict[str, Any]], int]:
            return messages, 0

        def select_context(
            self,
            request_messages: list[dict[str, Any]],
            *,
            conversation_messages: list[dict[str, Any]] | None = None,
            incoming_message: dict[str, Any] | None = None,
            budget_tokens: int = 0,
        ) -> list[dict[str, Any]] | None:
            return None

        def on_turn_complete(
            self,
            messages: list[dict[str, Any]],
            usage: dict[str, Any] | None = None,
            **kwargs: Any,
        ) -> None:
            return None

        def should_compress_preflight(self, messages: list[dict[str, Any]]) -> bool:
            return False

        def should_defer_preflight_to_real_usage(self, rough_tokens: int) -> bool:
            return False

        def get_automatic_compaction_status_message(
            self, *, phase: str, default_message: str, **context: Any
        ) -> str | None:
            return default_message if self.emit_automatic_compaction_status else None

        def has_content_to_compress(self, messages: list[dict[str, Any]]) -> bool:
            return True

        def bind_host(self, host: Any) -> None:
            return None

        def on_turn_snapshot(self, turn: Any) -> None:
            return None

        def on_compaction_started(self, event: Any) -> None:
            return None

        def on_compaction_ended(self, event: Any) -> None:
            return None

        def on_session_start(self, session_id: str, **kwargs: Any) -> None:
            return None

        def on_session_end(self, session_id: str, messages: list[dict[str, Any]]) -> None:
            return None

        def on_session_reset(self) -> None:
            self.last_prompt_tokens = 0
            self.last_completion_tokens = 0
            self.last_total_tokens = 0
            self.compression_count = 0

        def get_tool_schemas(self) -> list[dict[str, Any]]:
            return []

        def handle_tool_call(self, name: str, args: dict[str, Any], **kwargs: Any) -> str:
            return json.dumps({"error": f"Unknown context engine tool: {name}"})

        def get_status(self) -> dict[str, Any]:
            last_prompt = max(self.last_prompt_tokens, 0)
            return {
                "last_prompt_tokens": last_prompt,
                "threshold_tokens": self.threshold_tokens,
                "context_length": self.context_length,
                "usage_percent": min(100, last_prompt / self.context_length * 100) if self.context_length else 0,
                "compression_count": self.compression_count,
            }

        def clone_for_agent(self) -> "ContextEngine":
            return copy.deepcopy(self)

        def update_model(
            self,
            model: str,
            context_length: int,
            base_url: str = "",
            api_key: str = "",
            provider: str = "",
            api_mode: str = "",
        ) -> None:
            self.context_length = context_length
            self.threshold_tokens = int(context_length * self.threshold_percent)

    ce_mod.ContextEngine = ContextEngine
    sys.modules["agent.context_engine"] = ce_mod
    setattr(agent_pkg, "context_engine", ce_mod)
    return ContextEngine


ContextEngine = _install_context_engine_stub()

from live_compact import LiveCompactEngine  # noqa: E402
from live_compact import cards  # noqa: E402
from live_compact.cards import estimate_list_tokens, estimate_tokens, message_text  # noqa: E402


# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------
def make_round(
    idx: int,
    output_chars: int = 12000,
    user_text: str | None = None,
    *,
    tool_name: str = "bash",
    body: str | None = None,
    arguments: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Build one complete OpenAI tool round (optional user message + assistant call + tool result)."""
    tc_id = f"call_{idx}_0"
    msgs: list[dict[str, Any]] = []
    if user_text is not None:
        msgs.append({"role": "user", "content": user_text})
    args = arguments if arguments is not None else {"command": f"echo test {idx}"}
    msgs.append({
        "role": "assistant",
        "content": "",
        "tool_calls": [{
            "id": tc_id,
            "type": "function",
            "function": {"name": tool_name, "arguments": json.dumps(args, ensure_ascii=False)},
        }],
    })
    if body is None:
        line = f"Result {idx} line {{k}} output payload text for round {idx}.\n"
        unit = line.format(k=0)
        repeat = max(1, (output_chars // max(1, len(unit))) + 1)
        text = "".join(line.format(k=k) for k in range(repeat))[:output_chars]
    else:
        text = body
        if len(text) < output_chars and output_chars > 0:
            filler = (text + "\n") or "\n"
            while len(text) < output_chars:
                text += filler
            text = text[:output_chars]
    msgs.append({"role": "tool", "tool_call_id": tc_id, "content": text})
    return msgs


def assert_tool_pairs_valid(msgs: list[dict[str, Any]]) -> None:
    """Strictly verify OpenAI tool_call / tool result pairing integrity."""
    assert isinstance(msgs, list), f"expected list of messages, got {type(msgs)!r}"
    pending: set[str] = set()
    for i, m in enumerate(msgs):
        assert isinstance(m, dict), f"message #{i} is not a dict: {type(m)!r}"
        role = m.get("role")
        if role == "assistant":
            assert not pending, f"assistant message #{i} interrupts unpaired tool_calls: {sorted(pending)}"
            ids = [str(tc["id"]) for tc in (m.get("tool_calls") or []) if isinstance(tc, dict) and "id" in tc]
            assert len(ids) == len(set(ids)), f"duplicate tool_call ids in message #{i}: {ids}"
            pending = set(ids)
        elif role == "tool":
            tid = m.get("tool_call_id")
            assert tid is not None and str(tid) in pending, (
                f"orphan tool message #{i} with tool_call_id={tid!r}; pending={sorted(pending)}"
            )
            pending.discard(str(tid))
        else:
            assert not pending, f"{role} message #{i} interrupts unpaired tool_calls: {sorted(pending)}"
    assert not pending, f"conversation ended with unpaired tool_calls: {sorted(pending)}"


def _all_text(msgs: list[dict[str, Any]] | None) -> str:
    if not msgs:
        return ""
    return "\n".join(message_text(m.get("content")) for m in msgs)


def _ensure_final_text_tail(msgs: list[dict[str, Any]]) -> None:
    """Append a text-only assistant tail if the history does not end with one.

    Econ (routine) L3 invitations now only fire on a pure-text final-reply
    turn (option A timing); test histories built from make_round() end with a
    tool message, so append a finished assistant reply to simulate it.
    """
    if not msgs or msgs[-1].get("role") != "assistant" or msgs[-1].get("tool_calls"):
        msgs.append({"role": "assistant", "content": "Done."})


def _drive_until_notice(engine: Any, msgs: list[dict[str, Any]], max_calls: int = 60):
    """Drive select_context until an L3 notice appears (rent accumulates per call)."""
    _ensure_final_text_tail(msgs)
    for _ in range(max_calls):
        result = engine.select_context(msgs)
        if result and any(
            "<live_compact_notice>" in message_text(m.get("content")) for m in result
        ):
            return result
    return None


def _tool_content(msgs: list[dict[str, Any]] | None, tc_id: str) -> str | None:
    if not msgs:
        return None
    for m in msgs:
        if m.get("role") == "tool" and str(m.get("tool_call_id")) == tc_id:
            return message_text(m.get("content"))
    return None


class _BaseTestCase(unittest.TestCase):
    """Common temp-dir management and engine factory (no test_* methods here)."""

    def setUp(self) -> None:
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        self._created_dirs: list[Path] = []

    def tearDown(self) -> None:
        for d in reversed(getattr(self, "_created_dirs", [])):
            shutil.rmtree(d, ignore_errors=True)

    def make_tmp_dir(self) -> Path:
        p = TMP_ROOT / f"t_{uuid.uuid4().hex[:12]}"
        p.mkdir(parents=True, exist_ok=False)
        self._created_dirs.append(p)
        return p

    def make_engine(
        self,
        config: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
        start_session: bool = True,
    ) -> tuple[LiveCompactEngine, Path, str]:
        tmp = self.make_tmp_dir()
        shadow = tmp / "shadow"
        sid = session_id or f"sess_{uuid.uuid4().hex[:8]}"
        cfg: dict[str, Any] = {
            "shadow_dir": str(shadow),
            "shadow_max_mb": 64,
            "engine_mode": "cloud",
            "enabled": True,
        }
        if config:
            cfg.update(config)
        engine = LiveCompactEngine(config=cfg)
        if start_session:
            engine.on_session_start(sid, hermes_home=str(tmp / "hermes_home"))
        return engine, shadow, sid


# ---------------------------------------------------------------------------
# A. ABC contract & configuration
# ---------------------------------------------------------------------------
class ContractTests(_BaseTestCase):
    def test_satisfies_abc_and_abstracts_implemented(self) -> None:
        engine = LiveCompactEngine()
        self.assertIsInstance(engine, ContextEngine)
        self.assertEqual(engine.name, "live-compact")
        self.assertEqual(LiveCompactEngine.__abstractmethods__, frozenset())
        self.assertFalse(getattr(LiveCompactEngine, "__abstractmethods__", None))
        self.assertFalse(inspect_isabstract(LiveCompactEngine))
        for attr in (
            "last_prompt_tokens",
            "last_completion_tokens",
            "last_total_tokens",
            "threshold_tokens",
            "context_length",
            "compression_count",
            "threshold_percent",
        ):
            self.assertTrue(hasattr(engine, attr), f"missing attribute {attr}")

    def test_get_tool_schemas_format(self) -> None:
        engine = LiveCompactEngine()
        schemas = engine.get_tool_schemas()
        self.assertIsInstance(schemas, list)
        self.assertEqual(len(schemas), 1)
        s = schemas[0]
        self.assertEqual(s["name"], "live_compact_context")
        self.assertIn("parameters", s)
        self.assertIsInstance(s["parameters"], dict)
        self.assertEqual(s["parameters"]["type"], "object")
        # Schema must be JSON serializable and have properties
        json.dumps(schemas)
        self.assertIn("properties", s["parameters"])

    def test_clone_for_agent_isolated(self) -> None:
        engine, shadow, sid = self.make_engine()
        msgs = make_round(1, 30000, tool_name="bash")
        out = engine.select_context(msgs)
        self.assertIsNotNone(out)
        engine.update_from_response({"prompt_tokens": 12345, "completion_tokens": 67, "total_tokens": 12412})
        engine.config["custom_nested"] = {"a": 1}

        clone = engine.clone_for_agent()
        self.assertIsInstance(clone, LiveCompactEngine)
        self.assertIsNot(clone, engine)
        self.assertEqual(clone.last_prompt_tokens, 12345)
        self.assertEqual(clone.name, "live-compact")

        # Mutating original must not affect clone (no shared mutable dict references)
        engine.last_prompt_tokens = 999999
        engine.config["l2_min_tokens"] = 1
        engine.config["custom_nested"]["a"] = 999
        engine._tool_cards["synthetic_id"] = "synthetic_card"
        engine._spans.append({"id": "x", "start_key": "a", "end_key": "b", "text": "t"})

        self.assertEqual(clone.last_prompt_tokens, 12345)
        self.assertNotEqual(clone.config.get("l2_min_tokens"), 1)
        self.assertEqual(clone.config["custom_nested"]["a"], 1)
        self.assertIsNot(clone.config, engine.config)
        self.assertIsNot(clone._tool_cards, engine._tool_cards)
        self.assertIsNot(clone._spans, engine._spans)
        self.assertNotIn("synthetic_id", clone._tool_cards)
        self.assertEqual(len(clone._spans), 0)

    def test_update_model_and_on_session_reset(self) -> None:
        engine, shadow, sid = self.make_engine()
        engine.update_model("test-model", 200000, base_url="", api_key="", provider="", api_mode="")
        self.assertEqual(engine.context_length, 200000)
        self.assertEqual(engine.threshold_tokens, int(200000 * engine.threshold_percent))

        engine.update_from_response({"prompt_tokens": 64000, "completion_tokens": 1200, "total_tokens": 65200})
        self.assertEqual(engine.last_prompt_tokens, 64000)

        # Produce some ingress cards and run a fold so projection state is non-trivial.
        big = make_round(1, 30000)
        engine.select_context(big)

        fold_cfg = {
            "local_cut": False,
            "ingress_min_tokens": 4000,
            "stage_fold": True,
            "min_fold_saving": 2000,
            "rewrite_penalty_ratio": 0.01,
            "fold_conservatism": 1.0,
            "fold_cooldown_calls": 1,
            "keep_rounds": 2,
        }
        fengine, _, _ = self.make_engine(fold_cfg)
        fmsgs: list[dict[str, Any]] = [{"role": "user", "content": "Start stage work"}]
        for i in range(20):
            fmsgs.extend(make_round(i + 1, 6000))
        proj = fengine.select_context(fmsgs)
        if proj and "<live_compact_notice>" in _all_text(proj[-1:]):
            g_ids = re.findall(r"g\d{4}", message_text(proj[-1].get("content")))
            if g_ids:
                fengine.handle_tool_call(
                    "live_compact_context",
                    {"action": "fold", "changes": [{"start_id": g_ids[0], "text": "Stage summary for reset test."}]},
                    messages=fmsgs,
                )

        fengine.on_session_reset()
        self.assertEqual(fengine.last_prompt_tokens, 0)
        self.assertEqual(fengine.last_completion_tokens, 0)
        self.assertEqual(fengine.last_total_tokens, 0)
        self.assertEqual(fengine.compression_count, 0)
        self.assertEqual(fengine._tool_cards, {})
        self.assertEqual(fengine._spans, [])
        st = fengine.get_status()
        self.assertIsInstance(st, dict)
        self.assertEqual(st.get("compression_count"), 0)
        self.assertEqual(st.get("l3_folds", 0), 0)

        engine.on_session_reset()
        self.assertEqual(engine.last_prompt_tokens, 0)
        self.assertEqual(engine._tool_cards, {})

    def test_lifecycle_and_preflight_helpers(self) -> None:
        engine, _, sid = self.make_engine()
        msgs = [{"role": "user", "content": "hello"}]
        self.assertIsInstance(engine.should_compress_preflight(msgs), bool)
        info = engine.should_compress_info(1000)
        self.assertIsInstance(info, tuple)
        self.assertIsInstance(info[0], bool)
        self.assertIsInstance(engine.has_content_to_compress(msgs), bool)
        engine.on_turn_complete(msgs, usage={"prompt_tokens": 1234, "completion_tokens": 56, "total_tokens": 1290})
        self.assertEqual(engine.last_prompt_tokens, 1234)
        self.assertEqual(engine.last_total_tokens, 1290)
        # Lifecycle hooks inherited from ABC must be callable without error.
        engine.on_session_end(sid, msgs)


def inspect_isabstract(cls: type) -> bool:
    import inspect

    return bool(inspect.isabstract(cls))


# ---------------------------------------------------------------------------
# B. L1 ingress archiving
# ---------------------------------------------------------------------------
class IngressTests(_BaseTestCase):
    def test_small_tool_result_unchanged(self) -> None:
        engine, shadow, sid = self.make_engine({"local_cut": False, "stage_fold": False})
        msgs = make_round(1, 500, tool_name="bash")
        original = msgs[1]["content"]
        out = engine.select_context(msgs)
        if out is not None:
            self.assertEqual(_tool_content(out, "call_1_0"), original)
        # Nothing archived on disk for small output
        raw_files = list(shadow.glob(f"{sid}/raw-*.txt"))
        self.assertEqual(raw_files, [])

    def test_large_nonread_tool_archived_and_paired(self) -> None:
        engine, shadow, sid = self.make_engine({"local_cut": False, "stage_fold": False})
        # 25,000-char bash output containing a mid-log error line and trailing non-zero exit code.
        # Mix CJK log prefixes so 25K chars also exceeds the 8,000-token error floor
        # (pure ASCII 25K chars is ~7.2K tokens under cards.estimate_tokens).
        lines = []
        cur = 0
        for k in range(400):
            if k == 210:
                ln = "ERROR 500 failed: upstream gateway exploded in worker pool #42"
            else:
                ln = f"第{k}行 构建日志输出 Result line {k} normal diagnostic message payload segment abcdefghij"
            lines.append(ln)
        text = "\n".join(lines)
        while len(text) < 25000:
            text += "\n" + "补充日志行 filler output segment abcdefghijklmnopqrstuvwxyz " * 4
        text = text[:24980] + "\n[exit code: 1]"
        self.assertGreater(len(text), 24500)
        self.assertGreater(len(text), 20000)
        self.assertGreater(estimate_tokens(text), 8000)

        tc_id = "call_77_0"
        msgs = [
            {"role": "user", "content": "run the build"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": tc_id,
                    "type": "function",
                    "function": {"name": "bash", "arguments": json.dumps({"command": "make all"})},
                }],
            },
            {"role": "tool", "tool_call_id": tc_id, "content": text},
        ]
        assert_tool_pairs_valid(msgs)
        snapshot_before = copy.deepcopy(msgs)

        out = engine.select_context(msgs)
        self.assertIsNotNone(out)
        assert isinstance(out, list)
        assert_tool_pairs_valid(out)

        card = _tool_content(out, tc_id)
        self.assertIsNotNone(card)
        assert card is not None
        self.assertIn("[shadow:ingress:", card)
        self.assertLess(len(card), len(text) // 2)
        self.assertIn("ERROR 500 failed", card)
        self.assertIn("[exit code: 1]", card)

        # Original request_messages dicts were NOT mutated in place.
        self.assertEqual(msgs, snapshot_before)
        self.assertEqual(msgs[2]["content"], text)

        session_dir = shadow / sid
        self.assertTrue(session_dir.is_dir(), f"expected session archive dir {session_dir}")
        raw_files = list(session_dir.glob("raw-*.txt"))
        self.assertGreaterEqual(len(raw_files), 1)
        self.assertTrue(
            any(f.read_text(encoding="utf-8") == text for f in raw_files),
            "expected a raw-*.txt file containing the exact verbatim tool output",
        )

    def test_read_protection_floor_12k(self) -> None:
        engine, _, _ = self.make_engine({"local_cut": False, "stage_fold": False})

        small_read = make_round(10, 8000, tool_name="read", arguments={"path": "README.md"})
        out_small = engine.select_context(small_read)
        if out_small is not None:
            self.assertEqual(_tool_content(out_small, "call_10_0"), small_read[1]["content"])

        big_read = make_round(11, 60000, tool_name="read", arguments={"path": "big.log"})
        orig_big = big_read[1]["content"]
        out_big = engine.select_context(big_read)
        self.assertIsNotNone(out_big)
        card_big = _tool_content(out_big, "call_11_0")
        self.assertIsNotNone(card_big)
        assert card_big is not None
        self.assertIn("[shadow:ingress:", card_big)
        self.assertLess(len(card_big), len(orig_big))

    def test_exclude_live_compact_context_and_error_floor(self) -> None:
        engine, _, _ = self.make_engine({"local_cut": False, "stage_fold": False})

        # 1. Excluded tool is never archived even at 50,000 chars.
        excl = make_round(20, 50000, tool_name="live_compact_context")
        out_excl = engine.select_context(excl)
        if out_excl is not None:
            self.assertEqual(_tool_content(out_excl, "call_20_0"), excl[1]["content"])

        # 2. Small error-like bash result (3,000 chars, < 8,000 token floor) is NOT archived.
        err_small_text = ("ERROR 500 failed at step\n" * 135)[:2950] + "\n[exit code: 1]"
        small_err = make_round(21, 3000, tool_name="bash", body=err_small_text)
        out_se = engine.select_context(small_err)
        if out_se is not None:
            self.assertEqual(_tool_content(out_se, "call_21_0"), small_err[1]["content"])

        # 3. Large error-like bash result (40,000 chars, > 8,000 tokens) IS archived.
        err_big_text = ("\n".join(f"ERROR 500 failed at step with traceback details abcdefghijklmno {i}" for i in range(1, 700)))[:39940] + "\n[exit code: 1]"
        big_err = make_round(22, len(err_big_text), tool_name="bash", body=err_big_text)
        out_be = engine.select_context(big_err)
        self.assertIsNotNone(out_be)
        card = _tool_content(out_be, "call_22_0")
        self.assertIsNotNone(card)
        assert card is not None
        self.assertIn("[shadow:ingress:", card)
        self.assertIn("[exit code: 1]", card)

    def test_read_tool_via_handle_tool_call_pagination_and_query(self) -> None:
        engine, _, _ = self.make_engine({"local_cut": False, "stage_fold": False})
        lines = [f"line {i:04d} regular payload alpha beta gamma delta content body" for i in range(1, 401)]
        keyword = "UniqueKeywordZeta9000"
        lines[49] = f"line 0050 special payload containing {keyword} right here in the middle"
        text = "\n".join(lines)
        self.assertGreater(len(text), 15000)

        pair = make_round(30, len(text), tool_name="bash", body=text)
        out = engine.select_context(pair)
        self.assertIsNotNone(out)
        card = _tool_content(out, "call_30_0")
        self.assertIsNotNone(card)
        assert card is not None and "[shadow:ingress:" in card

        # Page 1: offset=1, limit=10
        raw_json = engine.handle_tool_call(
            "live_compact_context",
            {"action": "read", "target": "ingress:call_30_0", "offset": 1, "limit": 10},
            messages=pair,
        )
        self.assertIsInstance(raw_json, str)
        data = json.loads(raw_json)
        self.assertIsInstance(data, dict)
        self.assertNotIn("error", data)
        self.assertEqual(data["totalLines"], len(lines))
        self.assertIsInstance(data["lines"], list)
        self.assertTrue(len(data["lines"]) > 0)
        self.assertLessEqual(len(data["lines"]), 10)
        for row in data["lines"]:
            self.assertIn("line", row)
            self.assertIn("text", row)
        self.assertEqual(data["lines"][0]["line"], 1)
        self.assertIn("line 0001", data["lines"][0]["text"])

        # Query for unique keyword (defaults offset=1, limit>=50)
        q_json = engine.handle_tool_call(
            "live_compact_context",
            {"action": "read", "target": "ingress:call_30_0", "query": keyword},
            messages=pair,
        )
        q_data = json.loads(q_json)
        self.assertIsInstance(q_data, dict)
        self.assertNotIn("error", q_data)
        matched_texts = [r.get("text", "") for r in q_data.get("lines", []) if isinstance(r, dict)]
        if not matched_texts and isinstance(q_data.get("hit"), dict):
            matched_texts = [q_data["hit"].get("text", "")]
        self.assertTrue(
            any(keyword in t for t in matched_texts),
            f"expected query {keyword!r} to find matching snippet, got {q_data}",
        )
        if q_data.get("lines"):
            hit_rows = [r for r in q_data["lines"] if keyword in r.get("text", "")]
            if hit_rows:
                self.assertEqual(hit_rows[0]["line"], 50)

        # Unknown target must return {"error": ...}, never raise or leak other files.
        bad_json = engine.handle_tool_call(
            "live_compact_context",
            {"action": "read", "target": "ingress:nonexistent", "offset": 1, "limit": 10},
            messages=pair,
        )
        bad_data = json.loads(bad_json)
        self.assertIsInstance(bad_data, dict)
        self.assertIn("error", bad_data)
        self.assertNotIn("line 0001", json.dumps(bad_data))

        # Repeated identical reads return consistent file content (no wrong-file mixups).
        again = json.loads(engine.handle_tool_call(
            "live_compact_context",
            {"action": "read", "target": "ingress:call_30_0", "offset": 1, "limit": 10},
            messages=pair,
        ))
        self.assertEqual(again["lines"], data["lines"])

        # Path traversal / malformed selector inside target must also be rejected safely.
        evil = json.loads(engine.handle_tool_call(
            "live_compact_context",
            {"action": "read", "target": "ingress:../../etc/passwd"},
            messages=pair,
        ))
        self.assertIn("error", evil)

    def test_l1_cache_hit_zero_change_and_no_self_loop(self) -> None:
        engine, shadow, sid = self.make_engine({"local_cut": False, "stage_fold": False})
        msgs = make_round(40, 30000, tool_name="bash")
        out1 = engine.select_context(msgs)
        self.assertIsNotNone(out1)
        assert out1 is not None
        c1 = _tool_content(out1, "call_40_0")
        self.assertIsNotNone(c1)
        assert c1 is not None and "[shadow:ingress:" in c1
        raw_count_1 = len(list((shadow / sid).glob("raw-*.txt")))

        # Feed the ALREADY projected list (whose tool content is a preview card) back in.
        out2 = engine.select_context(out1)
        if out2 is not None:
            c2 = _tool_content(out2, "call_40_0")
            self.assertEqual(c2, c1, "L1 preview card must not be re-archived or rewritten")
        raw_count_2 = len(list((shadow / sid).glob("raw-*.txt")))
        self.assertEqual(raw_count_2, raw_count_1, "no new raw archives should be written on cache hit")


# ---------------------------------------------------------------------------
# C. L2 local cuts
# ---------------------------------------------------------------------------
class LocalCutTests(_BaseTestCase):
    def test_l2_cuts_old_rounds_keeps_last_3_and_monotonic(self) -> None:
        # Isolate L2: disable L1 ingress and L3 notices so token counts and tail geometry are exact.
        cfg = {
            "ingress_offload": False,
            "local_cut": True,
            "stage_fold": False,
            "l2_min_tokens": 20000,
            "l2_mid_turn_min_gain": 4000,
            "l2_cooldown_calls": 0,
            "keep_rounds": 3,
        }
        engine, _, _ = self.make_engine(cfg)

        msgs: list[dict[str, Any]] = [
            {"role": "system", "content": "You are a coding assistant. Never delete user data."},
            {"role": "user", "content": "Please inspect and test everything thoroughly."},
        ]
        for i in range(1, 15):
            msgs.extend(make_round(i, 12000))

        assert_tool_pairs_valid(msgs)
        tok_before = estimate_list_tokens(msgs)
        self.assertGreater(tok_before, 20000)

        out1 = engine.select_context(msgs)
        self.assertIsNotNone(out1)
        assert out1 is not None
        assert_tool_pairs_valid(out1)

        tok_after = estimate_list_tokens(out1)
        self.assertLess(tok_after, tok_before * 0.5, f"L2 should cut tokens below half ({tok_before} -> {tok_after})")

        card_msgs = [
            m for m in out1
            if m.get("role") != "tool" and "Spine extract." in message_text(m.get("content"))
        ]
        self.assertGreaterEqual(len(card_msgs), 1, "expected at least one Spine extract. card")
        card_texts = []
        for cm in card_msgs:
            self.assertIn("[cut-span:", message_text(cm.get("content")))
            # Summary cards are plain messages with NO fabricated OpenAI tool_calls/tool_call_id fields.
            self.assertFalse(cm.get("tool_calls"), f"card message must not carry tool_calls: {cm}")
            self.assertNotIn("tool_call_id", cm)
            card_texts.append(message_text(cm.get("content")))

        # Last keep_rounds (3) complete tool rounds (6 messages) remain verbatim at the tail.
        self.assertEqual(out1[-6:], msgs[-6:], "last 3 complete tool rounds must remain verbatim at the tail")

        # Append round 15 and project again: first card must stay unchanged in place (prefix stability),
        # and any new cut card must appear strictly to its right.
        first_card_text = card_texts[0]
        first_card_idx_1 = next(i for i, m in enumerate(out1) if message_text(m.get("content")) == first_card_text)

        msgs15 = msgs + make_round(15, 12000)
        out2 = engine.select_context(msgs15)
        self.assertIsNotNone(out2)
        assert out2 is not None
        assert_tool_pairs_valid(out2)

        matching_indices = [
            i for i, m in enumerate(out2) if message_text(m.get("content")) == first_card_text
        ]
        self.assertTrue(matching_indices, "first cut card must be preserved verbatim after appending a new round")
        first_card_idx_2 = matching_indices[0]
        self.assertEqual(first_card_idx_2, first_card_idx_1, "first cut card must not shift or be re-cut")
        # Everything strictly left of the first card is byte-identical (monotonic prefix).
        self.assertEqual(out2[:first_card_idx_2], out1[:first_card_idx_1])

        all_cards_2 = [
            (i, message_text(m.get("content")))
            for i, m in enumerate(out2)
            if m.get("role") != "tool" and "Spine extract." in message_text(m.get("content"))
        ]
        self.assertGreaterEqual(len(all_cards_2), 1)
        for idx_c, txt_c in all_cards_2:
            self.assertIn("[cut-span:", txt_c)
            if txt_c != first_card_text:
                self.assertGreater(idx_c, first_card_idx_2, "new cuts must only happen to the right of existing cards")

        # Last 3 complete rounds of the 15-round session are still verbatim at the end.
        self.assertEqual(out2[-6:], msgs15[-6:])

    def test_l2_turn_end_drain_below_min_gain_skips(self) -> None:
        # Sub-case 1: fewer complete rounds than keep_rounds -> nothing is cuttable.
        cfg = {
            "ingress_offload": False,
            "local_cut": True,
            "stage_fold": False,
            "l2_min_tokens": 5000,
            "l2_turn_end_min_tokens": 1000,
            "l2_mid_turn_min_gain": 1000,
            "l2_cooldown_calls": 0,
            "keep_rounds": 3,
            "chunk_min": 1000,
        }
        engine, _, _ = self.make_engine(cfg)
        msgs: list[dict[str, Any]] = [{"role": "user", "content": "short task"}]
        for i in range(1, 3):  # only 2 rounds (< keep_rounds=3)
            msgs.extend(make_round(i, 15000))
        assert_tool_pairs_valid(msgs)
        engine.on_turn_complete(msgs, usage=None)
        out = engine.select_context(msgs)
        self.assertNotIn("Spine extract.", _all_text(out))

        # Sub-case 2: cuttable slice exists but saved < chunk_min (tiny old rounds).
        engine2, _, _ = self.make_engine(cfg)
        msgs2: list[dict[str, Any]] = [{"role": "user", "content": "tiny early rounds"}]
        # 4 small early rounds (cuttable, tiny) + 3 large tail rounds (protected by keep_rounds=3,
        # large enough to push total tokens past l2_turn_end_min_tokens).
        for i in range(1, 5):
            msgs2.extend(make_round(i, 120))
        for i in range(5, 8):
            msgs2.extend(make_round(i, 12000))
        engine2.on_turn_complete(msgs2, usage=None)
        out2 = engine2.select_context(msgs2)
        self.assertNotIn("Spine extract.", _all_text(out2))


# ---------------------------------------------------------------------------
# D. L3 stage folds
# ---------------------------------------------------------------------------
class FoldTests(_BaseTestCase):
    def _l3_config(self) -> dict[str, Any]:
        return {
            "ingress_offload": True,
            "ingress_min_tokens": 4000,  # keep 6K-char (~1.7K token) rounds untouched by L1
            "local_cut": False,          # isolate L3 from L2 local cuts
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

    def test_l3_notice_invitation_and_fold_commit_roundtrip(self) -> None:
        engine, shadow, sid, msgs = self._make_l3_session()
        result = _drive_until_notice(engine, msgs)
        self.assertIsNotNone(result)
        assert result is not None
        assert_tool_pairs_valid(result)

        # Anti-ghost regression: notice must be merged into the last message, never a new standalone user row.
        self.assertEqual(len(result), len(msgs), "notice must NOT add an extra message to the request list")
        self.assertIn(result[-1].get("role"), ("user", "tool", "assistant"))
        notice = message_text(result[-1].get("content"))
        self.assertIn("<live_compact_notice>", notice)
        self.assertIn("not a user message", notice)

        # Parse the recommended range line "- gXXXX..gYYYY" from the notice (same continuous run).
        m = re.search(r"-\s*(g\d{4})\.\.(g\d{4})", notice)
        if m is not None:
            start_id, end_id = m.group(1), m.group(2)
            change: dict[str, Any] = {
                "start_id": start_id,
                "end_id": end_id,
                "text": "Stage summary: decided to use SQLite for cache. Tests passed. Next: integrate API.",
            }
        else:
            g_labels = sorted(set(re.findall(r"g\d{4}", notice)))
            self.assertTrue(g_labels, f"notice contained no g labels: {notice}")
            change = {
                "start_id": g_labels[0],
                "end_id": g_labels[0],
                "text": "Stage summary: decided to use SQLite for cache. Tests passed. Next: integrate API.",
            }

        fold_json = engine.handle_tool_call(
            "live_compact_context",
            {"action": "fold", "changes": [change]},
            messages=msgs,
        )
        self.assertIsInstance(fold_json, str)
        fold_data = json.loads(fold_json)
        self.assertIsInstance(fold_data, dict)
        self.assertNotIn("error", fold_data, f"fold failed unexpectedly: {fold_data}")
        self.assertIn("folded", fold_data)
        folded_ids = fold_data["folded"]
        self.assertIsInstance(folded_ids, list)
        self.assertGreaterEqual(len(folded_ids), 1)
        fid = str(folded_ids[0])

        next_proj = engine.select_context(msgs)
        self.assertIsNotNone(next_proj)
        assert next_proj is not None
        assert_tool_pairs_valid(next_proj)

        full_text = _all_text(next_proj)
        self.assertIn("Stage summary: decided to use SQLite", full_text)
        self.assertIn("[fold-span:", full_text)
        # Folded original first-round content must no longer appear in the projected context.
        self.assertNotIn("Result 1 line 0", full_text)

        # Archive file persisted under shadow_dir/<session>/fold-*.txt
        session_dir = shadow / sid
        fold_files = list(session_dir.glob("fold-*.txt"))
        self.assertGreaterEqual(len(fold_files), 1)
        self.assertTrue(
            any("Result 1 line" in f.read_text(encoding="utf-8") or "Result 2 line" in f.read_text(encoding="utf-8")
                for f in fold_files),
            "expected fold-*.txt archive to contain the folded original transcript",
        )

        # Read back verbatim original via fold:<id> handle.
        read_json = engine.handle_tool_call(
            "live_compact_context",
            {"action": "read", "target": f"fold:{fid}", "offset": 1, "limit": 80},
            messages=msgs,
        )
        read_data = json.loads(read_json)
        self.assertIsInstance(read_data, dict)
        self.assertNotIn("error", read_data)
        read_lines = read_data.get("lines") or []
        combined_read = "\n".join(str(r.get("text", "")) for r in read_lines)
        self.assertIn("Result", combined_read)
        self.assertIn("tool_call_id=", combined_read)

    def test_l3_fold_does_not_increment_l4_compression_count(self) -> None:
        """Regression: L3 fold/unfold must only touch l3_fold_count, never L4 compression_count."""
        engine, shadow, sid, msgs = self._make_l3_session()
        self.assertEqual(engine.compression_count, 0)
        result = _drive_until_notice(engine, msgs)
        self.assertIsNotNone(result)
        assert result is not None
        notice = message_text(result[-1].get("content"))
        self.assertIn("<live_compact_notice>", notice)

        m = re.search(r"-\s*(g\d{4})\.\.(g\d{4})", notice)
        if m is not None:
            change: dict[str, Any] = {
                "start_id": m.group(1),
                "end_id": m.group(2),
                "text": "Stage summary: L4 counter must stay untouched.",
            }
        else:
            g_labels = sorted(set(re.findall(r"g\d{4}", notice)))
            self.assertTrue(g_labels)
            change = {
                "start_id": g_labels[0],
                "end_id": g_labels[0],
                "text": "Stage summary: L4 counter must stay untouched.",
            }

        fold_json = engine.handle_tool_call(
            "live_compact_context",
            {"action": "fold", "changes": [change]},
            messages=msgs,
        )
        fold_data = json.loads(fold_json)
        self.assertNotIn("error", fold_data, f"fold failed unexpectedly: {fold_data}")
        folded_ids = fold_data["folded"]
        self.assertGreaterEqual(len(folded_ids), 1)

        # Before any session reset and without any L4 compress:
        self.assertEqual(engine.l3_fold_count, len(folded_ids))
        self.assertEqual(engine.compression_count, 0, "L3 fold must not increment L4 compression_count")
        st = engine.get_status()
        self.assertEqual(st.get("l3_folds"), len(folded_ids))
        self.assertEqual(st.get("compression_count"), 0)

        # Repeated L3 folds must still leave L4 compression_count at 0.
        self.assertEqual(engine.compression_count, 0)
        self.assertEqual(engine.get_status().get("compression_count"), 0)

        # Genuine L4 compress should increment compression_count independently.
        class _FakeStock:
            def compress(self, send_msgs: list[dict[str, Any]], **kwargs: Any) -> list[dict[str, Any]]:
                return [{"role": "user", "content": "Official L4 summary"}]

        class _Host:
            def owner(self) -> Any:
                return types.SimpleNamespace(session_id=sid)

            def stock_compressor(self) -> Any:
                return _FakeStock()

        engine.bind_host(_Host())
        engine.select_context(msgs)
        out = engine.compress(msgs, current_tokens=900000, force=True)
        self.assertIsInstance(out, list)
        self.assertIn("Official L4 summary", _all_text(out))
        self.assertEqual(engine.compression_count, 1, "successful L4 compress must increment compression_count")
        self.assertEqual(engine.get_status().get("compression_count"), 1)

    def test_l4_fallback_or_aborted_does_not_increment_compression_count(self) -> None:
        """Regression: failed/aborted/fallback L4 compress (incl. outer-refused static summary) must not count."""
        engine, shadow, sid, msgs = self._make_l3_session()
        original_copy = [dict(m) for m in msgs]

        class _FakeStock:
            def __init__(self) -> None:
                self._last_summary_fallback_used = True
                self._last_compress_aborted = False
                self._last_compress_refused_would_grow = False

            def compress(self, send_msgs: list[dict[str, Any]], **kwargs: Any) -> list[dict[str, Any]]:
                return list(send_msgs) + [{"role": "system", "content": "Static fallback summary row (huge)"}]

        fake_stock = _FakeStock()

        class _Host:
            def owner(self) -> Any:
                return types.SimpleNamespace(session_id=sid)

            def stock_compressor(self) -> Any:
                return fake_stock

        engine.bind_host(_Host())

        # Case 1: summary fallback used -> must reject fallback and return original unchanged, no count.
        out = engine.compress(msgs, current_tokens=900000, force=True)
        self.assertEqual([m["content"] for m in out], [m["content"] for m in original_copy], "fallback rows must not replace original messages")
        self.assertEqual(engine.compression_count, 0)

        # Case 2: aborted -> must not count.
        fake_stock._last_summary_fallback_used = False
        fake_stock._last_compress_aborted = True
        engine._official_backoff_until = 0.0
        engine.compress(msgs, current_tokens=900000, force=True)
        self.assertEqual(engine.compression_count, 0)

        # Case 3: refused would grow -> must not count.
        fake_stock._last_compress_aborted = False
        fake_stock._last_compress_refused_would_grow = True
        engine._official_backoff_until = 0.0
        engine.compress(msgs, current_tokens=900000, force=True)
        self.assertEqual(engine.compression_count, 0)

        # Case 4: unchanged rows list (salvage returning identical items) -> must not count.
        class _IdentStock(_FakeStock):
            def compress(self, send_msgs: list[dict[str, Any]], **kwargs: Any) -> list[dict[str, Any]]:
                return [dict(m) for m in send_msgs]

        ident_stock = _IdentStock()
        ident_stock._last_summary_fallback_used = False

        class _Host2(_Host):
            def stock_compressor(self) -> Any:
                return ident_stock

        engine.bind_host(_Host2())
        engine._official_backoff_until = 0.0
        engine.compress(msgs, current_tokens=900000, force=True)
        self.assertEqual(engine.compression_count, 0)

        # Case 5: genuine LLM summary success -> must count once and persist.
        class _GoodStock(_FakeStock):
            def __init__(self) -> None:
                super().__init__()
                self._last_summary_fallback_used = False

            def compress(self, send_msgs: list[dict[str, Any]], **kwargs: Any) -> list[dict[str, Any]]:
                return [{"role": "user", "content": "Real LLM summary"}] + list(send_msgs[-4:])

        good_stock = _GoodStock()

        class _Host3(_Host):
            def stock_compressor(self) -> Any:
                return good_stock

        engine.bind_host(_Host3())
        engine._official_backoff_until = 0.0
        out = engine.compress(msgs, current_tokens=900000, force=True)
        self.assertIn("Real LLM summary", _all_text(out))
        self.assertEqual(engine.compression_count, 1)
        state_path = shadow / sid / "state.json"
        self.assertTrue(state_path.is_file())
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["counters"]["compression_count"], 1)

    def test_l4_success_refreshes_panel_status_and_stale_instance_reads_disk(self) -> None:
        """Regression: L4 success must refresh panel-status.json immediately, and a
        fresh instance with a stale in-memory counter must increment from disk."""
        engine, shadow, sid, msgs = self._make_l3_session()

        class _GoodStock:
            def compress(self, send_msgs: list[dict[str, Any]], **kwargs: Any) -> list[dict[str, Any]]:
                return [{"role": "user", "content": "Real LLM summary"}] + list(send_msgs[-4:])

        class _Host:
            def owner(self) -> Any:
                return types.SimpleNamespace(session_id=sid)

            def stock_compressor(self) -> Any:
                return _GoodStock()

        engine.bind_host(_Host())
        engine.select_context(msgs)
        out = engine.compress(msgs, current_tokens=900000, force=True)
        self.assertIn("Real LLM summary", _all_text(out))
        self.assertEqual(engine.compression_count, 1)

        state_path = shadow / sid / "state.json"
        panel_path = shadow / sid / "panel-status.json"
        self.assertTrue(state_path.is_file())
        self.assertEqual(json.loads(state_path.read_text(encoding="utf-8"))["counters"]["compression_count"], 1)
        # Dashboard reads panel-status.json first: it must already show 1.
        self.assertTrue(panel_path.is_file(), f"expected panel-status.json at {panel_path}")
        self.assertEqual(json.loads(panel_path.read_text(encoding="utf-8"))["compression_count"], 1)

        # One-shot /compress on a fresh instance whose in-memory counter is stale.
        stale = LiveCompactEngine(config={
            "shadow_dir": str(shadow),
            "shadow_max_mb": 64,
            "engine_mode": "cloud",
            "enabled": True,
        })
        stale.on_session_start(sid, hermes_home=str(shadow.parent / "hermes_home"))
        stale.compression_count = 0  # simulate an un-restored temporary instance
        stale.bind_host(_Host())
        stale._official_backoff_until = 0.0
        out2 = stale.compress(msgs, current_tokens=900000, force=True)
        self.assertIn("Real LLM summary", _all_text(out2))
        self.assertEqual(stale.compression_count, 2, "stale instance must increment from disk, not overwrite with 1")
        self.assertEqual(json.loads(state_path.read_text(encoding="utf-8"))["counters"]["compression_count"], 2)
        self.assertEqual(json.loads(panel_path.read_text(encoding="utf-8"))["compression_count"], 2)

    def test_fold_rejects_bad_anchor_or_cross_boundary_without_corruption(self) -> None:
        engine, shadow, sid, msgs = self._make_l3_session()
        # Obtain a valid g label from notice first so we can also test valid-anchor + bad-text.
        proj0 = engine.select_context(msgs)
        self.assertIsNotNone(proj0)
        assert proj0 is not None
        notice = message_text(proj0[-1].get("content"))
        g_match = re.search(r"g\d{4}", notice)
        valid_g = g_match.group(0) if g_match else "g0001"

        before_spans = engine.get_status()["active_spans"]

        # 1. Nonexistent start_id -> error, no state corruption.
        r1 = json.loads(engine.handle_tool_call(
            "live_compact_context",
            {"action": "fold", "changes": [{"start_id": "g9999", "text": "Valid summary text here."}]},
            messages=msgs,
        ))
        self.assertIn("error", r1)
        self.assertEqual(engine.get_status()["active_spans"], before_spans)

        # 2. Empty string text -> error, no state corruption.
        r2 = json.loads(engine.handle_tool_call(
            "live_compact_context",
            {"action": "fold", "changes": [{"start_id": valid_g, "text": ""}]},
            messages=msgs,
        ))
        self.assertIn("error", r2)
        self.assertEqual(engine.get_status()["active_spans"], before_spans)

        # 3. Cross-boundary fold (across a real user message -> different runs) -> rejected.
        cross_msgs: list[dict[str, Any]] = [{"role": "user", "content": "Phase one task"}]
        for i in range(1, 11):
            body = f"StageOneTokenAlpha detail {i}\n" * 200
            cross_msgs.extend(make_round(i, len(body), body=body))
        cross_msgs.append({"role": "user", "content": "Phase two task (boundary)"})
        for i in range(11, 21):
            body = f"StageTwoTokenBeta detail {i}\n" * 200
            cross_msgs.extend(make_round(i, len(body), body=body))
        assert_tool_pairs_valid(cross_msgs)

        engine.select_context(cross_msgs)  # populate grants/labels
        find_json = engine.handle_tool_call(
            "live_compact_context",
            {"action": "find", "queries": ["StageOneTokenAlpha", "StageTwoTokenBeta"]},
            messages=cross_msgs,
        )
        find_data = json.loads(find_json)
        ids = [item["id"] for item in find_data.get("results", []) if isinstance(item, dict) and "id" in item]
        if len(ids) >= 2 and ids[0] != ids[-1]:
            spans_before_cross = engine.get_status()["active_spans"]
            rc = json.loads(engine.handle_tool_call(
                "live_compact_context",
                {"action": "fold", "changes": [{"start_id": ids[0], "end_id": ids[-1], "text": "Cross boundary summary."}]},
                messages=cross_msgs,
            ))
            self.assertIn("error", rc, f"cross-user boundary fold should be rejected, got {rc}")
            self.assertEqual(engine.get_status()["active_spans"], spans_before_cross)
            nxt = engine.select_context(cross_msgs)
            self.assertIsNotNone(nxt)
            assert_tool_pairs_valid(nxt)

        after = engine.select_context(msgs)
        self.assertIsNotNone(after)
        assert after is not None
        assert_tool_pairs_valid(after)
        self.assertEqual(engine.get_status()["active_spans"], before_spans)

    def test_fold_delete_text_null_is_reversible(self) -> None:
        engine, shadow, sid, msgs = self._make_l3_session()
        result = _drive_until_notice(engine, msgs)
        self.assertIsNotNone(result)
        assert result is not None
        notice = message_text(result[-1].get("content"))
        self.assertIn("<live_compact_notice>", notice)
        m = re.search(r"-\s*(g\d{4})(?:\.\.(g\d{4}))?", notice)
        self.assertIsNotNone(m)
        assert m is not None
        start_id = m.group(1)

        fold_json = engine.handle_tool_call(
            "live_compact_context",
            {"action": "fold", "changes": [{"start_id": start_id, "text": None}]},
            messages=msgs,
        )
        data = json.loads(fold_json)
        self.assertIsInstance(data, dict)
        self.assertNotIn("error", data, f"text=null fold failed: {data}")
        self.assertIn("folded", data)
        fid = str(data["folded"][0])

        next_proj = engine.select_context(msgs)
        self.assertIsNotNone(next_proj)
        assert next_proj is not None
        assert_tool_pairs_valid(next_proj)
        full_text = _all_text(next_proj)
        self.assertIn("<live_compact_deleted/>", full_text)
        self.assertIn("fold:", full_text)
        self.assertNotIn("Result 1 line 0", full_text)

        # Reversible: read back the deleted original transcript via fold:<id>.
        read_json = engine.handle_tool_call(
            "live_compact_context",
            {"action": "read", "target": f"fold:{fid}", "offset": 1, "limit": 80},
            messages=msgs,
        )
        read_data = json.loads(read_json)
        self.assertNotIn("error", read_data)
        combined = "\n".join(str(r.get("text", "")) for r in read_data.get("lines", []))
        self.assertIn("Result 1 line", combined)

    def test_find_tool_returns_matches(self) -> None:
        engine, _, _ = self.make_engine({
            "ingress_offload": False,
            "local_cut": False,
            "stage_fold": False,
            "keep_rounds": 3,
        })
        secret = "ZebraSecretToken123"
        msgs: list[dict[str, Any]] = [{"role": "user", "content": "Search old tool outputs."}]
        for i in range(1, 7):
            extra = f" ... special credential value {secret} end marker ..." if i == 1 else ""
            body = (f"Output chunk for step {i} regular log content abcdefghijklmno{extra}\n") * 60
            msgs.extend(make_round(i, len(body), body=body))
        assert_tool_pairs_valid(msgs)

        out = engine.handle_tool_call(
            "live_compact_context",
            {"action": "find", "queries": [secret]},
            messages=msgs,
        )
        self.assertIsInstance(out, str)
        data = json.loads(out)
        self.assertIsInstance(data, dict)
        self.assertNotIn("error", data)
        results = data.get("results")
        self.assertIsInstance(results, list)
        self.assertGreaterEqual(len(results), 1, f"expected find matches for {secret}, got {data}")
        first = results[0]
        self.assertIn("id", first)
        self.assertIn("cue", first)
        self.assertIsInstance(first["id"], str)
        self.assertIn(secret, str(first["cue"]))


# ---------------------------------------------------------------------------
# E. L4 official fallback & safety
# ---------------------------------------------------------------------------
class OfficialTests(_BaseTestCase):
    @staticmethod
    def _make_mock_host(stock: Any, session_id: str = "mock_sess") -> Any:
        owner = types.SimpleNamespace(session_id=session_id)

        class _Host:
            def owner(self) -> Any:
                return owner

            def stock_compressor(self) -> Any:
                return stock

        return _Host()

    def test_should_compress_threshold(self) -> None:
        engine, _, _ = self.make_engine({"threshold_percent": 0.8, "threshold_tokens": 0})
        engine.update_model("m", 200000)
        self.assertEqual(engine.threshold_tokens, 160000)
        self.assertFalse(engine.should_compress(prompt_tokens=150000))
        self.assertTrue(engine.should_compress(prompt_tokens=170000))
        # Also works with no-arg fallback to last_prompt_tokens after update_from_response.
        engine.update_from_response({"prompt_tokens": 175000, "completion_tokens": 100, "total_tokens": 175100})
        self.assertTrue(engine.should_compress())

    def test_compress_delegates_to_stock_with_raw_restore_and_pointer(self) -> None:
        engine, shadow, sid = self.make_engine({"restore_raw_for_official": True})
        engine.update_model("m", 200000)

        secret_marker = "MIDLOG_UNIQUE_SENTINEL_77ZZ"
        lines = [f"log line {i:04d} standard build output detail abcdefghijklmno" for i in range(1, 601)]
        lines[300] = f"log line 0301 carries {secret_marker} which must be in verbatim archive"
        raw_text = "\n".join(lines)
        pair = make_round(50, len(raw_text), tool_name="bash", body=raw_text)
        tc_id = pair[1]["tool_call_id"]

        current_msgs = engine.select_context(pair)
        self.assertIsNotNone(current_msgs)
        assert current_msgs is not None
        preview_card = _tool_content(current_msgs, tc_id)
        self.assertIsNotNone(preview_card)
        assert preview_card is not None
        self.assertIn("[shadow:ingress:", preview_card)
        self.assertNotIn(secret_marker, preview_card, "sanity: preview card must omit mid-log sentinel")

        captured: dict[str, Any] = {}

        class FakeStock:
            def compress(self, send_msgs: list[dict[str, Any]], **kwargs: Any) -> list[dict[str, Any]]:
                captured["send_msgs"] = copy.deepcopy(send_msgs)
                captured["kwargs"] = kwargs
                return [{"role": "user", "content": "Official summary text"}]

        engine.bind_host(self._make_mock_host(FakeStock(), sid))
        out = engine.compress(current_msgs)

        self.assertIsInstance(out, list)
        joined = _all_text(out)
        self.assertIn("Official summary text", joined)
        self.assertIn("[shadow:official:", joined)

        # FakeStock must have received the RESTORED raw full tool output, not the L1 preview.
        self.assertIn("send_msgs", captured, "stock.compress should have been called")
        sent_tool = _tool_content(captured["send_msgs"], tc_id)
        self.assertEqual(sent_tool, raw_text, "stock compressor must see restored raw tool output")

        m = re.search(r"\[shadow:official:([A-Za-z0-9_-]+)\]", joined)
        self.assertIsNotNone(m, f"official pointer id not found in {joined[:400]}")
        assert m is not None
        off_id = m.group(1)

        read_json = engine.handle_tool_call(
            "live_compact_context",
            {"action": "read", "target": f"official:{off_id}", "query": secret_marker},
            messages=current_msgs,
        )
        read_data = json.loads(read_json)
        self.assertNotIn("error", read_data)
        combined = "\n".join(str(r.get("text", "")) for r in read_data.get("lines", []))
        self.assertIn(secret_marker, combined)
        # Also verify direct line-range read around line 301 reaches it.
        read_range = json.loads(engine.handle_tool_call(
            "live_compact_context",
            {"action": "read", "target": f"official:{off_id}#L295-L310"},
            messages=current_msgs,
        ))
        range_text = "\n".join(str(r.get("text", "")) for r in read_range.get("lines", []))
        self.assertIn(secret_marker, range_text)

    def test_compress_stock_failure_failsafe_returns_original_and_cooldown(self) -> None:
        engine, _, sid = self.make_engine()
        engine.update_model("m", 200000)

        class BrokenStock:
            def compress(self, send_msgs: list[dict[str, Any]], **kwargs: Any) -> Any:
                raise RuntimeError("boom")

        engine.bind_host(self._make_mock_host(BrokenStock(), sid))
        msgs = [
            {"role": "user", "content": "do work"},
            *make_round(60, 8000),
        ]
        snapshot = copy.deepcopy(msgs)

        out = engine.compress(msgs)
        self.assertIsInstance(out, list)
        self.assertEqual(out, msgs, "compress must fail-safe to original messages on stock RuntimeError")
        self.assertEqual(msgs, snapshot, "failed compress must not mutate caller messages")

        # 30-second failure cooldown suppresses should_compress even for huge token counts.
        self.assertFalse(engine.should_compress(999999))
        self.assertFalse(engine.should_compress(200000))

    def test_select_context_exception_never_leaks_bad_output(self) -> None:
        engine, _, _ = self.make_engine({"local_cut": True, "stage_fold": True})
        msgs = [
            {"role": "user", "content": "simulate disk failure"},
            *make_round(70, 40000),
        ]
        snapshot = copy.deepcopy(msgs)

        class BrokenStore:
            def __getattr__(self, name: str) -> Any:
                def _boom(*args: Any, **kwargs: Any) -> Any:
                    raise OSError(f"simulated disk failure in {name}")
                return _boom

        engine._store = BrokenStore()  # type: ignore[assignment]
        try:
            out = engine.select_context(msgs)
        except Exception as exc:  # pragma: no cover - failure path assertion
            self.fail(f"select_context leaked exception on store failure: {exc!r}")

        if out is not None:
            self.assertIsInstance(out, list)
            assert_tool_pairs_valid(out)
            self.assertTrue(all(isinstance(m, dict) for m in out))
        # Input list itself is never truncated or corrupted.
        self.assertEqual(msgs, snapshot)
        self.assertEqual(msgs[2]["content"], snapshot[2]["content"])

    def test_prune_tool_results_only_noop_and_persistence_across_restart(self) -> None:
        cfg = {
            "local_cut": False,
            "stage_fold": False,
            "ingress_offload": True,
        }
        engine, shadow, sid = self.make_engine(cfg)
        msgs = make_round(80, 30000, tool_name="bash", user_text="run analysis")
        snapshot = copy.deepcopy(msgs)

        # prune_tool_results_only is a no-op so persisted history is never rewritten.
        ret = engine.prune_tool_results_only(msgs)
        self.assertIsInstance(ret, tuple)
        self.assertEqual(len(ret), 2)
        self.assertEqual(ret[1], 0)
        self.assertEqual(ret[0], msgs)
        self.assertEqual(msgs, snapshot)

        proj1 = engine.select_context(msgs)
        self.assertIsNotNone(proj1)
        assert proj1 is not None
        card1 = _tool_content(proj1, "call_80_0")
        self.assertIsNotNone(card1)
        assert card1 is not None and "[shadow:ingress:" in card1

        state_path = shadow / sid / "state.json"
        self.assertTrue(state_path.is_file(), f"expected persisted state.json at {state_path}")
        state_data = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertIn("tool_cards", state_data)

        # Simulate process restart: fresh engine instance pointed at same shadow_dir + session_id.
        engine2 = LiveCompactEngine(config={**cfg, "shadow_dir": str(shadow)})
        engine2.on_session_start(sid, hermes_home=str(shadow.parent / "hermes_home"))
        proj2 = engine2.select_context(msgs)
        self.assertIsNotNone(proj2)
        assert proj2 is not None
        assert_tool_pairs_valid(proj2)

        card2 = _tool_content(proj2, "call_80_0")
        self.assertEqual(card2, card1, "restored engine should reproduce identical L1 card from state.json")
        self.assertLess(estimate_list_tokens(proj2), estimate_list_tokens(msgs) * 0.5)


# ---------------------------------------------------------------------------
# F. L4 compression_count persistence (state.json + panel-status.json sync)
# ---------------------------------------------------------------------------
class L4CounterPersistenceTests(_BaseTestCase):
    """Regression: a successful L4 compress must persist +1 to BOTH on-disk
    counters, and a clone_for_agent() temporary instance must base its
    persisted increment on the disk-latest value, not its stale in-memory
    snapshot. Rejected (Strict L4 gate) compresses must move neither file."""

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any]:
        assert path.is_file(), f"expected persisted file at {path}"
        data = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(data, dict), f"expected JSON object at {path}, got {type(data)!r}"
        return data

    def _disk_counts(self, shadow: Path, sid: str) -> tuple[int, int]:
        """Return (state.json counters.compression_count, panel-status.json compression_count)."""
        state = self._read_json(shadow / sid / "state.json")
        panel = self._read_json(shadow / sid / "panel-status.json")
        return (
            state["counters"]["compression_count"],
            panel["compression_count"],
        )

    @staticmethod
    def _good_stock() -> Any:
        class _GoodStock:
            def __init__(self) -> None:
                self._last_summary_fallback_used = False
                self._last_compress_aborted = False
                self._last_compress_refused_would_grow = False

            def compress(self, send_msgs: list[dict[str, Any]], **kwargs: Any) -> list[dict[str, Any]]:
                return [{"role": "user", "content": "Real LLM summary"}] + list(send_msgs[-4:])

        return _GoodStock()

    def _bind_good_stock(self, engine: LiveCompactEngine, sid: str) -> Any:
        stock = self._good_stock()
        engine.bind_host(OfficialTests._make_mock_host(stock, sid))
        return stock

    @staticmethod
    def _msgs() -> list[dict[str, Any]]:
        msgs: list[dict[str, Any]] = [{"role": "user", "content": "Persist L4 counter test."}]
        for i in range(1, 4):
            msgs.extend(make_round(i, 8000))
        assert_tool_pairs_valid(msgs)
        return msgs

    def test_compress_success_syncs_state_and_panel_status_counts(self) -> None:
        """Successful compress: state.json and panel-status.json both +1 (twice)."""
        engine, shadow, sid = self.make_engine()
        msgs = self._msgs()
        self.assertEqual(engine.compression_count, 0)
        # on_session_start already wrote a panel-status.json snapshot at 0.
        self.assertEqual(self._read_json(shadow / sid / "panel-status.json")["compression_count"], 0)

        self._bind_good_stock(engine, sid)
        out = engine.compress(msgs, current_tokens=900000, force=True)
        self.assertIn("Real LLM summary", _all_text(out))
        self.assertEqual(engine.compression_count, 1)
        self.assertEqual(
            self._disk_counts(shadow, sid), (1, 1),
            "after 1st successful compress, state.json and panel-status.json must both be 1",
        )

        engine._official_backoff_until = 0.0
        out2 = engine.compress(msgs, current_tokens=900000, force=True)
        self.assertIn("Real LLM summary", _all_text(out2))
        self.assertEqual(engine.compression_count, 2)
        self.assertEqual(
            self._disk_counts(shadow, sid), (2, 2),
            "after 2nd successful compress, state.json and panel-status.json must both be 2",
        )

    def test_clone_compress_increments_from_disk_latest_not_stale_memory(self) -> None:
        """Clone compresses after the original advanced the disk count: disk = disk_latest + 1."""
        engine, shadow, sid = self.make_engine()
        msgs = self._msgs()
        self._bind_good_stock(engine, sid)

        out = engine.compress(msgs, current_tokens=900000, force=True)
        self.assertIn("Real LLM summary", _all_text(out))
        self.assertEqual(self._read_json(shadow / sid / "state.json")["counters"]["compression_count"], 1)

        # Temporary one-shot instance (e.g. manual /compress), snapshot taken at count 1.
        clone = engine.clone_for_agent()
        self.assertIsNot(clone, engine)
        self.assertEqual(clone.compression_count, 1)

        # Original session advances the disk counter while the clone is stale.
        engine._official_backoff_until = 0.0
        engine.compress(msgs, current_tokens=900000, force=True)
        self.assertEqual(engine.compression_count, 2)
        self.assertEqual(self._read_json(shadow / sid / "state.json")["counters"]["compression_count"], 2)
        self.assertEqual(clone.compression_count, 1, "precondition: clone memory must still be stale at 1")

        # Clone's successful compress must persist disk_latest (2) + 1 = 3,
        # not overwrite the disk with its stale in-memory 1 + 1 = 2.
        clone._official_backoff_until = 0.0
        out_clone = clone.compress(msgs, current_tokens=900000, force=True)
        self.assertIn("Real LLM summary", _all_text(out_clone))
        self.assertEqual(
            self._disk_counts(shadow, sid), (3, 3),
            "clone compress must persist disk-latest + 1 (3) in both state.json and panel-status.json",
        )

    def test_strict_gate_rejections_do_not_move_state_or_panel_counts(self) -> None:
        """fallback / aborted / would-grow / unchanged_rows: in-memory and on-disk counts stay 0."""
        engine, shadow, sid = self.make_engine()
        msgs = self._msgs()
        # Establish both on-disk files at a known baseline of 0.
        engine.on_turn_complete(msgs, usage=None)
        self.assertEqual(self._disk_counts(shadow, sid), (0, 0))
        self.assertEqual(engine.compression_count, 0)

        def _make_stock(*, fallback: bool, aborted: bool, would_grow: bool, unchanged: bool) -> Any:
            class _GateStock:
                def __init__(self) -> None:
                    self._last_summary_fallback_used = fallback
                    self._last_compress_aborted = aborted
                    self._last_compress_refused_would_grow = would_grow

                def compress(self, send_msgs: list[dict[str, Any]], **kwargs: Any) -> list[dict[str, Any]]:
                    if unchanged:
                        return [dict(m) for m in send_msgs]
                    if fallback:
                        return list(send_msgs) + [{"role": "system", "content": "Static fallback summary row (huge)"}]
                    return [{"role": "user", "content": "Rejected summary that must not count"}]

            return _GateStock()

        cases = [
            ("fallback", dict(fallback=True, aborted=False, would_grow=False, unchanged=False)),
            ("aborted", dict(fallback=False, aborted=True, would_grow=False, unchanged=False)),
            ("would_grow", dict(fallback=False, aborted=False, would_grow=True, unchanged=False)),
            ("unchanged_rows", dict(fallback=False, aborted=False, would_grow=False, unchanged=True)),
        ]
        for name, flags in cases:
            with self.subTest(case=name):
                engine.bind_host(OfficialTests._make_mock_host(_make_stock(**flags), sid))
                engine._official_backoff_until = 0.0
                out = engine.compress(msgs, current_tokens=900000, force=True)
                self.assertEqual(out, msgs, f"{name}: rejected compress must return original messages unchanged")
                self.assertEqual(engine.compression_count, 0, f"{name}: in-memory count must stay 0")
                self.assertEqual(
                    self._disk_counts(shadow, sid), (0, 0),
                    f"{name}: state.json and panel-status.json counts must stay 0",
                )


class WindowScalingTests(_BaseTestCase):
    """Window-proportional L2 thresholds, braking margin, pressure zone and L3 ratios."""

    def _engine_with_window(self, ctx_len: int, threshold_percent: float = 0.8,
                            cfg: dict[str, Any] | None = None) -> LiveCompactEngine:
        engine, _shadow, _sid = self.make_engine(cfg)
        engine.update_model("test-model", ctx_len)
        engine.threshold_percent = threshold_percent
        engine.threshold_tokens = int(ctx_len * threshold_percent)
        return engine

    def test_l2_thresholds_scale_with_window(self) -> None:
        e200 = self._engine_with_window(200_000)
        lo, te = e200._effective_l2_thresholds()
        self.assertEqual(lo, 48_000)
        self.assertEqual(te, 20_000)

        e1m = self._engine_with_window(1_048_576)
        usable = e1m._usable_window()
        self.assertEqual(usable, int(1_048_576 * 0.8))
        lo1, te1 = e1m._effective_l2_thresholds()
        self.assertAlmostEqual(lo1, int(0.30 * usable), delta=2)
        self.assertGreater(te1, 20_000)
        self.assertLess(te1, lo1)

    def test_big_gate_defaults_to_usable_window_and_explicit_wins(self) -> None:
        e1m = self._engine_with_window(1_048_576)
        self.assertEqual(e1m._effective_big_gate(), e1m._usable_window())

        e_explicit = self._engine_with_window(1_048_576, cfg={"big_gate": 650_000})
        self.assertEqual(e_explicit._effective_big_gate(), 650_000)

    def test_explicit_l2_min_tokens_overrides_ratio(self) -> None:
        engine = self._engine_with_window(1_048_576, cfg={"l2_min_tokens": 48_000})
        lo, _te = engine._effective_l2_thresholds()
        self.assertEqual(lo, 48_000)
        # Explicit override must NOT be raised by the ratio formula.
        self.assertLess(lo, int(0.30 * engine._usable_window()))

    def test_braking_margin_band_and_pressure_zone(self) -> None:
        engine = self._engine_with_window(1_048_576)
        usable = engine._usable_window()
        margin = engine._braking_margin(usable)
        self.assertGreaterEqual(margin, 12_000)
        self.assertLessEqual(margin, 24_000)

        # Below pressureStart: not pressure, not urgent.
        engine._note_pressure_measurement(usable - margin - 1000)
        engine._call_idx = 100
        st = engine._pressure()
        self.assertFalse(st["pressure"])
        self.assertFalse(engine._urgent_due(usable, st["latest"], margin))

        # Inside the pressure zone: pressure True, urgent due (forced release).
        engine._note_pressure_measurement(usable - margin + 500)
        st2 = engine._pressure()
        self.assertTrue(st2["pressure"])
        self.assertTrue(engine._urgent_due(usable, st2["latest"], margin))

        # Urgent is throttled for urgent_gap_calls steps after being due.
        engine._last_urgent_call = 100
        engine._call_idx = 101
        self.assertFalse(engine._urgent_due(usable, st2["latest"], margin))
        engine._call_idx = 105
        self.assertTrue(engine._urgent_due(usable, st2["latest"], margin))

    def test_fold_relief_and_occupancy_scale(self) -> None:
        e200 = self._engine_with_window(200_000)
        u200 = e200._usable_window()
        self.assertEqual(e200._fold_min_relief(u200), min(int(0.20 * u200), 12_000))
        occ200 = e200._fold_occupancy_floor(u200)
        self.assertEqual(occ200, min(int(0.45 * u200), 96_000, 16_000 + int(0.08 * u200)))

        e1m = self._engine_with_window(1_048_576)
        u1m = e1m._usable_window()
        # clamp(fold_relief_min=12k, fold_relief_max=32k, 0.04*u) then capped by 0.20*u
        self.assertEqual(e1m._fold_min_relief(u1m), min(int(0.20 * u1m), max(12_000, min(32_000, int(0.04 * u1m)))))
        self.assertEqual(e1m._fold_occupancy_floor(u1m), min(96_000, 16_000 + int(0.08 * u1m)))

    def test_tool_schema_documents_arguments(self) -> None:
        engine, _shadow, _sid = self.make_engine()
        schema = engine.get_tool_schemas()[0]
        props = schema["parameters"]["properties"]
        for key in ("target", "offset", "limit", "column", "query", "queries"):
            self.assertTrue(props[key].get("description"), f"{key} missing description")
        self.assertIn("#LA-LB", props["target"]["description"])
        self.assertIn("fold:index", props["target"]["description"])
        self.assertIn("line", props["offset"]["description"].lower())
        self.assertIn("character", props["column"]["description"].lower())
        ch = props["changes"]["items"]["properties"]
        for key in ("start_id", "end_id", "text", "override"):
            self.assertTrue(ch[key].get("description"), f"changes.{key} missing description")
        self.assertIn("null", ch["text"]["description"].lower())

    def test_system_section_has_l1_readback_rule(self) -> None:
        from live_compact import LIVE_COMPACT_SYSTEM_SECTION  # type: ignore

        low = LIVE_COMPACT_SYSTEM_SECTION.lower()
        self.assertIn("ingress preview", low)
        self.assertTrue("action=\"read\"" in low or "action='read'" in low)
        self.assertIn("next_args", low)
        self.assertIn("column", low)


class ReadNextArgsTests(unittest.TestCase):
    def test_next_args_includes_offset_and_column(self) -> None:
        from live_compact.archive import paginate_text

        long_line = "x" * 200 + "NEEDLE" + "y" * 12000
        page = paginate_text(long_line, offset=1, limit=5, query="NEEDLE", max_chars=2000)
        if page.get("nextOffset") is not None:
            na = page.get("next_args") or {}
            self.assertEqual(na.get("offset"), page["nextOffset"])
            if page.get("nextColumn") is not None:
                self.assertEqual(na.get("column"), page["nextColumn"])
            self.assertIn("next_args", (page.get("hint") or ""))


class UpstreamSyncTests(_BaseTestCase):
    """usable_window_cap (penroUsableWindow) and upstream one-invitation-per-step notice timing."""

    def _engine(self, ctx_len: int, cfg: dict[str, Any] | None = None) -> LiveCompactEngine:
        engine, _shadow, _sid = self.make_engine(cfg)
        engine.update_model("test-model", ctx_len)
        engine.threshold_percent = 0.8
        engine.threshold_tokens = int(ctx_len * 0.8)
        return engine

    def test_usable_window_cap_shifts_usable_not_l4(self) -> None:
        e = self._engine(524_288, {"usable_window_cap": 300_000})
        self.assertEqual(e._usable_window(), 300_000)
        # L4 threshold untouched by the cap
        self.assertEqual(e.threshold_tokens, int(524_288 * 0.8))
        # big_gate auto follows the capped usable window
        self.assertEqual(e._effective_big_gate(), 300_000)
        lo, _te = e._effective_l2_thresholds()
        self.assertAlmostEqual(lo, int(0.30 * 300_000), delta=2)
        self.assertEqual(e._pressure()["usable"], 300_000)

        e2 = self._engine(524_288, {"usable_window_cap": 900_000})
        self.assertEqual(e2._usable_window(), int(524_288 * 0.8))

    def _l3_session(self, **over: Any):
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
        msgs: list[dict[str, Any]] = [{"role": "user", "content": "Implement caching layer and tests."}]
        for i in range(1, 21):
            msgs.extend(make_round(i, 6000))
        assert_tool_pairs_valid(msgs)
        return engine, msgs

    @staticmethod
    def _has_notice(proj: Any) -> bool:
        return bool(proj) and "<live_compact_notice>" in message_text(proj[-1].get("content"))

    def test_notice_once_per_step_no_routine_reminder_and_ignore_backoff(self) -> None:
        engine, msgs = self._l3_session()
        _ensure_final_text_tail(msgs)
        r1 = engine.select_context(msgs)
        self.assertTrue(self._has_notice(r1))
        self.assertEqual(engine.notice_count, 1)

        # next request inside the same grant window: no reminder, no new count
        r2 = engine.select_context(msgs)
        self.assertFalse(self._has_notice(r2))
        self.assertEqual(engine.notice_count, 1)

        # following request: grant expired unused -> ignore streak + backoff, still no notice
        r3 = engine.select_context(msgs)
        self.assertFalse(self._has_notice(r3))
        self.assertEqual(engine.notice_count, 1)
        self.assertEqual(engine._ignore_streak, 1)

        # cooldown was fold_cooldown_calls(=1) * 2^0 = 1 call -> next call may invite again
        r4 = engine.select_context(msgs)
        self.assertTrue(self._has_notice(r4))
        self.assertEqual(engine.notice_count, 2)

    def test_unattachable_notice_not_counted(self) -> None:
        engine, msgs = self._l3_session()
        proj = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "ok"}]
        self.assertFalse(engine._notice_attachable(proj))
        out = engine._maybe_stage_fold_notice(msgs, proj)
        self.assertIs(out, proj) if out is proj else self.assertEqual(out, proj)
        self.assertEqual(engine.notice_count, 0)
        self.assertEqual(engine._next_invite_call, 0)
        self.assertTrue(engine._notice_attachable([{"role": "tool", "content": "x", "tool_call_id": "c1"}]))
        self.assertTrue(engine._notice_attachable([{"role": "user", "content": "hi"}]))


if __name__ == "__main__":
    unittest.main()
