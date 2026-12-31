"""Panel sync guard for the new Penro / billing config keys.

The three panel surfaces (desktop ``plugin.js``, dashboard ``dist/index.js``
and the ``plugin_api.py`` static fallback) must stay in lockstep with
``engine.py`` ``DEFAULTS``. This test is intentionally strict about the new
keys: if ``engine.py`` does not declare one yet, the equality test fails
loudly instead of silently passing (panel-first work lands ahead of the
engine lane; the merge must not drop these keys).

Run:
    ~/.hermes/cache/scratch/pytest-venv/bin/python -m pytest tests/test_panel_sync.py -q
"""

from __future__ import annotations

import ast
import json
import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_DIR = REPO_ROOT / "live_compact"
DESKTOP_JS = PLUGIN_DIR / "desktop" / "plugin.js"
DASHBOARD_JS = PLUGIN_DIR / "dashboard" / "dist" / "index.js"
PLUGIN_API = PLUGIN_DIR / "dashboard" / "plugin_api.py"
ENGINE_PY = PLUGIN_DIR / "engine.py"

# New DEFAULTS keys (NEXT.md §2/§3) with their agreed defaults.
EXPECTED_NEW = {
    "output_reserve_tokens": 0,
    "max_changes_econ": 4,
    "max_changes_urgent": 8,
    "billing_mode": "metered",
    "local_power_kw": 0.6,
    "local_kwh_price_usd": 0.085,
    "local_depreciation_usd_per_hour": 0.56,
    "local_prefill_tok_s": 2000,
    "local_decode_tok_s": 80,
    "cache_read_speed_ratio": 10.0,
    "cache_write_multiplier": 1.0,
    "penro_preset": "latest",
    "active_work_hysteresis": 2.0,
    "price_overrides": {},
}

# Display unit per new key ('' = no unit: enum or JSON object).
EXPECTED_UNITS = {
    "output_reserve_tokens": "tok",
    "max_changes_econ": "次",
    "max_changes_urgent": "次",
    "billing_mode": "",
    "local_power_kw": "kW",
    "local_kwh_price_usd": "$",
    "local_depreciation_usd_per_hour": "$",
    "local_prefill_tok_s": "tok/s",
    "local_decode_tok_s": "tok/s",
    "cache_read_speed_ratio": "×",
    "cache_write_multiplier": "×",
    "penro_preset": "",
    "active_work_hysteresis": "×",
    "price_overrides": "",
}


def _defaults_dict_from_py(path: Path, *, dict_only: bool = False) -> dict:
    """Return the first (or, if dict_only, the dict-literal) ``DEFAULTS`` assignment."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        targets = []
        value = None
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        else:
            continue
        if not any(isinstance(t, ast.Name) and t.id == "DEFAULTS" for t in targets):
            continue
        if value is None:
            continue
        if dict_only and not isinstance(value, ast.Dict):
            continue
        return ast.literal_eval(value)
    raise AssertionError(f"DEFAULTS assignment not found in {path}")


def _slice(text: str, start_marker: str, end_marker: str) -> str:
    start = text.index(start_marker)
    end = text.index(end_marker, start)
    return text[start:end]


def _js_scalar(raw: str):
    raw = raw.strip().rstrip(",")
    if raw == "true":
        return True
    if raw == "false":
        return False
    if raw == "null":
        return None
    return json.loads(raw)


class PanelSyncTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.desktop_js = DESKTOP_JS.read_text(encoding="utf-8")
        cls.dashboard_js = DASHBOARD_JS.read_text(encoding="utf-8")
        cls.engine_defaults = _defaults_dict_from_py(ENGINE_PY)
        cls.api_fallback = _defaults_dict_from_py(PLUGIN_API, dict_only=True)

        pg = _slice(cls.desktop_js, "const PARAM_GROUPS", "const SIMPLE_KEYS")
        cls.param_keys = set(re.findall(r'"key":\s*"([a-z_0-9]+)"', pg))
        cls.param_block = pg

        fb = _slice(cls.desktop_js, "const FALLBACK_DEFAULTS", "const PARAM_GROUPS")
        cls.fallback_js = {}
        for m in re.finditer(r'^\s*"([a-z_0-9]+)":\s*(.+?),\s*$', fb, re.M):
            cls.fallback_js[m.group(1)] = _js_scalar(m.group(2))

        ub = _slice(cls.desktop_js, "const UNIT_BY_KEY", "function paramUnit")
        cls.units = dict(re.findall(r"([a-z_0-9]+):\s*'([^']*)'", ub))

        sk = _slice(cls.desktop_js, "const SIMPLE_KEYS", "const UNIT_BY_KEY")
        cls.simple_keys = set(re.findall(r"'([a-z_0-9]+)'", sk))

        cf = _slice(cls.dashboard_js, "const COMMON_FIELDS", "function LiveCompactDashPage")
        cls.common_fields = dict(
            re.findall(r'\["([a-z_0-9]+)",\s*"([^"]+)"\]', cf)
        )

    def test_engine_keys_subset_of_all_panels(self) -> None:
        engine_keys = set(self.engine_defaults)
        missing_desktop = engine_keys - self.param_keys - {"engine_mode"}
        missing_dashboard = engine_keys - set(self.common_fields)
        missing_fallback = engine_keys - set(self.api_fallback)
        self.assertEqual(missing_desktop, set(), "desktop PARAM_GROUPS missing engine keys")
        self.assertEqual(missing_dashboard, set(), "dashboard COMMON_FIELDS missing engine keys")
        self.assertEqual(missing_fallback, set(), "plugin_api fallback missing engine keys")

    def test_new_keys_in_all_panels(self) -> None:
        for key in EXPECTED_NEW:
            self.assertIn(key, self.param_keys, f"PARAM_GROUPS missing {key}")
            self.assertIn(key, self.fallback_js, f"FALLBACK_DEFAULTS missing {key}")
            self.assertIn(key, self.common_fields, f"COMMON_FIELDS missing {key}")
            self.assertIn(key, self.api_fallback, f"plugin_api fallback missing {key}")

    def test_new_keys_have_chinese_label_and_hint(self) -> None:
        for key in EXPECTED_NEW:
            field = re.search(
                rf'\{{"key":\s*"{key}",\s*"kind":\s*"[^"]+",\s*"label":\s*"([^"]+)",\s*"hint":\s*"([^"]+)"',
                self.param_block,
            )
            self.assertIsNotNone(field, f"PARAM_GROUPS field for {key} lacks label/hint")
            self.assertRegex(field.group(1), r"[\u4e00-\u9fff]", f"{key} label not Chinese")
            self.assertRegex(field.group(2), r"[\u4e00-\u9fff]", f"{key} hint not Chinese")
            self.assertRegex(
                self.common_fields[key], r"[\u4e00-\u9fff]", f"{key} dashboard label not Chinese"
            )

    def test_plugin_api_fallback_new_defaults_match_expected(self) -> None:
        for key, expected in EXPECTED_NEW.items():
            self.assertEqual(self.api_fallback[key], expected, f"plugin_api fallback {key}")

    def test_fallback_defaults_js_new_values_match_expected(self) -> None:
        for key, expected in EXPECTED_NEW.items():
            self.assertEqual(self.fallback_js[key], expected, f"FALLBACK_DEFAULTS {key}")

    def test_engine_new_defaults_equal_plugin_api_fallback(self) -> None:
        missing = [k for k in EXPECTED_NEW if k not in self.engine_defaults]
        self.assertEqual(
            missing, [], f"engine.py DEFAULTS 尚未加入新键（engine lane 待合入）: {missing}"
        )
        for key, expected in EXPECTED_NEW.items():
            self.assertEqual(self.engine_defaults[key], expected, f"engine DEFAULTS {key}")
            self.assertEqual(
                self.api_fallback[key],
                self.engine_defaults[key],
                f"plugin_api fallback {key} != engine DEFAULTS",
            )

    def test_unit_mapping_new_keys(self) -> None:
        for key, expected_unit in EXPECTED_UNITS.items():
            self.assertIn(key, self.units, f"UNIT_BY_KEY missing {key}")
            self.assertEqual(self.units[key], expected_unit, f"UNIT_BY_KEY[{key}]")
        # Only the token key may carry 'tok'; counts / speeds / money / ratios must not.
        non_token = set(EXPECTED_UNITS) - {"output_reserve_tokens"}
        for key in non_token:
            self.assertNotEqual(self.units[key], "tok", f"{key} wrongly marked as tok")

    def test_simple_keys_only_billing_mode_among_new(self) -> None:
        self.assertIn("billing_mode", self.simple_keys)
        for key in EXPECTED_NEW:
            if key != "billing_mode":
                self.assertNotIn(key, self.simple_keys, f"{key} must stay developer-only")

    def test_status_shows_l3_fold_calls_preset_and_billing(self) -> None:
        norm = _slice(self.desktop_js, "function normalizeStatus", "/* 错误边界")
        for token in ("l3_fold_calls", "l3FoldCalls", "penro_preset", "billing_mode"):
            self.assertIn(token, norm, f"normalizeStatus missing {token}")
        for token in ("s.l3FoldCalls", "s.penroPreset", "s.billingMode"):
            self.assertIn(token, self.desktop_js, f"status area does not display {token}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
