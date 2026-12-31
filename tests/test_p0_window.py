"""P0-1: output_reserve_tokens in _usable_window (usableWindow composition).

Covers: reserve=0 unchanged (default and explicit), reserve>0 reducing usable
(both threshold_tokens and threshold_percent branches), reserve>=ctx clamping
to 0, and cap interaction in both directions. L4 threshold_tokens must stay
untouched in all cases.
"""

from __future__ import annotations

import pathlib
import sys
import unittest
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from test_live_compact import _BaseTestCase  # noqa: E402
from live_compact.engine import DEFAULTS  # noqa: E402

CTX = 524_288
THRESHOLD = int(CTX * 0.8)  # 419_430


class WindowScalingOutputReserveTests(_BaseTestCase):
    """output_reserve_tokens: usable = max(0, min(ctx - reserve, threshold line, cap))."""

    def _engine(self, cfg: dict[str, Any] | None = None, *, percent_branch: bool = False):
        engine, _shadow, _sid = self.make_engine(cfg)
        engine.update_model("test-model", CTX)
        engine.threshold_percent = 0.8
        engine.threshold_tokens = 0 if percent_branch else THRESHOLD
        return engine

    def test_default_is_zero(self) -> None:
        self.assertEqual(DEFAULTS["output_reserve_tokens"], 0)

    def test_reserve_zero_unchanged(self) -> None:
        # No key at all (default) and explicit 0 both give the threshold line.
        self.assertEqual(self._engine()._usable_window(), THRESHOLD)
        self.assertEqual(self._engine({"output_reserve_tokens": 0})._usable_window(), THRESHOLD)
        # Percent branch (no fixed threshold_tokens) is likewise unchanged.
        self.assertEqual(self._engine(percent_branch=True)._usable_window(), THRESHOLD)
        self.assertEqual(
            self._engine({"output_reserve_tokens": 0}, percent_branch=True)._usable_window(),
            THRESHOLD,
        )

    def test_reserve_below_threshold_line_noop(self) -> None:
        # ctx - reserve (424_288) still above the threshold line: threshold line wins.
        e = self._engine({"output_reserve_tokens": 100_000})
        self.assertEqual(e._usable_window(), THRESHOLD)

    def test_reserve_above_threshold_line_reduces_usable(self) -> None:
        # ctx - reserve = 374_288 < threshold line 419_430 -> reserve term wins.
        e = self._engine({"output_reserve_tokens": 150_000})
        self.assertEqual(e._usable_window(), CTX - 150_000)
        self.assertLess(e._usable_window(), THRESHOLD)
        # Percent-derived threshold line behaves the same.
        e2 = self._engine({"output_reserve_tokens": 150_000}, percent_branch=True)
        self.assertEqual(e2._usable_window(), CTX - 150_000)
        # L4 threshold untouched by the reserve.
        self.assertEqual(e.threshold_tokens, THRESHOLD)

    def test_reserve_at_or_above_ctx_clamps_to_zero(self) -> None:
        for reserve in (CTX, CTX + 1, 600_000):
            e = self._engine({"output_reserve_tokens": reserve})
            self.assertEqual(e._usable_window(), 0, f"reserve={reserve}")
            self.assertEqual(e.threshold_tokens, THRESHOLD)
        # Also clamps (not negative) on the percent branch.
        e = self._engine({"output_reserve_tokens": CTX}, percent_branch=True)
        self.assertEqual(e._usable_window(), 0)

    def test_cap_smaller_than_ctx_minus_reserve_wins(self) -> None:
        # ctx - reserve = 374_288; cap 300_000 is smaller -> cap wins.
        e = self._engine({"output_reserve_tokens": 150_000, "usable_window_cap": 300_000})
        self.assertEqual(e._usable_window(), 300_000)

    def test_ctx_minus_reserve_smaller_than_cap_wins(self) -> None:
        # ctx - reserve = 324_288; cap 350_000 is larger -> reserve term wins.
        e = self._engine({"output_reserve_tokens": 200_000, "usable_window_cap": 350_000})
        self.assertEqual(e._usable_window(), CTX - 200_000)

    def test_negative_reserve_treated_as_zero(self) -> None:
        e = self._engine({"output_reserve_tokens": -10_000})
        self.assertEqual(e._usable_window(), THRESHOLD)


if __name__ == "__main__":
    unittest.main()
