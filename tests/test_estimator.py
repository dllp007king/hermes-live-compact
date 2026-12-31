"""Penro estimator tests (P1-2): golden c_fix/rent/payback, tau bounds/damping,
presets, braking margin, lambda tiers, decide() due logic, state persistence.

Run: pytest tests/test_estimator.py tests/test_live_compact.py -q -k 'Fold or Estimator or Window'
"""

from __future__ import annotations

import json
import shutil
import sys
import unittest
import uuid
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# Reuse the agent-stub install from the main suite when present; engine.py has
# its own fallback ContextEngine, so importing engine directly is safe either way.
try:
    import tests.test_live_compact  # noqa: F401  (installs the ContextEngine stub)
except Exception:
    pass

from live_compact.engine import (  # noqa: E402
    DEFAULTS,
    LiveCompactEngine,
    PenroEstimator,
    _penro_rate_card,
    compute_fixed_compaction_cost,
    compute_rework_cost,
    economic_occupancy_floor,
    min_economic_relief,
    penro_decide,
    resolve_penro_lambda,
)

TMP_ROOT = Path(__file__).resolve().parent / ".tmp_runs"
TMP_ROOT.mkdir(parents=True, exist_ok=True)


def _node(tokens: int) -> dict:
    return {"tokens": tokens}


def _decide(est, *, latest=700_000, usable=838_860, rates=(0.15, 0.003, 0.6),
            done=200_000, active=(), summaries=(), preset="latest", **kw):
    inv = {
        "done": [_node(done)] if done else [],
        "active": [_node(t) for t in active],
        "summaries": [_node(t) for t in summaries],
        "post_done_non_work": 9400, "post_summary_suffix": 0,
    }
    return penro_decide(est, inv, latest=latest, usable=usable, rates=rates,
                        preset=preset, **kw)


class GoldenTableTests(unittest.TestCase):
    """NEXT.md section 3 golden table: latest=700k, removed=200k, summary=8k, suffix=10k."""

    def test_deepseek_flash(self):
        rates, cliff, regime = _penro_rate_card("deepseek-flash")
        self.assertEqual(rates, (0.15, 0.003, 0.6))
        self.assertEqual(regime, "known_cloud")
        c_fix = compute_fixed_compaction_cost(rates, 1.0, 700_000, 8000, 10_000)
        self.assertEqual(c_fix, 2_790_000)
        self.assertAlmostEqual(c_fix / 192_000, 14.5, places=1)  # rent 192k/step

    def test_gpt_astra(self):
        rates, _, _ = _penro_rate_card("gpt-6.3-astra")
        c_fix = compute_fixed_compaction_cost(rates, 1.0, 700_000, 8000, 10_000)
        self.assertEqual(c_fix, 1_690_000)
        self.assertAlmostEqual(c_fix / 192_000, 8.8, places=1)

    def test_local_time_cost(self):
        rates, _, regime = _penro_rate_card("anything", engine_mode="local")
        self.assertEqual(regime, "local")
        c_fix = compute_fixed_compaction_cost(rates, 1.0, 700_000, 8000, 10_000)
        self.assertEqual(c_fix, 2_790_000)
        self.assertAlmostEqual(c_fix / 192_000, 14.5, places=1)

    def test_gpt54_pricing_cliff(self):
        _, cliff, _ = _penro_rate_card("gpt-5.4")
        self.assertEqual(cliff, 272_000)

    def test_unlisted_fallback(self):
        rates, cliff, regime = _penro_rate_card("no-such-model-xyz")
        self.assertEqual((rates, cliff, regime), ((1, 0.05, 5), None, "unlisted_cloud"))

    def test_rework_cost(self):
        # deepseek-flash: kOut=200, kRewrite=49 -> 700k + 200*350 + 49*400
        self.assertEqual(compute_rework_cost((0.15, 0.003, 0.6), 1.0, 700_000), 789_600)

    def test_paper_v1_no_clamp(self):
        # paper-v1: c=0.02, o=4 unclamped -> same numbers here (c<0.10, o>50c).
        # Use a card where clamping bites: [1, 0.5, 2] -> latest clamps c* to 0.10.
        self.assertEqual(
            compute_fixed_compaction_cost((1, 0.5, 2), 1.0, 700_000, 8000, 10_000, preset="latest"),
            700_000 + 50 * 8000 + 9 * 10_000,
        )
        self.assertEqual(
            compute_fixed_compaction_cost((1, 0.5, 2), 1.0, 700_000, 8000, 10_000, preset="paper-v1"),
            700_000 + 4 * 8000 + 1 * 10_000,
        )


class TauTests(unittest.TestCase):
    def test_cold_start(self):
        est = PenroEstimator()
        self.assertEqual(est.tau, 10.0)
        self.assertEqual(est.base_tau, 10.0)

    def test_ewma_mapping_and_damping(self):
        est = PenroEstimator()
        est.observe_reuse(20)  # mapped = 20/ln2 ~ 28.85
        self.assertAlmostEqual(est.tau, 0.25 * (20 / 0.6931471805599453) + 0.75 * 10, places=6)
        self.assertAlmostEqual(est.base_tau, est.tau)

    def test_single_step_delta_at_most_8_and_bounds(self):
        est = PenroEstimator()
        prev = est.tau
        for _ in range(30):
            est.observe_reuse(1000)
            self.assertLessEqual(est.tau - prev, 8.0)
            self.assertLessEqual(est.tau, 40.0)
            prev = est.tau
        self.assertEqual(est.tau, 40.0)
        prev = est.tau
        for _ in range(30):
            est.observe_reuse(1)
            self.assertGreaterEqual(prev - est.tau, -8.0)
            self.assertGreaterEqual(est.tau, 4.0)
            prev = est.tau
        self.assertEqual(est.tau, 4.0)

    def test_archive_miss_boosts_tau_not_base_tau(self):
        est = PenroEstimator()
        est.observe_reuse(1, is_archive_miss=True)  # target = 10 * 1.35
        self.assertAlmostEqual(est.tau, 0.25 * 13.5 + 0.75 * 10, places=6)
        self.assertEqual(est.base_tau, 10.0)
        self.assertEqual(est.archive_misses, 1)
        self.assertEqual(est.get_done_miss_rate(), 1.0)  # 1 / min(4, max(1, 0))

    def test_done_miss_rate_experimental_uses_all_compactions(self):
        est = PenroEstimator("experimental")
        est.archive_misses, est.done_compactions = 2.0, 2.0
        self.assertEqual(est.get_done_miss_rate(), 1.0)
        latest = PenroEstimator()
        latest.archive_misses, latest.done_compactions = 2.0, 2.0
        self.assertEqual(latest.get_done_miss_rate(), 1.0)  # 2 / min(4, 2)


class OffloadQTests(unittest.TestCase):
    def test_prior_cold_start_and_floor(self):
        est = PenroEstimator()
        self.assertAlmostEqual(est.get_offload_prior(), 0.1, places=6)

    def test_effective_sample_cap_20_with_rescaling(self):
        est = PenroEstimator()
        for _ in range(60):
            est.observe_offload(True)
        self.assertLessEqual(est.offload_alpha + est.offload_beta, 20.0 + 1e-9)
        self.assertGreater(est.get_offload_prior(), 0.1)
        self.assertLessEqual(est.get_offload_prior(), 0.85)


class StepStatsTests(unittest.TestCase):
    def test_winsorize_and_window_20(self):
        est = PenroEstimator()
        est.prev_latest = 0
        for i in range(30):
            est.observe_step(1000 * (i + 1), 12000)  # deltas 1000 each, then winsorized cap
        self.assertEqual(len(est.deltas), 20)
        self.assertTrue(all(d <= 12000 for d in est.deltas))

    def test_step_stats_values(self):
        est = PenroEstimator()
        stats = est.get_step_stats()  # init [480, 915, 1584, 2024]
        self.assertEqual(stats["gMax"], 2024.0)
        self.assertEqual(stats["gP90"], 2024.0)  # floor(0.9*4)=3
        self.assertAlmostEqual(stats["gMean"], 1250.75)

    def test_braking_margin_bounds(self):
        est = PenroEstimator()
        # cold deltas -> raw 4448 -> clamped to lower bound min(12000, 0.35u)
        self.assertEqual(est.braking_margin(838_860, 12000), 12000)
        self.assertEqual(est.braking_margin(10_000, 12000), 3500)  # 0.35*10000 dominates
        # huge deltas -> upper bound min(24000, 0.35u)
        est.deltas = [12000] * 20
        self.assertEqual(est.braking_margin(838_860, 12000), 24000)
        self.assertEqual(est.braking_margin(100_000, 12000), 24000)
        self.assertEqual(est.braking_margin(50_000, 12000), 17500)  # 0.35*50000


class RatioLearningTests(unittest.TestCase):
    def test_summary_ratio_ewma_and_clamps(self):
        est = PenroEstimator()
        est.observe_compaction({"kind": "append", "removedTokens": 10000, "summaryTokens": 800})
        # ratio 0.08 == cold start -> unchanged
        self.assertAlmostEqual(est.ewma_summary_ratio, 0.08)
        est.observe_compaction({"kind": "append", "removedTokens": 10000, "summaryTokens": 2000})
        self.assertAlmostEqual(est.ewma_summary_ratio, 0.3 * 0.2 + 0.7 * 0.08)
        est.observe_compaction({"kind": "append", "removedTokens": 10000, "summaryTokens": 9900})
        self.assertLessEqual(est.ewma_summary_ratio, 0.35)

    def test_compact_out_ewma(self):
        est = PenroEstimator()
        est.observe_compaction({"kind": "append", "removedTokens": 10000, "summaryTokens": 2000})
        self.assertAlmostEqual(est.ewma_compact_out, 0.3 * 2000 + 0.7 * 1000)
        self.assertEqual(est.expected_summary_out(100_000), min(4500, round(100_000 * est.ewma_summary_ratio)))

    def test_fold_ratio_upper_latest_vs_experimental(self):
        latest = PenroEstimator()
        latest.observe_compaction({"kind": "fold", "removedTokens": 1000, "summaryTokens": 1500, "pool": "fold"})
        self.assertLessEqual(latest.ewma_fold_ratio, 0.7)  # clamped at 0.7 before EWMA
        exp = PenroEstimator("experimental")
        exp.observe_compaction({"kind": "fold", "removedTokens": 1000, "summaryTokens": 1500, "pool": "fold"})
        self.assertAlmostEqual(exp.ewma_fold_ratio, 0.3 * 1.5 + 0.7 * 0.4)
        self.assertGreater(exp.ewma_fold_ratio, 0.7)  # experimental upper is 2

    def test_experimental_carry_steps(self):
        exp = PenroEstimator("experimental")
        for i in range(1, 11):
            exp.observe_step(1000 * i, 12000)
        exp.observe_compaction({"kind": "append", "removedTokens": 100, "summaryTokens": 10})
        self.assertAlmostEqual(exp.carry_steps, 0.7 * 10 + 0.3 * 10)
        self.assertEqual(exp.get_carry_steps(), round(exp.carry_steps))
        latest = PenroEstimator()
        self.assertEqual(latest.get_carry_steps(), round(latest.tau))


class LambdaTests(unittest.TestCase):
    def test_model_tiers(self):
        self.assertEqual(resolve_penro_lambda("gemini-2.5-flash")[0], 2.0)
        self.assertEqual(resolve_penro_lambda("gpt-5.4-mini")[0], 2.0)
        self.assertEqual(resolve_penro_lambda("deepseek-v4-flash")[0], 2.0)
        self.assertEqual(resolve_penro_lambda("gpt-5.4")[0], 1.0)
        self.assertEqual(resolve_penro_lambda("claude-opus-4-7")[0], 1.0)

    def test_unlisted_cloud(self):
        self.assertEqual(resolve_penro_lambda("x", regime="unlisted_cloud")[0], 2.0)
        self.assertEqual(resolve_penro_lambda("x", regime="unlisted_cloud", uncached_observed=True)[0], 3.0)

    def test_override_and_paper(self):
        self.assertEqual(resolve_penro_lambda("gpt-5.4", override=1.5)[0], 1.5)
        self.assertEqual(resolve_penro_lambda("gemini-2.5-flash", preset="paper-v1")[0], 1.0)

    def test_hysteresis_default(self):
        self.assertEqual(DEFAULTS["penro_preset"], "latest")
        self.assertEqual(DEFAULTS["active_work_hysteresis"], 2.0)
        self.assertEqual(resolve_penro_lambda("gpt-5.4")[1], 2.0)


class DecideTests(unittest.TestCase):
    def test_cold_start_not_due_rent_accrues(self):
        est = PenroEstimator()
        d = _decide(est)
        self.assertEqual(d["mode"], "none")
        self.assertEqual(d["done_rent"], d["net_done"])  # rent = savedTokens
        self.assertEqual(d["rent_done"], d["net_done"])
        self.assertEqual(d["max_payback_calls"], 30)  # max(20, 3*10)

    def test_done_due_with_preloaded_rent(self):
        est = PenroEstimator()
        est.rent_done = 10_000_000
        d = _decide(est)
        self.assertTrue(d["done_due"])
        self.assertEqual(d["mode"], "done")

    def test_payback_uses_base_tau(self):
        est = PenroEstimator()
        est.tau, est.base_tau = 40.0, 10.0
        d = _decide(est)
        self.assertEqual(d["done_payback_calls"], 30)  # baseTau, not tau
        self.assertEqual(d["max_payback_calls"], 120)

    def test_freeze_rent_blocks_econ(self):
        est = PenroEstimator()
        est.rent_done = 10_000_000
        d = _decide(est, freeze_rent=True)
        self.assertEqual(d["done_rent"], 0)
        self.assertEqual(d["mode"], "none")

    def test_paper_v1_no_occupancy_floor_or_min_relief(self):
        est = PenroEstimator("paper-v1")
        est.rent_done = 10_000_000
        d = _decide(est, preset="paper-v1", latest=1000, done=200_000)
        self.assertEqual(d["min_relief"], 0)
        self.assertEqual(d["mode"], "done")  # latest=1000 < occupancy floor, paper still due
        est2 = PenroEstimator()
        est2.rent_done = 10_000_000
        self.assertEqual(_decide(est2, latest=1000, done=200_000)["mode"], "none")

    def test_fold_due(self):
        est = PenroEstimator()
        est.rent_summary = 10_000_000
        d = _decide(est, done=0, summaries=(100000, 100000))
        self.assertTrue(d["fold_due"])
        self.assertEqual(d["mode"], "fold")

    def test_occupancy_floor_and_min_relief_formulas(self):
        self.assertEqual(economic_occupancy_floor(838_860), 16000 + int(0.08 * 838_860))
        self.assertEqual(min_economic_relief(838_860), 32000)
        self.assertEqual(economic_occupancy_floor(160_000), min(72000, 96000, 16000 + 12800))
        self.assertEqual(min_economic_relief(160_000), 12000)

    def test_cliff_eligible(self):
        est = PenroEstimator()
        est.rent_done = 0
        d = _decide(est, latest=838_860 - 10000, cliff=272_000 + 10_000)  # headroom 10k <= braking 12k
        self.assertTrue(d["cliff_eligible"])
        d2 = _decide(PenroEstimator(), latest=200_000, cliff=272_000)
        self.assertFalse(d2["cliff_eligible"])  # headroom 72k > braking margin

    def test_k_star_protects_newest_active(self):
        est = PenroEstimator()
        est.rent_active = 10_000_000
        d = _decide(est, done=0, active=(50000, 50000, 50000, 50000))
        self.assertLessEqual(d["best_k"], 3)  # never folds the newest active node
        self.assertGreaterEqual(d["protected_tokens"], 50000)


class EstimatorStateTests(unittest.TestCase):
    def test_roundtrip(self):
        est = PenroEstimator("experimental")
        est.tau, est.base_tau = 17.5, 12.0
        est.rent_done, est.archive_misses, est.done_compactions = 12345.0, 2.0, 3.0
        est.offload_alpha, est.offload_beta = 3.0, 7.0
        back = PenroEstimator.from_state(est.to_state(), preset="experimental")
        self.assertEqual(back.tau, 17.5)
        self.assertEqual(back.rent_done, 12345.0)
        self.assertEqual(back.offload_alpha, 3.0)
        self.assertEqual(back.preset, "experimental")

    def test_backward_compat_missing_state(self):
        est = PenroEstimator.from_state(None)
        self.assertEqual(est.tau, 10.0)
        est2 = PenroEstimator.from_state({"tau": 999})
        self.assertEqual(est2.tau, 40.0)  # clamped

    def test_engine_persists_and_restores_estimator(self):
        tmp = TMP_ROOT / f"t_{uuid.uuid4().hex[:12]}"
        tmp.mkdir(parents=True, exist_ok=False)
        self.addCleanup(shutil.rmtree, tmp, True)
        shadow = tmp / "shadow"
        sid = f"sess_{uuid.uuid4().hex[:8]}"
        cfg = {"shadow_dir": str(shadow), "shadow_max_mb": 64, "engine_mode": "cloud", "enabled": True}
        engine = LiveCompactEngine(config=cfg)
        engine.on_session_start(sid, hermes_home=str(tmp / "hh"))
        engine._estimator.observe_reuse(20)
        engine._estimator.rent_done = 4242.0
        engine._save_state()
        saved = json.loads((shadow / sid / "state.json").read_text(encoding="utf-8"))
        self.assertIn("estimator", saved)
        self.assertAlmostEqual(saved["estimator"]["tau"], engine._estimator.tau)
        self.assertEqual(saved["estimator"]["rent_done"], 4242.0)
        fresh = LiveCompactEngine(config=cfg)
        fresh.on_session_start(sid, hermes_home=str(tmp / "hh"))
        self.assertAlmostEqual(fresh._estimator.tau, engine._estimator.tau)
        self.assertEqual(fresh._estimator.rent_done, 4242.0)


if __name__ == "__main__":
    unittest.main()
