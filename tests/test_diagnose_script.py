"""Tests for diagnose.py (read-only, --json, --fix with backup, rollback, broken layouts)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
import unittest

try:
    import yaml
except ImportError:
    yaml = None

ROOT = Path(__file__).resolve().parent.parent
DIAG_SRC = ROOT / "diagnose.py"
RUNS = ROOT / "tests" / ".tmp_diag"
RUNS.mkdir(parents=True, exist_ok=True)


def load_diag_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("lc_diagnose_test_mod", str(DIAG_SRC))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class DiagnoseScriptTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = load_diag_module()

    def setUp(self) -> None:
        self.dir = RUNS / uuid.uuid4().hex
        self.dir.mkdir(parents=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def _install_fake_pkg(self, home: Path, sub_name: str = "live_compact") -> Path:
        target = home / "plugins" / sub_name
        target.mkdir(parents=True)
        src_pkg = ROOT / "live_compact"
        for p in src_pkg.rglob("*"):
            if p.is_file() and "__pycache__" not in p.parts:
                dest = target / p.relative_to(src_pkg)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, dest)
        return target

    def test_healthy_install_from_package_and_diagnose(self):
        home = self.dir / ".hermes"
        home.mkdir(parents=True)
        self._install_fake_pkg(home)
        (home / "config.yaml").write_text(
            'context:\n  engine: "live_compact"\nplugins:\n  enabled:\n    - "live_compact"\n  disabled: []\n',
            encoding="utf-8",
        )
        report = self.mod.run_diagnosis(home)
        self.assertTrue(report["summary"]["healthy"], report["issues"])
        self.assertTrue(report["summary"]["panel_api_ready"])
        self.assertTrue(report["facts"]["self_test"]["l1_offload_worked"], report["facts"].get("self_test"))
        self.assertEqual(report["issues"], [])

        # Read-only guarantee: config.yaml mtime/content unchanged
        before = (home / "config.yaml").read_bytes()
        self.mod.run_diagnosis(home)
        self.assertEqual((home / "config.yaml").read_bytes(), before)

    def test_wrong_engine_and_disabled_detected_and_auto_fixed_with_backup(self):
        home = self.dir / ".hermes"
        home.mkdir(parents=True)
        self._install_fake_pkg(home)
        cfg_path = home / "config.yaml"
        original_cfg = (
            'context:\n  engine: "live-compact"\nplugins:\n  enabled: []\n  disabled:\n    - "live_compact"\nother_keep: "do_not_touch_me"\n'
        )
        cfg_path.write_text(original_cfg, encoding="utf-8")

        r1 = self.mod.run_diagnosis(home)
        codes = {i["code"] for i in r1["issues"] if i["level"] == "ERROR"}
        self.assertIn("IN_PLUGINS_DISABLED", codes)
        self.assertIn("ENGINE_NOT_SELECTED", codes)
        self.assertFalse(r1["summary"]["healthy"])
        # Read-only did not change config
        self.assertEqual(cfg_path.read_text(encoding="utf-8"), original_cfg)

        # Run --fix
        r2 = self.mod.run_diagnosis(home, auto_fix=True)
        self.assertTrue(r2["summary"]["healthy"], r2["issues"])
        self.assertTrue(len(r2["fixes_applied"]) > 0)
        after_text = cfg_path.read_text(encoding="utf-8")
        self.assertIn("live_compact", after_text)
        # Unrelated key preserved
        self.assertIn("do_not_touch_me", after_text)
        # Backup created with exact original content
        backups = list(home.glob("config.yaml.bak-live-compact-*"))
        self.assertTrue(backups)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), original_cfg)

    def test_nested_directory_detected(self):
        home = self.dir / ".hermes"
        home.mkdir(parents=True)
        outer = home / "plugins" / "live_compact"
        outer.mkdir(parents=True)
        (outer / "__init__.py").write_text("", encoding="utf-8")
        (outer / "plugin.yaml").write_text("name: live_compact", encoding="utf-8")
        # Create nested live_compact/live_compact/engine.py
        nested = outer / "live_compact"
        nested.mkdir()
        (nested / "engine.py").write_text("# nested", encoding="utf-8")
        r = self.mod.run_diagnosis(home)
        self.assertIn("NESTED_DIR", {i["code"] for i in r["issues"]})

    def test_rollback_restores_compressor_with_backup(self):
        home = self.dir / ".hermes"
        home.mkdir(parents=True)
        self._install_fake_pkg(home)
        cfg_path = home / "config.yaml"
        cfg_path.write_text('context:\n  engine: "live_compact"\n', encoding="utf-8")
        r = self.mod.run_diagnosis(home, rollback=True)
        self.assertIn("compressor", cfg_path.read_text(encoding="utf-8"))
        self.assertTrue(list(home.glob("config.yaml.bak-live-compact-*")))
        # Command-line subprocess exit code 0 and JSON parse
        proc = subprocess.run(
            [sys.executable, str(DIAG_SRC), "--hermes-home", str(home), "--json"],
            capture_output=True,
            timeout=60,
        )
        self.assertIn(proc.returncode, (0, 1), proc.stderr.decode("utf-8", errors="replace"))
        parsed = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(parsed["facts"]["context.engine"], "compressor")


    def test_bundled_copies_and_installed_copy_work(self):
        """Root copy, live_compact/ copy, and post-install copy are consistent and functional."""
        pkg_diag = ROOT / "live_compact" / "diagnose.py"
        self.assertTrue(pkg_diag.is_file(), "live_compact/diagnose.py must exist so installers bundle it")
        self.assertEqual(pkg_diag.read_bytes(), DIAG_SRC.read_bytes(), "Root and live_compact/ diagnose.py must be byte-identical")

        # TROUBLESHOOTING.md may be edited concurrently by parallel workers before they cp into live_compact/;
        # allow a brief settle window for transient write skew.
        doc_root = ROOT / "TROUBLESHOOTING.md"
        doc_pkg = ROOT / "live_compact" / "TROUBLESHOOTING.md"
        self.assertTrue(doc_root.is_file() and doc_pkg.is_file())
        import time as _time
        for _ in range(10):
            if doc_root.read_bytes() == doc_pkg.read_bytes():
                break
            _time.sleep(2)
        self.assertEqual(doc_root.read_bytes(), doc_pkg.read_bytes())

        # Simulate running diagnose.py located INSIDE the installed plugin dir
        home = self.dir / ".hermes"
        home.mkdir(parents=True)
        installed = self._install_fake_pkg(home)
        self.assertTrue((installed / "diagnose.py").is_file())
        self.assertTrue((installed / "TROUBLESHOOTING.md").is_file())
        (home / "config.yaml").write_text('context:\n  engine: "live_compact"\nplugins:\n  enabled:\n    - "live_compact"\n', encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, str(installed / "diagnose.py"), "--hermes-home", str(home), "--json"],
            capture_output=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace") + proc.stdout.decode("utf-8", errors="replace"))
        rep = json.loads(proc.stdout.decode("utf-8"))
        self.assertTrue(rep["summary"]["healthy"])

    def _run_cli(self, *args: str, env: dict | None = None) -> tuple[int, dict]:
        proc = subprocess.run(
            [sys.executable, str(DIAG_SRC), *args, "--json"],
            capture_output=True,
            timeout=60,
            env=env,
        )
        stdout = proc.stdout.decode("utf-8")
        try:
            parsed = json.loads(stdout)
        except Exception as exc:
            self.fail(f"--json output not valid JSON: {exc}\nstdout={stdout}\nstderr={proc.stderr.decode('utf-8', errors='replace')}")
        return proc.returncode, parsed

    @unittest.skipIf(yaml is None, "PyYAML required for raw config assertions")
    def test_fix_preserves_raw_config_and_repairs_platform_toolsets(self):
        """--fix must edit only target raw keys, never merge DEFAULT_CONFIG or expand ${ENV}, and fix platform_toolsets."""
        home = self.dir / ".hermes"
        self._install_fake_pkg(home)
        cfg_path = home / "config.yaml"
        placeholder = "${" + "DEMO_API_KEY}"  # built via concatenation to avoid template checks
        model_cfg = {"default": "demo-model", "api_key": placeholder}
        platforms = [f"plat_{i}" for i in range(10)]
        # 10 platforms: some missing context_engine, some empty [], some already containing context_engine, one non-list
        orig_pts = {
            "plat_0": [],
            "plat_1": ["terminal", "web"],
            "plat_2": ["context_engine", "memory"],
            "plat_3": ["web"],
            "plat_4": ["terminal"],
            "plat_5": [],
            "plat_6": ["context_engine"],
            "plat_7": ["search", "context_engine", "terminal"],
            "plat_8": ["skills"],
            "plat_9": None,  # non-list must be left untouched
        }
        orig_cfg = {
            "model": model_cfg,
            "custom_key": "keep_me",
            "context": {"engine": "live_compact"},
            "plugins": {"enabled": ["live_compact"], "disabled": []},
            "platform_toolsets": orig_pts,
        }
        original_bytes = yaml.safe_dump(orig_cfg, allow_unicode=True, sort_keys=False).encode("utf-8")
        cfg_path.write_bytes(original_bytes)
        orig_top_keys = set(orig_cfg.keys())
        orig_model_bytes = dict(model_cfg)

        rc, report = self._run_cli("--fix", "--hermes-home", str(home))
        self.assertEqual(rc, 0, report.get("issues"))

        after = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        # Top-level key set must be exactly unchanged (no DEFAULT_CONFIG pollution)
        self.assertEqual(set(after.keys()), orig_top_keys, f"unexpected keys diff: {set(after) ^ orig_top_keys}")
        self.assertEqual(after["model"], orig_model_bytes)
        self.assertEqual(after["model"]["api_key"], placeholder)
        self.assertIn(placeholder, cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(after["custom_key"], "keep_me")

        # Every original list platform now has context_engine, original items preserved in order, no duplicates
        for pk, pv in orig_pts.items():
            if isinstance(pv, list):
                fixed = after["platform_toolsets"][pk]
                self.assertIsInstance(fixed, list)
                self.assertIn("context_engine", fixed, pk)
                self.assertEqual(fixed[: len(pv)], pv, f"{pk} original items/order changed: {fixed} vs {pv}")
                self.assertEqual(fixed.count("context_engine"), 1)
                expected_len = len(pv) + (0 if "context_engine" in [str(x) for x in pv] else 1)
                self.assertEqual(len(fixed), expected_len)
            else:
                self.assertEqual(after["platform_toolsets"][pk], pv)
        self.assertEqual(set(after["platform_toolsets"].keys()), set(orig_pts.keys()))

        # Backup exists in target home and matches exact pre-fix bytes
        backups = list(home.glob("config.yaml.bak-live-compact-*"))
        self.assertTrue(backups, "expected config.yaml.bak-live-compact-* backup")
        self.assertTrue(any(b.read_bytes() == original_bytes for b in backups))

        # Idempotency: running --fix a second time adds nothing / keeps toolset lists identical
        rc2, _ = self._run_cli("--fix", "--hermes-home", str(home))
        self.assertEqual(rc2, 0)
        after2 = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(after2["platform_toolsets"], after["platform_toolsets"])
        self.assertEqual(set(after2.keys()), orig_top_keys)

        # Read-only diagnosis afterwards has no platform_toolsets / toolset warn
        rc_ro, ro = self._run_cli("--hermes-home", str(home))
        self.assertEqual(rc_ro, 0, ro.get("issues"))
        toolset_issues = [
            i for i in ro["issues"]
            if i["level"] == "WARN" and ("TOOLSET" in i["code"] or "toolsets" in i["message"] or "platform_toolsets" in i["code"])
        ]
        self.assertEqual(toolset_issues, [])

        # --rollback-to-compressor rolls back engine only, keeps platform_toolsets fixes, no top-level pollution
        rc_rb, _ = self._run_cli("--rollback-to-compressor", "--hermes-home", str(home))
        self.assertEqual(rc_rb, 0)
        after_rb = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(set(after_rb.keys()), orig_top_keys)
        self.assertEqual(after_rb["context"]["engine"], "compressor")
        self.assertEqual(after_rb["platform_toolsets"], after["platform_toolsets"])
        self.assertEqual(after_rb["model"]["api_key"], placeholder)

    @unittest.skipIf(yaml is None, "PyYAML required")
    def test_fix_hermes_home_isolation_against_env_hermes_home(self):
        """Explicit --hermes-home A wins over HERMES_HOME=B: A modified+backed up, B byte-identical."""
        home_a = self.dir / "home_a"
        home_b = self.dir / "home_b"
        self._install_fake_pkg(home_a)
        home_b.mkdir(parents=True)

        cfg_a = home_a / "config.yaml"
        orig_a = (
            b'context:\n  engine: "live_compact"\n'
            b'platform_toolsets:\n  telegram: []\n  discord: ["terminal"]\n'
            b'marker_a: "only_in_a"\n'
        )
        cfg_a.write_bytes(orig_a)

        cfg_b = home_b / "config.yaml"
        orig_b = (
            b'context:\n  engine: "compressor"\n'
            b'platform_toolsets:\n  telegram: ["other"]\n'
            b'marker_b: "only_in_b_do_not_touch"\n'
        ).replace(b'["other"]', b'["context_engine"]')
        cfg_b.write_bytes(orig_b)

        env = dict(os.environ)
        env["HERMES_HOME"] = str(home_b)
        rc, report = self._run_cli("--fix", "--hermes-home", str(home_a), env=env)
        self.assertEqual(rc, 0, report.get("issues"))
        self.assertEqual(Path(report["summary"]["hermes_home"]), home_a.resolve())

        # A modified + backed up inside A
        after_a = yaml.safe_load(cfg_a.read_text(encoding="utf-8"))
        self.assertIn("context_engine", after_a["platform_toolsets"]["telegram"])
        self.assertIn("context_engine", after_a["platform_toolsets"]["discord"])
        self.assertEqual(after_a["marker_a"], "only_in_a")
        backups_a = list(home_a.glob("config.yaml.bak-live-compact-*"))
        self.assertTrue(backups_a, "backup must be created under directory A")
        self.assertTrue(any(b.read_bytes() == orig_a for b in backups_a))

        # B completely untouched: bytes identical and no backups in B
        self.assertEqual(cfg_b.read_bytes(), orig_b)
        self.assertEqual(list(home_b.glob("config.yaml.bak-live-compact-*")), [])
        self.assertEqual(list(home_b.iterdir()), [cfg_b])

    @unittest.skipIf(yaml is None, "PyYAML required")
    def test_readonly_detects_toolset_gating_and_never_calls_hermes_cli_config(self):
        """Read-only warns on missing toolsets; load/save never import hermes_cli.config; non-dict yaml safe."""
        home = self.dir / ".hermes"
        home.mkdir(parents=True)
        cfg_path = home / "config.yaml"
        cfg_path.write_text(
            'context:\n  engine: "compressor"\n'
            'enabled_toolsets:\n  - "terminal"\n'
            'platform_toolsets:\n'
            '  telegram: []\n'
            '  discord: ["terminal"]\n'
            '  cli: ["context_engine", "terminal"]\n'
            '  other: null\n',
            encoding="utf-8",
        )

        # Guard: raise if hermes_cli.config is ever imported by config load/save
        import builtins
        real_import = builtins.__import__
        def guarded_import(name, *args, **kwargs):
            if name == "hermes_cli.config" or name.startswith("hermes_cli"):
                raise AssertionError(f"diagnose must not import {name}")
            return real_import(name, *args, **kwargs)

        builtins.__import__ = guarded_import
        try:
            cfg, backend, err = self.mod._load_config_dict(home)
            self.assertIsNone(err)
            self.assertEqual(set(cfg.keys()), {"context", "enabled_toolsets", "platform_toolsets"})
            # Direct save to a separate probe file's home
            probe_home = self.dir / "probe_home"
            probe_home.mkdir()
            (probe_home / "config.yaml").write_text('custom: 1\n', encoding="utf-8")
            self.mod._save_config_dict(probe_home, {"custom": 2})
            self.assertEqual(yaml.safe_load((probe_home / "config.yaml").read_text(encoding="utf-8")), {"custom": 2})

            # Verify --fix also runs without importing hermes_cli.config (on a separate copy of home)
            import shutil as _shutil
            fix_home = self.dir / "fix_home"
            _shutil.copytree(home, fix_home)
            rep_fix = self.mod.run_diagnosis(fix_home, auto_fix=True)
            self.assertTrue(rep_fix["summary"]["healthy"], rep_fix["issues"])
            fixed_codes = {i["code"] for i in rep_fix["issues"]}
            self.assertNotIn("TOOLSET_MISSING_CONTEXT_ENGINE", fixed_codes)
            self.assertNotIn("PLATFORM_TOOLSETS_MISSING_CONTEXT_ENGINE", fixed_codes)
        finally:
            builtins.__import__ = real_import

        rep = self.mod.run_diagnosis(home)
        warn_codes = {i["code"] for i in rep["issues"] if i["level"] == "WARN"}
        self.assertIn("TOOLSET_MISSING_CONTEXT_ENGINE", warn_codes)
        self.assertIn("PLATFORM_TOOLSETS_MISSING_CONTEXT_ENGINE", warn_codes)
        pt_issues = [i for i in rep["issues"] if i["code"] == "PLATFORM_TOOLSETS_MISSING_CONTEXT_ENGINE"]
        self.assertEqual(len(pt_issues), 1)
        self.assertIn("telegram", pt_issues[0]["message"])
        self.assertIn("discord", pt_issues[0]["message"])
        listed_part = pt_issues[0]["message"].split("（空列表 [] 也会禁用全部工具集）: ", 1)[1].split("；", 1)[0]
        self.assertEqual(listed_part.split(", "), ["telegram", "discord"])

        # Empty / non-dict YAML handled safely without crashing
        for raw_text in ("", "# only comments\n", "- a\n- b\n"):
            cfg_path.write_text(raw_text, encoding="utf-8")
            c2, _, e2 = self.mod._load_config_dict(home)
            self.assertIsNone(e2)
            self.assertEqual(c2, {})

    @unittest.skipIf(yaml is None, "PyYAML required")
    def test_enabled_toolsets_fix_idempotent_and_no_platform_toolsets_created(self):
        """enabled_toolsets lists get context_engine appended idempotently; absent platform_toolsets stays absent."""
        home = self.dir / ".hermes"
        self._install_fake_pkg(home)
        cfg_path = home / "config.yaml"
        cfg_path.write_text(
            'context:\n  engine: "live_compact"\n'
            'plugins:\n  enabled: ["live_compact"]\n'
            'enabled_toolsets:\n  - "terminal"\n'
            'agent:\n  enabled_toolsets:\n    - "web"\n    - "terminal"\n'
            'keep_nested:\n  a: 1\n',
            encoding="utf-8",
        )
        before_keys = set(yaml.safe_load(cfg_path.read_text(encoding="utf-8")).keys())

        import builtins
        real_import = builtins.__import__
        def guarded_import(name, *args, **kwargs):
            if name == "hermes_cli" or name.startswith("hermes_cli."):
                raise AssertionError(f"diagnose must not import {name}")
            return real_import(name, *args, **kwargs)

        builtins.__import__ = guarded_import
        try:
            for _ in range(2):  # run twice to verify idempotency
                rep = self.mod.run_diagnosis(home, auto_fix=True)
                self.assertEqual(rep["summary"]["healthy"], True)
                data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
                self.assertEqual(data["enabled_toolsets"], ["terminal", "context_engine"])
                self.assertEqual(data["agent"]["enabled_toolsets"], ["web", "terminal", "context_engine"])
                self.assertEqual(data["keep_nested"], {"a": 1})
                self.assertNotIn("platform_toolsets", data)
                self.assertEqual(set(data.keys()), before_keys)
                codes = {i["code"] for i in rep["issues"]}
                self.assertNotIn("TOOLSET_MISSING_CONTEXT_ENGINE", codes)
                self.assertNotIn("PLATFORM_TOOLSETS_MISSING_CONTEXT_ENGINE", codes)
        finally:
            builtins.__import__ = real_import

    @unittest.skipIf(yaml is None, "PyYAML required for raw config assertions")
    def test_builtin_fallback_yaml_parser_without_pyyaml(self):
        """When PyYAML is absent, --fix refuses lossy write-back and leaves config.yaml byte-identical."""
        home = self.dir / ".hermes"
        self._install_fake_pkg(home)
        cfg_path = home / "config.yaml"
        placeholder = "$" + "{DEMO_API_KEY}"
        cfg_path.write_text(
            "custom_providers:\n"
            "  - name: p1\n"
            "    base_url: http://127.0.0.1:9000/v1\n"
            "context:\n"
            '  engine: "compressor"\n'
            "plugins:\n"
            "  enabled:\n"
            "    - live_compact\n"
            "platform_toolsets:\n"
            "  telegram: []\n",
            encoding="utf-8",
        )
        original_bytes = cfg_path.read_bytes()
        orig_find = self.mod._find_yaml_module
        orig_ext = self.mod._get_external_yaml_python
        self.mod._find_yaml_module = lambda: None
        self.mod._get_external_yaml_python = lambda: None
        try:
            rep = self.mod.run_diagnosis(home, auto_fix=True)
            self.assertFalse(rep["summary"]["healthy"], rep)
            codes = {i["code"] for i in rep["issues"]}
            self.assertIn("CONFIG_WRITE_REFUSED", codes)
            self.assertEqual(cfg_path.read_bytes(), original_bytes, "config.yaml must NOT be modified without real PyYAML")
            self.assertEqual(list(home.glob("config.yaml.bak-live-compact-*")), [])
        finally:
            self.mod._find_yaml_module = orig_find
            self.mod._get_external_yaml_python = orig_ext

if __name__ == "__main__":
    unittest.main(verbosity=2)
