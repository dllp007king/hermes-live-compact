"""Tests for live_compact/rates.py (NEXT.md §3 P1-2). Pure stdlib, offline.

Run from project root:
    ~/.hermes/cache/scratch/pytest-venv/bin/python -m pytest tests/test_rates.py -q
"""

from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from live_compact import rates  # noqa: E402


def _approx(got, want, rel=0.01):
    return len(got) == len(want) and all(abs(g - w) <= rel * abs(w) for g, w in zip(got, want))


class LocalRateCardTests(unittest.TestCase):
    def test_golden_ch_06141(self):
        # 0.6 kW * $0.085/kWh = $0.051/h + $0.5631/h depreciation = $0.6141/h.
        card = rates.local_rate_card(
            power_kw=0.6,
            kwh_price_usd=0.085,
            depreciation_usd_per_hour=0.5631,
            prefill_tok_s=2000,
            decode_tok_s=80,
        )
        self.assertTrue(_approx(card, [0.0853, 0.00853, 2.13]), card)

    def test_cache_read_ratio(self):
        card = rates.local_rate_card(0.6, 0.085, 0.56, 2000, 80)
        self.assertAlmostEqual(card[1] / card[0], 0.1, places=9)
        self.assertAlmostEqual(card[2] / card[0], 25.0, places=9)

    def test_zero_cost_is_zero_card(self):
        self.assertEqual(rates.local_rate_card(0, 0, 0, 2000, 80), [0.0, 0.0, 0.0])

    def test_invalid_speeds_raise(self):
        with self.assertRaises(ValueError):
            rates.local_rate_card(0.6, 0.085, 0.56, 0, 80)
        with self.assertRaises(ValueError):
            rates.local_rate_card(0.6, 0.085, 0.56, 2000, -1)
        with self.assertRaises(ValueError):
            rates.local_rate_card(0.6, 0.085, 0.56, 2000, 80, cache_read_speed_ratio=0)


class CatalogTests(unittest.TestCase):
    def test_known_models(self):
        self.assertEqual(rates.catalog_rates("deepseek-flash"), [0.15, 0.003, 0.6])
        self.assertEqual(rates.catalog_rates("deepseek-v4-flash"), [0.15, 0.003, 0.6])
        self.assertEqual(rates.catalog_rates("deepseek-v4.1-flash"), [0.15, 0.003, 0.6])
        self.assertEqual(rates.catalog_rates("deepseek-v4-pro"), [0.66, 0.022, 1.98])
        self.assertEqual(rates.catalog_rates("gpt-6.3-astra"), [8, 0.4, 40])
        self.assertEqual(rates.catalog_rates("gpt-5.4"), [2.5, 0.25, 15])

    def test_case_insensitive_and_unknown(self):
        self.assertEqual(rates.catalog_rates("GPT-5.4"), [2.5, 0.25, 15])
        self.assertIsNone(rates.catalog_rates("no-such-model"))
        self.assertIsNone(rates.catalog_rates(None))
        self.assertIsNone(rates.catalog_rates(""))

    def test_pricing_cliff(self):
        self.assertEqual(rates.pricing_cliff_tokens("gpt-5.4"), 272000)
        self.assertIsNone(rates.pricing_cliff_tokens("gpt-6.3-astra"))
        self.assertIsNone(rates.pricing_cliff_tokens("no-such-model"))


class ResolveRateCardTests(unittest.TestCase):
    def test_metered_default_and_fallback(self):
        card, regime = rates.resolve_rate_card("gpt-5.4", None, {})
        self.assertEqual((card, regime), ([2.5, 0.25, 15], "metered"))
        card, regime = rates.resolve_rate_card("unknown-model", "metered", {})
        self.assertEqual((card, regime), (rates.UNLISTED_CLOUD_RATES, "metered"))
        card, regime = rates.resolve_rate_card(None, "metered", {})
        self.assertEqual(regime, "metered")

    def test_unknown_mode_falls_back_to_metered(self):
        _, regime = rates.resolve_rate_card("gpt-5.4", "bogus", {})
        self.assertEqual(regime, "metered")

    def test_flat_returns_local_compute_rates(self):
        card, regime = rates.resolve_rate_card("gpt-5.4", "flat", {})
        self.assertEqual((card, regime), (rates.LOCAL_COMPUTE_RATES, "flat"))

    def test_local_mode_uses_config(self):
        card, regime = rates.resolve_rate_card("some-model", "local", {})
        self.assertEqual(regime, "local")
        self.assertTrue(_approx(card, [0.0853, 0.00853, 2.13]), card)  # DEFAULTS, 1%

    def test_local_mode_custom_config(self):
        cfg = {
            "local_power_kw": 1.0,
            "local_kwh_price_usd": 0.10,
            "local_depreciation_usd_per_hour": 0.0,
            "local_prefill_tok_s": 1000,
            "local_decode_tok_s": 50,
        }
        card, regime = rates.resolve_rate_card("m", "local", cfg)
        self.assertEqual(regime, "local")
        # C_h = $0.10/h -> c = 0.1/3600 USD/s; /1000 prefill, /10000 cache-read, /50 decode.
        self.assertTrue(_approx(card, [0.02778, 0.002778, 0.5556]), card)

    def test_price_overrides_beat_catalog(self):
        cfg = {"price_overrides": {"gpt-5.4": [1.0, 0.1, 3.0]}}
        card, regime = rates.resolve_rate_card("gpt-5.4", "metered", cfg)
        self.assertEqual((card, regime), ([1.0, 0.1, 3.0], "metered"))

    def test_explicit_rates_win(self):
        card, regime = rates.resolve_rate_card("gpt-5.4", "metered", {}, explicit_rates=[9, 0.9, 45])
        self.assertEqual((card, regime), ([9.0, 0.9, 45.0], "metered"))

    def test_auto_lan_is_local(self):
        for url in (
            "http://127.0.0.1:8080/v1",
            "http://localhost:11434/v1",
            "http://" + ".".join(("192", "168", "1", "10")) + ":8000/v1",
            "http://10.0.0.5:8000/v1",
            "http://172.31.255.1/v1",
        ):
            card, regime = rates.resolve_rate_card("some-model", "auto", {"base_url": url})
            self.assertEqual(regime, "local", url)

    def test_auto_public_is_metered(self):
        for url in ("https://api.openai.com/v1", "http://8.8.8.8/v1", "http://172.32.0.1/v1"):
            card, regime = rates.resolve_rate_card("gpt-5.4", "auto", {"base_url": url})
            self.assertEqual((card, regime), ([2.5, 0.25, 15], "metered"), url)

    def test_auto_provider_and_model_name(self):
        _, regime = rates.resolve_rate_card("m", "auto", {"provider": "ollama"})
        self.assertEqual(regime, "local")
        _, regime = rates.resolve_rate_card("deepseek1214Q2local", "auto", {})
        self.assertEqual(regime, "local")
        _, regime = rates.resolve_rate_card("gpt-5.4", "auto", {"provider": "openai"})
        self.assertEqual(regime, "metered")


class DefaultsKeysTests(unittest.TestCase):
    def test_engine_defaults_carry_rate_keys(self):
        tree = ast.parse((ROOT / "live_compact" / "engine.py").read_text(encoding="utf-8"))
        def _is_defaults(node):
            if isinstance(node, ast.Assign):
                return any(isinstance(t, ast.Name) and t.id == "DEFAULTS" for t in node.targets)
            return isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == "DEFAULTS"

        defaults = next(n.value for n in tree.body if _is_defaults(n))
        values = {k.value: ast.literal_eval(v) for k, v in zip(defaults.keys, defaults.values)}
        self.assertEqual(values["billing_mode"], "metered")
        self.assertEqual(values["local_power_kw"], 0.6)
        self.assertEqual(values["local_kwh_price_usd"], 0.085)
        self.assertEqual(values["local_depreciation_usd_per_hour"], 0.56)
        self.assertEqual(values["local_prefill_tok_s"], 2000)
        self.assertEqual(values["local_decode_tok_s"], 80)
        self.assertEqual(values["cache_read_speed_ratio"], 10.0)
        self.assertEqual(values["cache_write_multiplier"], 1.0)
        self.assertEqual(values["price_overrides"], {})


if __name__ == "__main__":
    unittest.main()
