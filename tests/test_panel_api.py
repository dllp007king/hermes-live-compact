"""Unit tests for Live Compact dashboard backend API (standard library unittest only).

Run directly:
    python tests/test_panel_api.py

No pytest, FastAPI, PyYAML or hermes_cli required. Business logic is tested directly
via the pure functions exposed in ``live_compact/dashboard/plugin_api.py``; FastAPI is
also tested via an injected mock module in ``sys.modules``.
"""

from __future__ import annotations

import importlib.util
import json
import ast
import re
import os
import shutil
import sys
import time
import types
import unittest
import uuid
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_DIR = REPO_ROOT / "live_compact"
DASHBOARD_DIR = PLUGIN_DIR / "dashboard"
PLUGIN_API_PATH = DASHBOARD_DIR / "plugin_api.py"
MANIFEST_PATH = DASHBOARD_DIR / "manifest.json"

try:
    import fastapi  # noqa: F401
    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False


# ---------------------------------------------------------------------------
# Fake FastAPI objects for mock-based import tests
# ---------------------------------------------------------------------------
class FakeHTTPException(Exception):
    def __init__(self, status_code: int, detail=None, headers=None) -> None:
        super().__init__(str(detail))
        self.status_code = status_code
        self.detail = detail
        self.headers = headers


class FakeAPIRouter:
    def __init__(self, *args, **kwargs) -> None:
        self.prefix = kwargs.get("prefix", "")
        self.routes: list[types.SimpleNamespace] = []

    def _register(self, method: str, path: str, **opts):
        def decorator(fn):
            self.routes.append(
                types.SimpleNamespace(methods=[method], path=self.prefix + path, endpoint=fn, name=fn.__name__)
            )
            return fn

        return decorator

    def get(self, path: str, **opts):
        return self._register("GET", path, **opts)

    def post(self, path: str, **opts):
        return self._register("POST", path, **opts)

    def put(self, path: str, **opts):
        return self._register("PUT", path, **opts)

    def delete(self, path: str, **opts):
        return self._register("DELETE", path, **opts)


def _fake_body(default=None, *args, **kwargs):
    return default


def _fake_query(default=None, *args, **kwargs):
    return default


def _load_api_module(module_name: str, use_mock_fastapi: bool = False):
    """Load plugin_api.py fresh under ``module_name`` (optionally with mocked fastapi)."""
    env_patch = {}
    if use_mock_fastapi:
        fake_mod = types.ModuleType("fastapi")
        fake_mod.APIRouter = FakeAPIRouter
        fake_mod.HTTPException = FakeHTTPException
        fake_mod.Body = _fake_body
        fake_mod.Query = _fake_query
        env_patch["fastapi"] = fake_mod

    with mock.patch.dict(sys.modules, env_patch, clear=False):
        spec = importlib.util.spec_from_file_location(module_name, str(PLUGIN_API_PATH))
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = mod
        try:
            spec.loader.exec_module(mod)
        finally:
            sys.modules.pop(module_name, None)
        return mod


# Single shared module instance for pure business-logic tests (uses built-in fallback router
# when FastAPI is not installed on the machine).
API = _load_api_module("lc_panel_api_under_test", use_mock_fastapi=False)
ArchiveStore = API.ArchiveStore


class PanelApiTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = REPO_ROOT / "tests" / f".tmp_panel_{uuid.uuid4().hex}"
        self.tmp_root.mkdir(parents=True, exist_ok=True)
        self.hermes_home = self.tmp_root / "hermes_home"
        self.hermes_home.mkdir(parents=True, exist_ok=True)
        self.shadow_root = self.hermes_home / "compaction-spine" / "shadow"

        self._env_patch = mock.patch.dict(
            os.environ,
            {
                "HERMES_HOME": str(self.hermes_home),
                # Ensure host LC_* vars never leak into test expectations
            },
            clear=False,
        )
        self._env_patch.start()
        os.environ.pop("LC_SHADOW_DIR", None)
        os.environ.pop("LC_SHADOW_ROOT", None)

    def tearDown(self) -> None:
        self._env_patch.stop()
        shutil.rmtree(self.tmp_root, ignore_errors=True)

    # Helpers ---------------------------------------------------------------
    def _make_store(self, session_id: str = "sess-1") -> ArchiveStore:
        return ArchiveStore(self.shadow_root, session_id)

    def _write_status(self, session_id: str, **extra) -> Path:
        store = self._make_store(session_id)
        doc = {
            "session_id": session_id,
            "timestamp": time.time(),
            "engine_name": "live-compact",
            "enabled": True,
            "frozen": False,
            "engine_mode": "cloud",
            "model": "test-model",
            "context_length": 200000,
            "threshold_tokens": 160000,
            "last_prompt_tokens": 50000,
            "last_total_tokens": 51200,
            "usage_percent": 25.0,
            "l1_offloads": 3,
            "l1_saved_tokens": 12000,
            "l2_cuts": 2,
            "l2_saved_tokens": 9000,
            "l3_folds": 1,
            "l3_saved_tokens": 15000,
            "notices_sent": 4,
            "active_spans": 2,
            "spans_preview": [
                {"id": "abc", "kind": "cut", "tokens": 500, "first_line": "Spine extract.", "start_key": "a", "end_key": "b"}
            ],
            "compression_count": 0,
            "effective_config": {"keep_rounds": 3},
            "overrides_mtime": 0.0,
        }
        doc.update(extra)
        p = Path(store.session_dir) / "panel-status.json"
        p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        return p

    def _read_overrides_file(self, session_id: str) -> dict:
        p = self.shadow_root / session_id / "panel-overrides.json"
        self.assertTrue(p.is_file(), f"panel-overrides.json missing at {p}")
        return json.loads(p.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 1. Manifest & static dashboard entry
# ---------------------------------------------------------------------------
class TestManifest(PanelApiTestCase):
    def test_manifest_valid_and_files_exist(self) -> None:
        self.assertTrue(MANIFEST_PATH.is_file(), "dashboard/manifest.json must exist")
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        self.assertEqual(manifest["name"], "live_compact")
        self.assertEqual(manifest.get("api"), "plugin_api.py")
        # api & entry must be relative paths inside dashboard/ and exist on disk
        api_rel = Path(manifest["api"])
        entry_rel = Path(manifest["entry"])
        self.assertFalse(api_rel.is_absolute())
        self.assertFalse(entry_rel.is_absolute())
        self.assertNotIn("..", api_rel.parts)
        self.assertNotIn("..", entry_rel.parts)
        api_file = (DASHBOARD_DIR / api_rel).resolve()
        entry_file = (DASHBOARD_DIR / entry_rel).resolve()
        self.assertTrue(str(api_file).startswith(str(DASHBOARD_DIR.resolve())))
        self.assertTrue(str(entry_file).startswith(str(DASHBOARD_DIR.resolve())))
        self.assertTrue(api_file.is_file())
        self.assertTrue(entry_file.is_file())
        # Ensure no nested live_compact/live_compact mistake
        self.assertEqual(DASHBOARD_DIR.parent.name, "live_compact")
        self.assertTrue((DASHBOARD_DIR.parent / "engine.py").is_file())

    def test_dist_entry_registers_plugin_without_jsx(self) -> None:
        entry_file = DASHBOARD_DIR / "dist" / "index.js"
        text = entry_file.read_text(encoding="utf-8")
        self.assertIn('__HERMES_PLUGINS__.register("live_compact"', text)
        self.assertIn("/api/plugins/live_compact", text)
        self.assertIn("React.createElement", text)


# ---------------------------------------------------------------------------
# 2. Import with mocked FastAPI & router surface
# ---------------------------------------------------------------------------
class TestModuleImportAndRouter(PanelApiTestCase):
    def test_import_with_mocked_fastapi_and_all_routes(self) -> None:
        mod = _load_api_module("lc_panel_api_mock_fastapi", use_mock_fastapi=True)
        self.assertTrue(hasattr(mod, "router"))
        self.assertIsInstance(mod.router, FakeAPIRouter)
        self.assertGreaterEqual(len(mod.DEFAULTS), 34)
        for key in ("big_gate", "l2_start_ratio", "fold_relief_ratio", "fold_retry"):
            self.assertIn(key, mod.DEFAULTS)
        self.assertTrue(mod.DEFAULTS["enabled"])
        self.assertEqual(mod.DEFAULTS["keep_rounds"], 3)

        registered = {(r.methods[0], r.path) for r in mod.router.routes}
        expected = {
            ("GET", "/status"),
            ("POST", "/control"),
            ("GET", "/config"),
            ("POST", "/config"),
            ("POST", "/config/session"),
            ("GET", "/archives"),
            ("GET", "/read"),
        }
        self.assertTrue(expected.issubset(registered), f"missing routes: {expected - registered}")
        for r in mod.router.routes:
            self.assertTrue(callable(r.endpoint))

    def test_route_wrappers_callable(self) -> None:
        self._write_status("s-wrap")
        st = API.get_status_route(session_id="s-wrap", profile="")
        self.assertTrue(st["ok"])
        self.assertEqual(st["active_session"], "s-wrap")

        c = API.post_control_route(body={"action": "freeze", "session_id": "s-wrap"}, persist=False)
        self.assertTrue(c["ok"])
        self.assertTrue(c["overrides"]["freeze"])

        cfg_get = API.get_config_route(session_id="s-wrap")
        self.assertTrue(cfg_get["ok"])
        self.assertIn("defaults", cfg_get)

        cs = API.post_config_session_route(body={"session_id": "s-wrap", "settings": {"keep_rounds": "5"}}, session_id="")
        self.assertTrue(cs["ok"])
        self.assertEqual(cs["applied"]["keep_rounds"], 5)

        ar = API.get_archives_route(session_id="s-wrap", limit=10)
        self.assertTrue(ar["ok"])
        with self.assertRaises(API.HTTPException):
            API.get_read_route(target="../../etc/passwd", session_id="s-wrap")


# ---------------------------------------------------------------------------
# 3. /control actions
# ---------------------------------------------------------------------------
class TestControl(PanelApiTestCase):
    def test_freeze_unfreeze_preserves_existing_overrides(self) -> None:
        self._make_store("sess-a")
        # Pre-seed overrides from a previous /config/session call
        r1 = API._save_session_overrides("sess-a", settings={"keep_rounds": 7, "local_cut": "false"})
        self.assertTrue(r1["ok"])

        rf = API._apply_control("freeze", "sess-a")
        self.assertTrue(rf["ok"])
        doc = self._read_overrides_file("sess-a")
        self.assertTrue(doc["freeze"])
        self.assertEqual(doc["overrides"]["keep_rounds"], 7)
        self.assertIs(doc["overrides"]["local_cut"], False)
        self.assertIsInstance(doc["updated_at"], float)

        ru = API._apply_control("unfreeze", "sess-a")
        self.assertTrue(ru["ok"])
        doc = self._read_overrides_file("sess-a")
        self.assertFalse(doc["freeze"])
        self.assertEqual(doc["overrides"]["keep_rounds"], 7)

    def test_enable_disable_session_and_persist(self) -> None:
        self._make_store("sess-b")
        API._apply_control("freeze", "sess-b")

        rd = API._apply_control("disable", "sess-b")
        self.assertTrue(rd["ok"])
        self.assertIsNone(rd.get("persisted"))  # not persisted to config.yaml by default
        doc = self._read_overrides_file("sess-b")
        self.assertIs(doc["overrides"]["enabled"], False)
        self.assertTrue(doc["freeze"])  # freeze state untouched by disable

        re_ = API._apply_control("enable", "sess-b", persist=True)
        self.assertTrue(re_["ok"])
        self.assertTrue(re_.get("persisted"))
        doc = self._read_overrides_file("sess-b")
        self.assertIs(doc["overrides"]["enabled"], True)
        saved_text = (self.hermes_home / "config.yaml").read_text(encoding="utf-8")
        self.assertIn("enabled: true", saved_text)

    def test_force_fold_invite_and_reset_overrides(self) -> None:
        self._make_store("sess-c")
        API._save_session_overrides("sess-c", settings={"l2_min_tokens": "12345"})
        API._apply_control("freeze", "sess-c")

        t0 = time.time()
        rf = API._apply_control("force_fold_invite", "sess-c")
        self.assertTrue(rf["ok"])
        doc = self._read_overrides_file("sess-c")
        self.assertIsInstance(doc["force_fold_invite_at"], float)
        self.assertGreaterEqual(doc["force_fold_invite_at"], t0 - 1)
        self.assertTrue(doc["freeze"])
        self.assertEqual(doc["overrides"]["l2_min_tokens"], 12345)

        rr = API._apply_control("reset_overrides", "sess-c")
        self.assertTrue(rr["ok"])
        doc = self._read_overrides_file("sess-c")
        self.assertEqual(doc["overrides"], {})
        self.assertFalse(doc["freeze"])
        self.assertIsNone(doc["force_fold_invite_at"])

    def test_invalid_action_rejected(self) -> None:
        self._make_store("sess-d")
        with self.assertRaises(API.HTTPException) as ctx:
            API._apply_control("nuke_everything", "sess-d")
        self.assertEqual(ctx.exception.status_code, 400)

        # Route wrapper also raises 400 for empty action
        with self.assertRaises(API.HTTPException) as ctx2:
            API.post_control_route(body={"session_id": "sess-d"}, persist=False)
        self.assertEqual(ctx2.exception.status_code, 400)

    def test_missing_session_dir_returns_friendly_message(self) -> None:
        # archive root does not even exist yet
        self.assertFalse(self.shadow_root.exists())
        r = API._apply_control("freeze", "not-started-yet")
        self.assertFalse(r["ok"])
        self.assertEqual(r["error"], "会话尚未产生归档目录，请先发送一条消息后再试")
        self.assertFalse(self.shadow_root.exists(), "panel must not fabricate session dirs for control")


# ---------------------------------------------------------------------------
# 4. /config/session type coercion & whitelist
# ---------------------------------------------------------------------------
class TestSessionConfig(PanelApiTestCase):
    def test_only_defaults_keys_accepted_and_coerced(self) -> None:
        self._make_store("sess-cfg")
        # Seed an existing override and freeze flag
        API._apply_control("freeze", "sess-cfg")
        API._save_session_overrides("sess-cfg", settings={"keep_round_tokens": 11111})

        r = API._save_session_overrides(
            "sess-cfg",
            settings={
                "enabled": "false",
                "local_cut": "0",
                "stage_fold": "yes",
                "keep_rounds": "5",
                "l2_min_tokens": "64000",
                "fold_conservatism": "0.75",
                "engine_mode": "local",
                "read_tools": "read, bash, view",
                "exclude_tools": ["a", "b"],
                "nonexistent_key": 999,
                "__proto__": "x",
            },
        )
        self.assertTrue(r["ok"])
        applied = r["applied"]
        self.assertNotIn("nonexistent_key", applied)
        self.assertIn("nonexistent_key", r["ignored_keys"])

        doc = self._read_overrides_file("sess-cfg")
        ov = doc["overrides"]
        self.assertIs(ov["enabled"], False)
        self.assertIs(ov["local_cut"], False)
        self.assertIs(ov["stage_fold"], True)
        self.assertIs(type(ov["keep_rounds"]), int)
        self.assertEqual(ov["keep_rounds"], 5)
        self.assertIs(type(ov["l2_min_tokens"]), int)
        self.assertEqual(ov["l2_min_tokens"], 64000)
        self.assertIs(type(ov["fold_conservatism"]), float)
        self.assertAlmostEqual(ov["fold_conservatism"], 0.75)
        self.assertEqual(ov["engine_mode"], "local")
        self.assertEqual(ov["read_tools"], ["read", "bash", "view"])
        self.assertEqual(ov["exclude_tools"], ["a", "b"])
        # Pre-existing fields preserved
        self.assertEqual(ov["keep_round_tokens"], 11111)
        self.assertTrue(doc["freeze"])
        self.assertTrue(set(ov.keys()).issubset(set(API.DEFAULTS.keys())))

    def test_config_session_via_route_body_shapes(self) -> None:
        self._make_store("sess-shape")
        # Flat body shape with session_id inside body
        r = API.post_config_session_route(
            body={"session_id": "sess-shape", "keep_rounds": "4", "bogus": 1}, session_id=""
        )
        self.assertTrue(r["ok"])
        self.assertEqual(r["applied"], {"keep_rounds": 4})
        self.assertEqual(r["session_id"], "sess-shape")

    def test_session_overrides_auto_target_recent_session(self) -> None:
        self._write_status("old-sess")
        time.sleep(0.03)
        p_new = self._write_status("new-sess")
        new_mtime = time.time() + 10
        os.utime(p_new, (new_mtime, new_mtime))

        r = API._save_session_overrides("", settings={"keep_rounds": 6})
        self.assertTrue(r["ok"])
        self.assertEqual(r["session_id"], "new-sess")


# ---------------------------------------------------------------------------
# 5. /status live status vs config_only fallback & recent session auto-discovery
# ---------------------------------------------------------------------------
class TestStatus(PanelApiTestCase):
    def test_config_only_when_no_panel_status(self) -> None:
        # Write config.yaml with context.engine=compressor and plugins.enabled empty
        (self.hermes_home / "config.yaml").write_text(
            'context:\n  engine: "compressor"\n  live_compact:\n    keep_rounds: 5\nplugins:\n  enabled: []\n',
            encoding="utf-8",
        )
        r = API._get_status_payload()
        self.assertTrue(r["ok"])
        self.assertTrue(r["mounted"])
        self.assertFalse(r["managed"])
        self.assertEqual(r["config_engine"], "compressor")
        self.assertIsNone(r["status"])
        self.assertIsNotNone(r["config_only"])
        self.assertTrue(r["is_config_only"])
        self.assertFalse(r["enabled_in_plugins"])
        self.assertEqual(r["live_compact_config"].get("keep_rounds"), 5)
        self.assertIn("plugins.enabled", r["config_only"]["hint"])
        self.assertEqual(r["defaults"]["keep_rounds"], 3)

    def test_reads_engine_status_after_written_and_auto_discovers_latest(self) -> None:
        # Write initial config.yaml pointing context.engine=live_compact
        (self.hermes_home / "config.yaml").write_text(
            'context:\n  engine: "live_compact"\nplugins:\n  enabled:\n    - "live_compact"\n',
            encoding="utf-8",
        )
        p1 = self._write_status("sess-old", last_prompt_tokens=111)
        old_t = time.time() - 100
        os.utime(p1, (old_t, old_t))

        # Before writing the second session's status, it shouldn't be picked over a marked session
        r0 = API._get_status_payload()
        self.assertEqual(r0["active_session"], "sess-old")
        self.assertTrue(r0["managed"])
        self.assertTrue(r0["enabled_in_plugins"])
        self.assertIsNone(r0["config_only"])

        p2 = self._write_status("sess-new", last_prompt_tokens=777, frozen=True)
        new_t = time.time()
        os.utime(p2, (new_t, new_t))

        r_auto = API._get_status_payload()
        self.assertEqual(r_auto["active_session"], "sess-new")
        self.assertEqual(r_auto["status"]["last_prompt_tokens"], 777)
        self.assertTrue(r_auto["status"]["frozen"])
        self.assertEqual(r_auto["stats"]["l1"]["offloads"], 3)
        self.assertIsNone(r_auto["config_only"])

        # Explicit session_id targets specific session regardless of mtime
        r_old = API._get_status_payload(session_id="sess-old")
        self.assertEqual(r_old["active_session"], "sess-old")
        self.assertEqual(r_old["status"]["last_prompt_tokens"], 111)

        # Explicit session_id with no panel-status.json yet -> status None, config_only present
        self._make_store("sess-unborn")
        r_unborn = API._get_status_payload(session_id="sess-unborn")
        self.assertTrue(r_unborn["ok"])
        self.assertIsNone(r_unborn["status"])
        self.assertIsNotNone(r_unborn["config_only"])

    def test_respects_shadow_dir_in_config(self) -> None:
        custom_shadow = self.tmp_root / "custom-shadow"
        (self.hermes_home / "config.yaml").write_text(
            f'context:\n  engine: "live_compact"\n  live_compact:\n    shadow_dir: "{custom_shadow.as_posix()}"\n',
            encoding="utf-8",
        )
        ArchiveStore(custom_shadow, "s-custom").save_state({"k": 1})
        r = API._get_status_payload(session_id="s-custom")
        self.assertEqual(Path(r["archive_root"]).resolve(), custom_shadow.resolve())
        self.assertEqual(r["active_session"], "s-custom")


# ---------------------------------------------------------------------------
# 6. /archives and /read with real ArchiveStore archives + security checks
# ---------------------------------------------------------------------------
class TestArchivesAndRead(PanelApiTestCase):
    def test_archives_list_and_read_pagination_lines_and_query(self) -> None:
        store = self._make_store("sess-ar")
        body_a = "\n".join(f"alpha line {i}" for i in range(1, 21))  # 20 lines
        aid_cut = store.save_text_archive("cut", body_a, extra={"label": "g1"})
        time.sleep(0.02)
        body_b = "beta first\nsecond needle line\nthird\nfourth needle again\n"
        aid_fold = store.save_text_archive("fold", body_b)

        ar = API._archives_payload(session_id="sess-ar", limit=10)
        self.assertTrue(ar["ok"])
        self.assertEqual(ar["count"], 2)
        self.assertEqual(len(ar["items"]), 2)
        # Sorted newest first: fold saved after cut
        self.assertEqual(ar["items"][0]["target"], f"fold:{aid_fold}")
        self.assertEqual(ar["items"][1]["target"], f"cut:{aid_cut}")
        first = ar["items"][0]
        self.assertIn("bytes", first)
        self.assertIn("createdAt", first)
        self.assertIn("tokens_est", first)
        self.assertIn("prefix", first)

        # Basic read with pagination
        r1 = API._read_archive_payload(f"cut:{aid_cut}", offset=1, limit=8, session_id="sess-ar")
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["totalLines"], 20)
        self.assertEqual(len(r1["lines"]), 8)
        self.assertEqual(r1["lines"][0]["line"], 1)
        self.assertEqual(r1["lines"][0]["text"], "alpha line 1")
        self.assertEqual(r1["nextOffset"], 9)

        # Continue from nextOffset
        r2 = API._read_archive_payload(
            f"cut:{aid_cut}", offset=r1["nextOffset"], limit=20, session_id="sess-ar"
        )
        self.assertEqual(r2["lines"][0]["line"], 9)
        self.assertIsNone(r2["nextOffset"])

        # #L line selector slicing (1-based inclusive, header stripped so matches original)
        rl = API._read_archive_payload(f"cut:{aid_cut}#L5-L9", session_id="sess-ar")
        self.assertTrue(rl["ok"])
        self.assertEqual([x["line"] for x in rl["lines"]], [5, 6, 7, 8, 9])
        self.assertEqual(rl["lines"][0]["text"], "alpha line 5")

        # query literal filter
        rq = API._read_archive_payload(f"fold:{aid_fold}", query="needle", session_id="sess-ar")
        self.assertTrue(rq["ok"])
        self.assertEqual(rq["matchCount"], 2)
        self.assertEqual([x["line"] for x in rq["lines"]], [2, 4])

        # L1 ingress raw output readback
        store.save_tool_raw("tc_123", "raw line 1\nraw needle 2\nraw line 3")
        store.save_ingress_card("tc_123", {"content": "preview", "target": "ingress:tc_123"})
        ri = API._read_archive_payload("ingress:tc_123", session_id="sess-ar")
        self.assertTrue(ri["ok"])
        self.assertEqual(ri["totalLines"], 3)
        self.assertEqual(ri["lines"][1]["text"], "raw needle 2")

    def test_path_traversal_and_bad_targets_rejected(self) -> None:
        self._make_store("sess-sec")
        bad_targets = [
            "../../etc/passwd",
            "cut:../../etc/passwd",
            "cut:..",
            "cut:a/b",
            "cut:a\\b",
            "..\\..\\Windows\\win.ini",
            "cut:abc#L10;rm -rf",
            "cut:abc#L10-extra",
            "cut:abc/extra#L1",
            "unknown:abc123",
            "cut:",
            "cut:" + ("a" * 100),
            "",
            "plainid",
        ]
        for t in bad_targets:
            with self.subTest(target=t):
                with self.assertRaises(API.HTTPException) as ctx:
                    API._read_archive_payload(t, session_id="sess-sec")
                self.assertEqual(ctx.exception.status_code, 400, f"target={t!r}")

    def test_missing_archive_returns_404(self) -> None:
        self._make_store("sess-404")
        with self.assertRaises(API.HTTPException) as ctx:
            API._read_archive_payload("cut:doesnotexist", session_id="sess-404")
        self.assertEqual(ctx.exception.status_code, 404)

        # Route wrapper surfaces HTTPException (never unhandled 500)
        with self.assertRaises(API.HTTPException) as ctx2:
            API.get_read_route(
                target="cut:doesnotexist", offset=1, limit=10, query="", session_id="sess-404"
            )
        self.assertEqual(ctx2.exception.status_code, 404)

    def test_auto_discovery_read_finds_archive_even_without_state_files(self) -> None:
        store = self._make_store("sess-only-arch")
        aid = store.save_text_archive("official", "official backup line1\nline2\n")
        ar = API._archives_payload(session_id="", limit=10)
        self.assertTrue(ar["ok"])
        self.assertEqual(ar["count"], 1)
        rd = API._read_archive_payload(f"official:{aid}", session_id="")
        self.assertTrue(rd["ok"])
        self.assertEqual(rd["lines"][0]["text"], "official backup line1")


# ---------------------------------------------------------------------------
# 7. POST /config persistence with hermes_cli mocks OR real temporary YAML backup
# ---------------------------------------------------------------------------
class TestPersistentConfig(PanelApiTestCase):
    def _write_real_config(self) -> Path:
        cfg_path = self.hermes_home / "config.yaml"
        cfg_path.write_text(
            "model: test-model\n"
            "context:\n"
            '  engine: "live_compact"\n'
            "  live_compact:\n"
            "    keep_rounds: 3\n"
            "    enabled: true\n"
            "plugins:\n"
            "  enabled:\n"
            "    - other_plugin\n"
            "  disabled:\n"
            "    - live_compact\n"
            "    - disabled_plugin\n",
            encoding="utf-8",
        )
        return cfg_path

    def test_real_yaml_write_backup_and_plugins_enable(self) -> None:
        # Ensure hermes_cli is not importable so _save_hermes_config falls back to real YAML write
        cfg_path = self._write_real_config()
        original_text = cfg_path.read_text(encoding="utf-8")

        with mock.patch.dict(sys.modules, {"hermes_cli": None, "hermes_cli.config": None}, clear=False):
            r = API._save_persistent_config(
                {
                    "settings": {
                        "keep_rounds": "6",
                        "enabled": "false",
                        "threshold_percent": "0.7",
                        "unknown_setting": "should_not_persist",
                    },
                    "enable_in_plugins": True,
                }
            )

        self.assertTrue(r["ok"], r)
        self.assertEqual(r["saved"], {"keep_rounds": 6, "enabled": False, "threshold_percent": 0.7})
        self.assertNotIn("unknown_setting", r["saved"])
        self.assertIn("note", r)

        # Backup file must exist and match original content byte-for-byte
        backups = list(self.hermes_home.glob("config.yaml.bak-live-compact-*"))
        self.assertTrue(len(backups) >= 1, "expected config.yaml.bak-live-compact-* backup")
        self.assertTrue(any(b.read_text(encoding="utf-8") == original_text for b in backups))

        # Re-read written file using our loader (works with or without PyYAML)
        reloaded = API._load_hermes_config()
        lc = reloaded["context"]["live_compact"]
        self.assertEqual(lc["keep_rounds"], 6)
        self.assertIs(lc["enabled"], False)
        self.assertAlmostEqual(lc["threshold_percent"], 0.7)
        self.assertNotIn("unknown_setting", lc)
        self.assertEqual(reloaded["context"]["engine"], "live_compact")
        self.assertEqual(reloaded["model"], "test-model")

        # plugins.enabled updated, plugins.disabled cleaned
        self.assertIn("live_compact", reloaded["plugins"]["enabled"])
        self.assertIn("other_plugin", reloaded["plugins"]["enabled"])
        self.assertNotIn("live_compact", reloaded["plugins"]["disabled"])
        self.assertIn("disabled_plugin", reloaded["plugins"]["disabled"])
        self.assertTrue(r["enabled_in_plugins"])
        self.assertFalse(r["in_plugins_disabled"])

        # Subsequent GET /config reflects persisted values
        cg = API._get_config_payload()
        self.assertTrue(cg["ok"])
        self.assertEqual(cg["live_compact_config"]["keep_rounds"], 6)
        self.assertEqual(cg["settings"]["keep_rounds"], 6)
        self.assertTrue(cg["enabled_in_plugins"])

    def test_hermes_cli_save_config_mock_path_and_disable_in_plugins(self) -> None:
        self._write_real_config()
        saved_calls: list[dict] = []

        fake_hermes_cli = types.ModuleType("hermes_cli")
        fake_config_mod = types.ModuleType("hermes_cli.config")

        def fake_load_config():
            # Simulate user config dict as hermes_cli would load
            return {
                "context": {"engine": "live_compact", "live_compact": {"keep_rounds": 3}},
                "plugins": {"enabled": ["live_compact"], "disabled": []},
            }

        def fake_save_config(cfg):
            saved_calls.append(json.loads(json.dumps(cfg)))

        fake_config_mod.load_config = fake_load_config
        fake_config_mod.save_config = fake_save_config
        fake_hermes_cli.config = fake_config_mod

        with mock.patch.dict(
            sys.modules,
            {"hermes_cli": fake_hermes_cli, "hermes_cli.config": fake_config_mod},
            clear=False,
        ):
            r = API._save_persistent_config(
                {
                    "settings": {"l2_min_tokens": "30000", "local_cut": "no"},
                    "enable_in_plugins": False,
                }
            )
            self.assertTrue(r["ok"])
            self.assertEqual(len(saved_calls), 1)
            call_cfg = saved_calls[0]
            self.assertEqual(call_cfg["context"]["live_compact"]["l2_min_tokens"], 30000)
            self.assertIs(call_cfg["context"]["live_compact"]["local_cut"], False)
            self.assertNotIn("live_compact", call_cfg["plugins"]["enabled"])

            # Flat body compatibility (no "settings" wrapper)
            r2 = API._save_persistent_config({"keep_rounds": "9", "enable_in_plugins": None})
            self.assertTrue(r2["ok"])
            self.assertEqual(saved_calls[-1]["context"]["live_compact"]["keep_rounds"], 9)
            # plugins.enabled untouched when enable_in_plugins is None
            self.assertEqual(saved_calls[-1]["plugins"]["enabled"], ["live_compact"])

    def test_control_disable_persist_writes_config(self) -> None:
        self._write_real_config()
        self._make_store("sess-p")
        r = API.post_control_route(
            body={"action": "disable", "session_id": "sess-p", "persist": True}, persist=False
        )
        self.assertTrue(r["ok"])
        self.assertTrue(r["persisted"])
        cfg = API._load_hermes_config()
        self.assertIs(cfg["context"]["live_compact"]["enabled"], False)
        self.assertIs(self._read_overrides_file("sess-p")["overrides"]["enabled"], False)


class TestSessionIdResolution(PanelApiTestCase):
    """Frontend passes host focusedSessionId (runtime id) by mistake -> safe resolution."""

    def test_status_fallback_for_unknown_runtime_id(self) -> None:
        self._make_store("real-persisted-sess")
        self._write_status("real-persisted-sess", last_prompt_tokens=4242)
        r = API._get_status_payload(session_id="runtime-uuid-1234-not-in-archive")
        self.assertTrue(r["ok"])
        self.assertIs(r["session_fallback"], True)
        self.assertEqual(r["active_session"], "real-persisted-sess")
        self.assertEqual(r["session_id"], "real-persisted-sess")
        self.assertEqual(r["requested_session_id"], "runtime-uuid-1234-not-in-archive")
        self.assertIsNotNone(r["status"])
        self.assertEqual(r["status"]["last_prompt_tokens"], 4242)

    def test_empty_archive_dir_does_not_fallback(self) -> None:
        # Explicit session_id whose directory exists (e.g. pre-created) is honored, not replaced.
        self._make_store("sess-other")
        self._write_status("sess-other", last_prompt_tokens=99)
        self._make_store("sess-empty-precreated")
        r = API._get_status_payload(session_id="sess-empty-precreated")
        self.assertIs(r["session_fallback"], False)
        self.assertEqual(r["active_session"], "sess-empty-precreated")
        self.assertIsNone(r["status"])
        self.assertIsNotNone(r["config_only"])

    def test_write_rejects_unknown_session_without_touching_other_session(self) -> None:
        self._make_store("sess-victim")
        self._write_status("sess-victim")
        r1 = API._apply_control("freeze", session_id="runtime-id-bogus")
        self.assertFalse(r1["ok"])
        self.assertEqual(r1["code"], "unknown_session_id")
        self.assertEqual(r1["active_session"], "sess-victim")
        self.assertFalse((self.shadow_root / "sess-victim" / "panel-overrides.json").exists())
        self.assertFalse((self.shadow_root / "runtime-id-bogus").exists())

        r2 = API._save_session_overrides(session_id="runtime-id-bogus", settings={"keep_rounds": 99})
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["code"], "unknown_session_id")
        self.assertFalse((self.shadow_root / "sess-victim" / "panel-overrides.json").exists())

        # Passing the session_id returned from GET /status works and targets the right dir
        st = API._get_status_payload()
        sid = (st.get("status") or {}).get("session_id") or st["active_session"]
        r3 = API._apply_control("freeze", session_id=sid)
        self.assertTrue(r3["ok"])
        self.assertTrue(self._read_overrides_file("sess-victim")["freeze"])


class UiParityTests(unittest.TestCase):
    """Dashboard web page, desktop panel schema and API fallback must expose every engine DEFAULTS key."""

    @staticmethod
    def _engine_keys() -> set:
        src = (PLUGIN_DIR / "engine.py").read_text(encoding="utf-8")
        marker = "DEFAULTS: dict[str, Any] = {"
        start = src.index(marker) + len("DEFAULTS: dict[str, Any] = ")
        depth = 0
        for i in range(start, len(src)):
            if src[i] == "{":
                depth += 1
            elif src[i] == "}":
                depth -= 1
                if depth == 0:
                    block = src[start:i + 1]
                    return set(ast.literal_eval(block).keys())
        raise AssertionError("DEFAULTS block not found")

    def test_dashboard_common_fields_cover_all_defaults(self) -> None:
        js = (DASHBOARD_DIR / "dist" / "index.js").read_text(encoding="utf-8")
        block = js[js.index("const COMMON_FIELDS = ["):]
        block = block[:block.index("];")]
        keys = set(re.findall(r'\["([a-z_0-9]+)",\s*"', block))
        self.assertEqual(keys, self._engine_keys())

    def test_desktop_plugin_param_schema_covers_all_defaults(self) -> None:
        js = (PLUGIN_DIR / "desktop" / "plugin.js").read_text(encoding="utf-8")
        keys = set(re.findall(r'"key":\s*"([a-z_0-9]+)"', js))
        keys.add("engine_mode")  # rendered by the dedicated engine_mode selector (ALL_PARAM_KEYS prefix)
        self.assertEqual(keys, self._engine_keys())

    def test_api_static_fallback_keys_match_defaults(self) -> None:
        src = PLUGIN_API_PATH.read_text(encoding="utf-8")
        m = re.search(r'DEFAULTS = \{\n.*?\n    \}\n', src, re.S)
        self.assertIsNotNone(m)
        keys = set(re.findall(r'"([a-z_0-9]+)":', m.group(0)))
        self.assertEqual(keys, self._engine_keys())


if __name__ == "__main__":
    print(f"Running Live Compact panel API tests (HAS_FASTAPI={HAS_FASTAPI})...")
    unittest.main(verbosity=2)
