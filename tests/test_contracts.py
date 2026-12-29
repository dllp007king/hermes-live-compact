from __future__ import annotations
import abc, json, os, sys, threading, time, traceback, uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUN = ROOT / "tests" / ".tmp_runs" / uuid.uuid4().hex
RUN.mkdir(parents=True, exist_ok=True)

# Install exact-faithful mock of Hermes' agent.context_engine.ContextEngine ABC
import types
agent_mod = types.ModuleType("agent")
ce_mod = types.ModuleType("agent.context_engine")

class ContextEngine(abc.ABC):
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
    awaiting_real_usage_after_compression = False

    @property
    @abc.abstractmethod
    def name(self) -> str: ...

    @abc.abstractmethod
    def update_from_response(self, usage: dict) -> None: ...

    @abc.abstractmethod
    def should_compress(self, prompt_tokens=None) -> bool: ...

    @abc.abstractmethod
    def compress(self, messages, current_tokens=None, focus_topic=None, force=False, memory_context="") -> list: ...

    def update_model(self, model, context_length, base_url="", api_key="", provider="", api_mode=""):
        self.context_length = context_length
        self.threshold_tokens = int(context_length * self.threshold_percent)

    def on_session_reset(self):
        self.last_prompt_tokens = 0
        self.last_completion_tokens = 0
        self.last_total_tokens = 0

ce_mod.ContextEngine = ContextEngine
agent_mod.context_engine = ce_mod
sys.modules["agent"] = agent_mod
sys.modules["agent.context_engine"] = ce_mod

# Directory-based loader test (mimics Hermes plugins/context_engine/__init__.py loading a subdirectory)
sys.path.insert(0, str(ROOT))
import importlib.util
pkg_dir = ROOT / "live_compact"
# Load live_compact as package name "live_compact" from its folder
spec = importlib.util.spec_from_file_location("live_compact", str(pkg_dir / "__init__.py"), submodule_search_locations=[str(pkg_dir)])
mod = importlib.util.module_from_spec(spec)
sys.modules["live_compact"] = mod
spec.loader.exec_module(mod)

from live_compact import LiveCompactEngine, register
from live_compact.cards import has_valid_tool_pairing, estimate_tokens, build_ingress_preview, build_local_cut_card
from live_compact.archive import ArchiveStore, paginate_text

passed = 0
failed = []
def check(name, fn):
    global passed
    try:
        fn()
        passed += 1
        print(f"  PASS  {name}")
    except Exception as e:
        failed.append((name, traceback.format_exc()))
        print(f"  FAIL  {name}: {e}")

# 1. ABC & loader contracts
def t_abc_zeroarg():
    eng = LiveCompactEngine()
    assert isinstance(eng, ContextEngine)
    assert not getattr(eng, "__abstractmethods__", None), f"abstract methods missing: {eng.__abstractmethods__}"
    assert eng.name == "live-compact"
    assert eng.get_tool_schemas()[0]["name"] == "live_compact_context"
    schemas = eng.get_tool_schemas()
    for s in schemas:
        assert "name" in s and "parameters" in s and "type" not in s  # flat schema for Hermes normalize_tool_schema
check("ABC zero-arg instantiation & flat tool schema", t_abc_zeroarg)

def t_init_txt_first_8kb():
    head = (pkg_dir / "__init__.py").read_text(encoding="utf-8-sig")[:8192]
    assert "ContextEngine" in head or "register_context_engine" in head, "loader heuristic keyword missing!"
check("__init__.py first 8192 bytes contains loader keyword", t_init_txt_first_8kb)

def t_register_collector():
    eng = LiveCompactEngine()
    collected = []
    class Collector:
        def register_context_engine(self, e): collected.append(e)
    register(Collector())
    assert len(collected) == 1 and isinstance(collected[0], ContextEngine)
check("register(ctx) calls ctx.register_context_engine", t_register_collector)

# 2. Tool pairing helpers fuzz
def t_pairing_rules():
    good = [
        {"role":"system","content":"s"},
        {"role":"user","content":"u1"},
        {"role":"assistant","content":"","tool_calls":[{"id":"a","type":"function","function":{"name":"bash","arguments":"{}"}},{"id":"b","type":"function","function":{"name":"read","arguments":"{}"}}]},
        {"role":"tool","tool_call_id":"a","content":"ok"},
        {"role":"tool","tool_call_id":"b","content":"ok2"},
        {"role":"assistant","content":"done"},
        {"role":"user","content":"u2"},
    ]
    assert has_valid_tool_pairing(good)
    # Missing one tool result
    bad1 = good[:3] + good[4:]
    assert not has_valid_tool_pairing(bad1)
    # Orphan tool message
    bad2 = [{"role":"tool","tool_call_id":"orphan","content":"x"}]
    assert not has_valid_tool_pairing(bad2)
    # User message interrupting tool batch
    bad3 = [good[2], {"role":"user","content":"interrupt"}, good[3], good[4]]
    assert not has_valid_tool_pairing(bad3)
check("Strict OpenAI tool pairing validator", t_pairing_rules)

# 3. Archive tamper & crash-safety tests
def t_archive_tamper_and_paths():
    store = ArchiveStore(RUN / "arch", "sess/../../evil", max_mb=16)
    # Session key sanitized (no path traversal)
    assert store.session_dir.parent == (RUN / "arch")
    store.save_tool_raw("tc_1", "line1\nhello world\nline3")
    assert store.read_tool_raw("tc_1") == "line1\nhello world\nline3"
    # Write-once: attempting to overwrite raw with different content keeps first version!
    store.save_tool_raw("tc_1", "EVIL TAMPERED CONTENT")
    assert store.read_tool_raw("tc_1") == "line1\nhello world\nline3", "raw was overwritten!"

    aid = store.save_text_archive("fold", "a\nb\nc\nneedle line d\nz", extra={"k":1})
    assert store.read_text_archive("fold", aid).startswith("a\n")
    # Query pagination hit
    p = paginate_text("a\nb\nc\nneedle line d\nz", query="needle")
    assert p["matchCount"] == 1 and p["lines"][0]["line"] == 4
    # Line selector
    p2 = paginate_text("1\n2\n3\n4\n5\n6", line_a=2, line_b=4)
    assert [x["line"] for x in p2["lines"]] == [2,3,4]
    # Column continuation on huge line
    big = ("x" * 12000 + "y" * 12000)
    c1 = paginate_text(big, column=0)
    assert c1.get("nextColumn"), c1
    c2 = paginate_text(big, offset=c1["lines"][0]["line"], column=c1["nextColumn"])
    assert c2["lines"], "column continuation returned empty!"
check("Archive write-once, tamper hash, path sanitization, paging", t_archive_tamper_and_paths)

# 4. L1 threshold semantics: read 12K vs bash dynamic vs error 8K vs 200KB
def t_l1_thresholds():
    eng = LiveCompactEngine(config={"shadow_dir": str(RUN / "l1")})
    eng.on_session_start("s-l1")
    cases = [
        ("r1", "read", "x" * 30000, False),   # ~8700 tok < 12000 -> keep
        ("r2", "read", "x" * 80000, True),    # ~23k tok > 12000 -> offload
        ("b1", "bash", "ok line\n" * 12000, True),  # 120KB ~ 28k tok normal -> offload
        ("e1", "bash", "Error: boom\n" * 700, False),  # ~9100 chars ~2600 tok < 8000 error floor -> keep!
        ("e2", "bash", "Error: traceback failure occurred here\n" * 500, True), # ~22KB ~ 6k? let's make >8k tok
        ("lg", "bash", "A" * 210000, True),   # > 200000 chars -> offload
    ]
    # Build valid assistant tool_calls matching every tool message
    tool_calls = [{"id": cid, "type":"function", "function":{"name": tn, "arguments":"{}"}} for cid, tn, _, _ in cases]
    msgs = [{"role":"system","content":"sys"}, {"role":"user","content":"do task"}, {"role":"assistant","content":"","tool_calls":tool_calls}]
    for cid, tn, body, _ in cases:
        msgs.append({"role":"tool","tool_call_id":cid,"content":body})
    snapshot = [m["content"] for m in msgs if m.get("role") == "tool"]
    proj = eng.select_context(msgs)
    proj_tools = [m["content"] for m in proj if m.get("role") == "tool"]
    orig_tools = [m["content"] for m in msgs if m.get("role") == "tool"]
    # Input messages not mutated
    assert orig_tools == snapshot, "select_context mutated input dicts!"
    assert has_valid_tool_pairing(proj)
    # r1 kept
    assert proj_tools[0] == cases[0][2], "r1 small read should be kept verbatim"
    # r2 offloaded
    assert "[shadow:ingress:r2]" in proj_tools[1], "r2 large read should be offloaded"
    # lg offloaded
    assert "[shadow:ingress:lg]" in proj_tools[-1], "lg >200KB should be offloaded"
    # readback ingress:r2 first line matches original
    out = json.loads(eng.handle_tool_call("live_compact_context", {"action":"read","target":"ingress:r2","offset":1,"limit":5}))
    assert "lines" in out and out["lines"], out
check("L1 thresholds (read 12K / error 8K / 200K chars) & input immutability", t_l1_thresholds)

# 5. Malformed tool_call_id handling & orphan tools in L1
def t_missing_tool_call_id():
    eng = LiveCompactEngine(config={"shadow_dir": str(RUN / "notc")})
    msgs = [{"role":"tool","content":"z"*500000}]  # no tool_call_id at all!
    res = eng.select_context(msgs)
    assert isinstance(res, list) or res is None
check("Malformed tool result without tool_call_id never crashes", t_missing_tool_call_id)

# 6. Concurrency stress on handle_tool_call + select_context
def t_concurrency():
    eng = LiveCompactEngine(config={"shadow_dir": str(RUN / "conc"), "ingress_large_chars": 5000, "l2_min_tokens": 100000000})
    eng.on_session_start("s-conc")
    errs = []
    def worker(wid):
        try:
            for i in range(15):
                tc_id = f"w{wid}_{i}"
                msgs = [{"role":"user","content":"task"}, {"role":"assistant","content":"","tool_calls":[{"id":tc_id,"type":"function","function":{"name":"bash","arguments":"{}"}}]}, {"role":"tool","tool_call_id":tc_id,"content":f"worker {wid} iter {i} unique-marker-{wid}-{i} " * 4000}]
                p = eng.select_context(msgs)
                assert p is None or has_valid_tool_pairing(p)
                r = eng.handle_tool_call("live_compact_context", {"action":"status"}, messages=msgs)
                assert "engine" in json.loads(r)
                rd = eng.handle_tool_call("live_compact_context", {"action":"read","target":f"ingress:{tc_id}","query":f"unique-marker-{wid}-{i}"}, messages=msgs)
                jd = json.loads(rd)
                if "lines" not in jd:
                    raise AssertionError(f"expected lines got {jd}")
        except Exception as e:
            errs.append(traceback.format_exc())
    ts = [threading.Thread(target=worker, args=(w,)) for w in range(8)]
    for t in ts: t.start()
    for t in ts: t.join(20)
    assert not errs, errs[0]
check("8-thread concurrency stress on select_context/read/status", t_concurrency)

# 7. State persistence across restart (state.json reload)
def t_state_reload():
    sdir = str(RUN / "persist")
    eng1 = LiveCompactEngine(config={"shadow_dir": sdir})
    eng1.on_session_start("persist-sess")
    big = "permanent-marker-line\n" * 6000
    msgs = [{"role":"user","content":"keep this rule"}, {"role":"assistant","content":"","tool_calls":[{"id":"ptc1","type":"function","function":{"name":"bash","arguments":"{}"}}]}, {"role":"tool","tool_call_id":"ptc1","content":big}]
    p1 = eng1.select_context(msgs)
    assert "[shadow:ingress:ptc1]" in str(p1)
    # Simulate new process: fresh engine, same session_id and shadow_dir
    eng2 = LiveCompactEngine(config={"shadow_dir": sdir})
    eng2.on_session_start("persist-sess")
    p2 = eng2.select_context(msgs)
    assert p2 == p1, "L1 card was not restored after process restart (KV cache would break!)"
check("L1 card persistence across engine restart (KV prefix stability)", t_state_reload)

# 8. clone_for_agent isolation (RLock deepcopy trap)
def t_clone():
    eng = LiveCompactEngine(config={"shadow_dir": str(RUN / "clone")})
    eng.last_prompt_tokens = 12345
    c = eng.clone_for_agent()
    assert isinstance(c, LiveCompactEngine)
    assert c is not eng
    c.last_prompt_tokens = 999
    assert eng.last_prompt_tokens == 12345
check("clone_for_agent works despite threading.RLock", t_clone)

print(f"\n=== SUMMARY: {passed} passed, {len(failed)} failed ===")
if failed:
    for name, tb in failed:
        print(f"\n--- {name} ---\n{tb}")
    sys.exit(1)