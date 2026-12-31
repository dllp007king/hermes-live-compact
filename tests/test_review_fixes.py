"""Review-fix tests: flat rent=0, per-pool rent retirement on delivery.

Run: pytest tests/test_review_fixes.py -q
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

try:
    import tests.test_live_compact  # noqa: F401
except Exception:
    pass

from live_compact.engine import LiveCompactEngine, PenroEstimator, penro_decide  # noqa: E402


def _node(tokens: int, *, kind: str = "work", zone: str = "done") -> dict:
    return {"tokens": tokens, "kind": kind, "zone": zone}


def _decide(est: PenroEstimator, **kw):
    inv = {
        "done": [_node(200_000)],
        "active": [],
        "summaries": [],
        "post_done_non_work": 9400,
        "post_summary_suffix": 0,
    }
    return penro_decide(est, inv, latest=700_000, usable=838_860,
                        rates=(0.15, 0.003, 0.6), preset="latest", **kw)


class FlatRentZeroTests(unittest.TestCase):
    def test_flat_rent_zero_no_accrual(self):
        est = PenroEstimator()
        _decide(est, rent_zero=True)
        self.assertEqual(est.rent_done, 0.0)
        self.assertEqual(est.rent_active, 0.0)
        self.assertEqual(est.rent_summary, 0.0)

    def test_metered_rent_still_accrues(self):
        est = PenroEstimator()
        _decide(est)
        self.assertGreater(est.rent_done, 0.0)


class RetireDeliveredRentTests(unittest.TestCase):
    def _engine_with_rents(self):
        eng = object.__new__(LiveCompactEngine)
        eng._estimator = PenroEstimator()
        eng._estimator.rent_done = 111.0
        eng._estimator.rent_active = 222.0
        eng._estimator.rent_summary = 333.0
        eng._estimator.rent_mixed = 444.0
        return eng

    def test_done_only_clears_done(self):
        eng = self._engine_with_rents()
        eng._retire_delivered_rent({"mode": "done", "selected": [_node(1, zone="done")]})
        self.assertEqual(eng._estimator.rent_done, 0.0)
        self.assertEqual(eng._estimator.rent_active, 222.0)
        self.assertEqual(eng._estimator.rent_summary, 333.0)

    def test_active_clears_done_and_active(self):
        eng = self._engine_with_rents()
        eng._retire_delivered_rent({
            "mode": "active",
            "selected": [_node(1, zone="done"), _node(1, zone="active")],
        })
        self.assertEqual(eng._estimator.rent_done, 0.0)
        self.assertEqual(eng._estimator.rent_active, 0.0)
        self.assertEqual(eng._estimator.rent_summary, 333.0)

    def test_fold_clears_summary_buckets(self):
        eng = self._engine_with_rents()
        eng._retire_delivered_rent({
            "mode": "fold",
            "selected": [_node(1, kind="summary", zone="done")],
        })
        self.assertEqual(eng._estimator.rent_summary, 0.0)
        self.assertEqual(eng._estimator.rent_mixed, 0.0)
        self.assertEqual(eng._estimator.rent_done, 111.0)

    def test_piggyback_also_clears_summary(self):
        eng = self._engine_with_rents()
        eng._retire_delivered_rent({
            "mode": "done", "selected": [_node(1, zone="done")], "piggyback_fold": True,
        })
        self.assertEqual(eng._estimator.rent_done, 0.0)
        self.assertEqual(eng._estimator.rent_summary, 0.0)
        self.assertEqual(eng._estimator.rent_mixed, 0.0)


if __name__ == "__main__":
    unittest.main()
