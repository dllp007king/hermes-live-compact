"""Hermes Live Compact context engine (request-level projection, 4 layers).

Layers:
  L1  Lossless tool-output ingress offload -> preview card + archived raw text.
  L2  Deterministic local cut of old complete tool rounds ("Spine extract." cards).
  L3  Cache-economic stage fold invitations (<live_compact_notice> + tool fold).
  L4  Physical-window fallback delegated to Hermes' stock compressor with raw backup.

Persisted Hermes conversation history is NEVER mutated: every transformation is applied
on a per-request projected list in ``select_context`` (and non-destructively returned by
``compress`` for the host's own official-compaction path). Disk persistence always happens
BEFORE any in-memory projection replacement.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import re
import tempfile
import threading
import time
import uuid
from abc import ABC
from pathlib import Path
from typing import Any

try:
    from agent.context_engine import ContextEngine  # type: ignore
except Exception:  # pragma: no cover - offline / test fallback
    try:
        from agent.context_engine.contract import ContextEngine  # type: ignore
    except Exception:
        ContextEngine = None  # type: ignore[assignment]

if ContextEngine is None:  # pragma: no cover - offline / test fallback
    class ContextEngine(ABC):  # type: ignore[no-redef]
        """Minimal offline stand-in for Hermes' ContextEngine ABC."""

        @property
        def name(self) -> str:
            return "compressor"

        def update_from_response(self, usage: dict) -> None:
            return None

        def should_compress(self, prompt_tokens=None) -> bool:
            return False

        def compress(
            self,
            messages,
            current_tokens=None,
            focus_topic=None,
            force=False,
            memory_context="",
            **kwargs,
        ) -> list:
            return messages

        def update_model(self, *args, **kwargs) -> None:
            return None

        def on_session_start(self, *args, **kwargs) -> None:
            return None

        def on_session_reset(self) -> None:
            return None

        def bind_host(self, host) -> None:
            return None

try:
    from .archive import (
        ArchiveStore,
        paginate_text,
        parse_target_selector,
        safe_segment,
        sha256_hex,
    )
    from .cards import (
        assistant_tool_ids,
        build_ingress_preview,
        build_local_cut_card,
        estimate_list_tokens,
        estimate_message_tokens,
        estimate_tokens,
        has_valid_tool_pairing,
        is_error_like,
        message_stable_key,
        message_text,
    )
except ImportError:  # pragma: no cover - direct module import fallback
    from archive import (  # type: ignore
        ArchiveStore,
        paginate_text,
        parse_target_selector,
        safe_segment,
        sha256_hex,
    )
    from cards import (  # type: ignore
        assistant_tool_ids,
        build_ingress_preview,
        build_local_cut_card,
        estimate_list_tokens,
        estimate_message_tokens,
        estimate_tokens,
        has_valid_tool_pairing,
        is_error_like,
        message_stable_key,
        message_text,
    )

logger = logging.getLogger("hermes.context_engine.live_compact.engine")

__all__ = ["LiveCompactEngine", "DEFAULTS"]

DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "engine_mode": "cloud",
    "ingress_offload": True,
    "ingress_preview_tokens": 650,
    "ingress_large_chars": 200000,
    "ingress_min_tokens": 0,
    "read_tools": ["read", "read_file", "view", "fs_read"],
    "exclude_tools": ["live_compact_context", "edit", "write", "todo_write"],
    "rewrite_over_cache_ratio": 4.0,
    "output_over_cache_ratio": 15.0,
    "local_cut": True,
    "l2_min_tokens": 48000,
    "l2_turn_end_min_tokens": 20000,
    "l2_mid_turn_min_gain": 8000,
    "l2_cooldown_calls": 4,
    "keep_rounds": 3,
    "keep_round_tokens": 32000,
    "chunk_min": 1000,
    "chunk_max": 32000,
    "l2_cross_user": False,
    "big_gate": 0,
    "usable_window_cap": 0,  # 0=off; >0 caps usableWindow (upstream penroUsableWindow); L4 threshold stays
    "output_reserve_tokens": 0,  # 0=off; usable = min(ctx - reserve, threshold line, usable_window_cap); L4 threshold stays
    "stage_fold": True,
    "max_changes_econ": 4,
    "max_changes_urgent": 8,
    "fold_conservatism": 1.0,
    "penro_preset": "latest",  # latest | paper-v1 | experimental (Penro estimator)
    "active_work_hysteresis": 2.0,  # rent multiple required for active-work folds
    "rewrite_penalty_ratio": 0.45,
    "min_fold_saving": 12000,
    "fold_cooldown_calls": 8,
    "hard_urgent_margin_tokens": 0,
    "urgent_gap_calls": 4,
    "urgent_min_relief": 256,
    "braking_p90_mult": 2.0,
    "braking_padding_tokens": 400,
    "braking_min_tokens": 12000,
    "braking_max_tokens": 24000,
    "braking_max_fraction": 0.35,
    "l2_start_ratio": 0.30,
    "l2_start_ratio_cap": 0.55,
    "l2_start_floor": 48000,
    "fold_occupancy_floor": 16000,
    "fold_occupancy_ratio": 0.08,
    "fold_occupancy_cap": 96000,
    "fold_relief_ratio": 0.04,
    "fold_relief_cap_ratio": 0.20,
    "fold_relief_min": 12000,
    "fold_relief_max": 32000,
    "fold_self_pay_ratio": 0.10,
    "fold_min_self_pay": 4000,
    "fold_retry": True,
    "urgent_cooldown_calls": 4,
    "post_fold_gap_calls": 8,
    "fold_max_chars": 32000,
    "threshold_percent": 0.8,
    "threshold_tokens": 0,
    "context_length_default": 200000,
    "shadow_dir": "",
    "shadow_max_mb": 256,
    "restore_raw_for_official": True,
    # P1-2 rate cards (live_compact/rates.py); billing_mode: metered|local|flat|auto
    "billing_mode": "metered",
    "local_power_kw": 0.6,
    "local_kwh_price_usd": 0.085,
    "local_depreciation_usd_per_hour": 0.56,
    "local_prefill_tok_s": 2000,
    "local_decode_tok_s": 80,
    "cache_read_speed_ratio": 10.0,
    "cache_write_multiplier": 1.0,
    "price_overrides": {},
}

_MAX_CARD_IN_STATE_CHARS = 5 * 1024 * 1024
_MAX_STATE_TOOL_CARDS = 600
_LABEL_RE = re.compile(r"^g(\d+)$")


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        if value is None or isinstance(value, bool):
            return default
        return int(value)
    except Exception:
        return default


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or isinstance(value, bool):
            return default
        return float(value)
    except Exception:
        return default


def _parse_bool(value: Any, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    s = str(value or "").strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off"):
        return False
    return default


_BOOL_SETTING_KEYS = {
    "enabled",
    "ingress_offload",
    "local_cut",
    "l2_cross_user",
    "stage_fold",
    "fold_retry",
    "restore_raw_for_official",
}


def _coerce_setting_value(key: str, value: Any) -> Any:
    if key in _BOOL_SETTING_KEYS:
        return _parse_bool(value, bool(DEFAULTS.get(key, True)))
    default = DEFAULTS.get(key)
    if isinstance(default, int) and not isinstance(default, bool):
        return max(0, _safe_int(value, default))
    if isinstance(default, float):
        return _safe_float(value, default)
    return copy.deepcopy(value) if isinstance(value, (list, dict)) else value


# ---------------------------------------------------------------------------
# Penro estimator (P1-2): rate-based L3 economics, ported from upstream
# penro-estimators.js / penro-policy.js / penro-presets.js / penro-rates.js
# (DSH Live Compact 1.4.1 / Penro Loop 1.2.1). The rates module
# (live_compact/rates.py) is merged from another branch; fall back to a small
# inline catalog when it is not present so this module stands alone.
# ---------------------------------------------------------------------------
def _penro_clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


_PENRO_PRESETS = ("latest", "paper-v1", "experimental")


def _resolve_penro_preset(value: Any) -> str:
    v = str(value or "latest").strip().lower()
    if v == "vnext":
        return "latest"
    return v if v in _PENRO_PRESETS else "latest"


# Inline fallback catalog: [uncachedIn, cachedIn, output] USD/1M (upstream penro-rates.js).
_PENRO_INLINE_CATALOG: dict[str, tuple[tuple[float, float, float], int | None]] = {
    "gpt-6.3-astra": ((8, 0.4, 40), None),
    "gpt-5.4": ((2.5, 0.25, 15), 272000),
    "glm-5.3": ((1.4, 0.26, 4.4), None),
    "glm-5.3-flash": ((0.15, 0.03, 0.5), None),
    "qwen3.8-flash": ((0.15, 0.016, 0.47), None),
    "hy3": ((0.14, 0.035, 0.58), None),
    "hy4": ((0.834, 0.042, 2.501), None),
    "step-3.7-flash": ((0.2, 0.04, 1.15), None),
    "claude-opus-4-6": ((5, 0.5, 25), None),
    "claude-opus-4-7": ((5, 0.5, 25), None),
    "gpt-5.4-mini": ((0.75, 0.075, 4.5), None),
    "gpt-4.1-mini": ((0.4, 0.1, 1.6), None),
    "gpt-4o": ((2.5, 1.25, 10), None),
    "claude-sonnet-4-5": ((3, 0.3, 15), None),
    "claude-sonnet-4-6": ((3, 0.3, 15), None),
    "gemini-helium": ((1.25, 0.125, 10), None),
    "gemini-pro-orchestrator-neon": ((1.25, 0.125, 10), None),
    "gemini-4-pro": ((1.25, 0.125, 10), None),
    "gemini-4-flash": ((0.3, 0.03, 2.5), None),
    "gemini-2.5-flash-lite": ((0.1, 0.01, 0.4), None),
    "gemini-2.5-flash": ((0.3, 0.03, 2.5), None),
    "gemini-2.5-pro": ((1.25, 0.125, 10), 200000),
    "deepseek-flash": ((0.15, 0.003, 0.6), None),
    "deepseek-v4-flash": ((0.15, 0.003, 0.6), None),
    "deepseek-v4.1-flash": ((0.15, 0.003, 0.6), None),
    "deepseek-v4-pro": ((0.66, 0.022, 1.98), None),
}
_PENRO_UNLISTED_CLOUD_RATES: tuple[float, float, float] = (1, 0.05, 5)
# Local time-cost card (NEXT.md P1-2: decode 80 tok/s, prefill 2000 tok/s,
# $0.614/h incl. electricity+depreciation) -> normalized [1, 0.10, 25].
# (Upstream LOCAL_COMPUTE_RATES [10,1,25] normalizes to [1, 0.10, 2.5] -> the
# flat/coding-plan row, not the local row; do not use it here.)
_PENRO_LOCAL_COMPUTE_RATES: tuple[float, float, float] = (0.08528, 0.008528, 2.132)
_PENRO_LOCAL_PROVIDERS = {
    "ollama", "lmstudio", "lm-studio", "vllm", "llama.cpp", "llamacpp", "mlx",
    "sglang", "localai", "jan", "koboldcpp", "exo", "tabby", "strata", "local",
}
_PENRO_SNAPSHOT_SUFFIX = re.compile(
    r"-(?:20\d{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])"
    r"|20\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])"
    r"|(?:preview|exp)-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])"
    r"|(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]))$"
)


def _penro_normalize_model_id(model: Any) -> str:
    bare = str(model or "").strip().lower().split("/")[-1]
    if not bare or bare in _PENRO_INLINE_CATALOG:
        return bare
    return _PENRO_SNAPSHOT_SUFFIX.sub("", bare)


def _penro_rate_card(model: Any, *, engine_mode: str = "", provider: str = "",
                     config: dict[str, Any] | None = None) -> tuple[tuple[float, float, float], int | None, str]:
    """Return (rates USD/1M, pricingCliffTokens|None, regime) for a model.

    Uses live_compact/rates.py when available; otherwise the inline catalog.
    Regime is one of local / flat / known_cloud / unlisted_cloud.
    """
    try:
        from . import rates as _rates_mod  # type: ignore
    except Exception:
        try:
            import rates as _rates_mod  # type: ignore
        except Exception:
            _rates_mod = None
    if _rates_mod is not None:
        try:
            resolver = getattr(_rates_mod, "resolve_rate_card", None)
            cfg = config if isinstance(config, dict) else {}
            if str(engine_mode or "").lower() == "local" or str(provider or "").strip().lower() in _PENRO_LOCAL_PROVIDERS:
                if callable(resolver):
                    rates, _reg = resolver(model, "local", cfg, None)
                    return tuple(float(x) for x in rates), None, "local"  # type: ignore[arg-type]
                local = getattr(_rates_mod, "LOCAL_COMPUTE_RATES", None) or _PENRO_LOCAL_COMPUTE_RATES
                return tuple(float(x) for x in local), None, "local"  # type: ignore[arg-type]
            if callable(resolver):
                rates, regime = resolver(model, None, cfg, None)
                cliff_fn = getattr(_rates_mod, "pricing_cliff_tokens", None)
                cliff = cliff_fn(model) if callable(cliff_fn) else None
                unlisted = getattr(_rates_mod, "UNLISTED_CLOUD_RATES", None) or _PENRO_UNLISTED_CLOUD_RATES
                if regime == "metered" and list(rates) == list(unlisted):
                    regime = "unlisted_cloud"
                elif regime == "metered":
                    regime = "known_cloud"
                return tuple(float(x) for x in rates), (int(cliff) if cliff else None), regime  # type: ignore[arg-type]
        except Exception:
            pass  # fall through to the inline catalog
    if str(engine_mode or "").lower() == "local" or str(provider or "").strip().lower() in _PENRO_LOCAL_PROVIDERS:
        return _PENRO_LOCAL_COMPUTE_RATES, None, "local"
    key = _penro_normalize_model_id(model)
    if key in _PENRO_INLINE_CATALOG:
        rates, cliff = _PENRO_INLINE_CATALOG[key]
        return rates, cliff, "known_cloud"
    if key.startswith("gemini-4-"):
        rates, cliff = _PENRO_INLINE_CATALOG["gemini-4-flash" if "flash" in key else "gemini-4-pro"]
        return rates, cliff, "known_cloud"
    return _PENRO_UNLISTED_CLOUD_RATES, None, "unlisted_cloud"


def _penro_relative_rates(rates: Any) -> list[float]:
    """[1, c, o] relative to one cached token; r_cr == 0 falls back to 0.05."""
    try:
        r_in, r_c, r_out = (float(rates[0]), float(rates[1]), float(rates[2]))
    except Exception:
        r_in, r_c, r_out = 1.0, _PENRO_UNLISTED_CLOUD_RATES[1], _PENRO_UNLISTED_CLOUD_RATES[2]
    if r_in <= 0:
        r_in, r_c, r_out = 1.0, _PENRO_UNLISTED_CLOUD_RATES[1], _PENRO_UNLISTED_CLOUD_RATES[2]
    return [1.0, r_c / r_in if r_c > 0 else _PENRO_UNLISTED_CLOUD_RATES[1], r_out / r_in]


def _penro_l3_rates(rates: Any, preset: str) -> list[float]:
    """L3-clamped relative rates: c* = min(c, 0.10), o* = max(o, 50*c*) (paper-v1: no clamp)."""
    rel = _penro_relative_rates(rates)
    if _resolve_penro_preset(preset) == "paper-v1":
        return rel
    c_star = min(rel[1], 0.10)
    return [rel[0], c_star, max(rel[2], 50 * c_star)]


def compute_fixed_compaction_cost(
    rates: Any, cache_write_multiplier: float, input_after: int,
    compact_output_tokens: int, suffix_rewrite_tokens: int, preset: str = "latest",
) -> int:
    """Cache-equivalent cost of one compaction turn + suffix KV rewrite."""
    rel = _penro_l3_rates(rates, preset)
    k_out = rel[2] / rel[1]
    k_rewrite = max(0.0, (rel[0] * float(cache_write_multiplier) - rel[1]) / rel[1])
    return max(1, round(max(0, input_after) + k_out * compact_output_tokens + k_rewrite * suffix_rewrite_tokens))


def compute_rework_cost(
    rates: Any, cache_write_multiplier: float, latest_tokens: int,
    item_tokens: int = 0, preset: str = "latest",
) -> int:
    """Cache-equivalent cost of one re-read round trip (plus reloading itemTokens)."""
    rel = _penro_l3_rates(rates, preset)
    k_out = rel[2] / rel[1]
    k_in = (rel[0] * float(cache_write_multiplier)) / rel[1]
    k_rewrite = max(0.0, k_in - 1)
    return max(1, round(
        max(0, latest_tokens) + k_out * 350 + k_rewrite * 400 + k_in * max(0, item_tokens)
    ))


def economic_occupancy_floor(usable_window: int) -> int:
    return min(int(0.45 * usable_window), 96000, 16000 + int(0.08 * usable_window))


def min_economic_relief(usable_window: int) -> int:
    return min(int(0.20 * usable_window), max(12000, min(32000, int(0.04 * usable_window))))


def resolve_penro_lambda(
    model: Any, *, override: Any = None, preset: str = "latest",
    hysteresis: Any = None, regime: str = "", uncached_observed: bool = False,
) -> tuple[float, float, bool]:
    """Model-tier lambda (upstream resolveModelConservatism); returns (lambda, hysteresis, fidelityContract).

    Numeric override (existing fold_conservatism) wins; paper-v1 forces lambda=1.
    Light names (flash/lite/mini/haiku/nano/small, deepseek+flash) -> 2; unlisted_cloud -> 2 (3 if uncached observed).
    """
    hyst = _safe_float(hysteresis, 2.0) if hysteresis is not None else 2.0
    if hyst <= 0:
        hyst = 2.0
    if _resolve_penro_preset(preset) == "paper-v1":
        return 1.0, hyst, False
    if isinstance(override, (int, float)) and not isinstance(override, bool) and override > 0:
        return float(override), hyst, float(override) >= 2
    if regime == "unlisted_cloud":
        return (3.0 if uncached_observed else 2.0), hyst, True
    name = str(model or "")
    light = bool(re.search(r"\b(?:flash|lite|mini|haiku|nano|small)\b", name, re.IGNORECASE)
                 or (re.search(r"deepseek", name, re.IGNORECASE) and re.search(r"flash", name, re.IGNORECASE)))
    return (2.0 if light else 1.0), hyst, light


class PenroEstimator:
    """Bounded cold-start & online-adaptive estimators (upstream SessionEstimators)."""

    INIT_TAU = 10.0
    TAU_MIN, TAU_MAX, TAU_MAX_STEP_DELTA, TAU_ALPHA = 4.0, 40.0, 8.0, 0.25
    ARCHIVE_MISS_BOOST, ARCHIVE_FEEDBACK_DECAY = 1.35, 0.9
    INIT_DELTAS = [480, 915, 1584, 2024]
    DELTA_WINDOW_LEN = 20
    OFFLOAD_ALPHA, OFFLOAD_BETA, OFFLOAD_MAX_N, OFFLOAD_Q_MAX = 1.0, 9.0, 20, 0.85
    INIT_COMPACT_OUT, COMPACT_OUT_MIN, COMPACT_OUT_MAX = 1000.0, 300.0, 4500.0
    INIT_SUMMARY_RATIO, SUMMARY_RATIO_MIN, SUMMARY_RATIO_MAX = 0.08, 0.03, 0.35
    INIT_FOLD_RATIO, FOLD_RATIO_MIN, FOLD_RATIO_MAX = 0.4, 0.15, 0.7
    RATIO_ALPHA = 0.3
    MAX_CARRY_STEPS = 128
    DEFAULT_READ_HARD_CAP = 12000

    def __init__(self, preset: str = "latest") -> None:
        self.preset = _resolve_penro_preset(preset)
        self.paper = self.preset == "paper-v1"
        self.experimental = self.preset == "experimental"
        self.tau = self.INIT_TAU
        self.base_tau = self.INIT_TAU
        self.deltas: list[int] = list(self.INIT_DELTAS)
        self.offload_alpha = self.OFFLOAD_ALPHA
        self.offload_beta = self.OFFLOAD_BETA
        self.ewma_compact_out = self.INIT_COMPACT_OUT
        self.ewma_summary_ratio = self.INIT_SUMMARY_RATIO
        self.ewma_fold_ratio = self.INIT_FOLD_RATIO
        self.prev_latest: int | None = None
        self.stage_calls = 0
        self.done_compactions = 0
        self.archive_misses = 0.0
        self.missed_this_turn = False
        self.mixed_ratio = self.INIT_FOLD_RATIO
        self.carry_steps = 10.0
        self.interval_steps = 0
        self.offload_discounts = 0
        # Rent buckets (cache-equivalent savedTokens accrued per pool).
        self.rent_done = 0.0
        self.rent_active = 0.0
        self.rent_summary = 0.0
        self.rent_mixed = 0.0

    # -- persistence ---------------------------------------------------------
    def to_state(self) -> dict[str, Any]:
        return {
            "preset": self.preset,
            "tau": self.tau, "base_tau": self.base_tau,
            "deltas": list(self.deltas),
            "offload_alpha": self.offload_alpha, "offload_beta": self.offload_beta,
            "ewma_compact_out": self.ewma_compact_out,
            "ewma_summary_ratio": self.ewma_summary_ratio,
            "ewma_fold_ratio": self.ewma_fold_ratio,
            "prev_latest": self.prev_latest,
            "stage_calls": self.stage_calls,
            "done_compactions": self.done_compactions,
            "archive_misses": self.archive_misses,
            "missed_this_turn": self.missed_this_turn,
            "mixed_ratio": self.mixed_ratio,
            "carry_steps": self.carry_steps,
            "interval_steps": self.interval_steps,
            "offload_discounts": self.offload_discounts,
            "rent_done": self.rent_done, "rent_active": self.rent_active,
            "rent_summary": self.rent_summary, "rent_mixed": self.rent_mixed,
        }

    @classmethod
    def from_state(cls, state: Any, *, preset: str = "latest") -> "PenroEstimator":
        est = cls(preset if preset else "latest")
        if not isinstance(state, dict):
            return est
        est.tau = _penro_clamp(_safe_float(state.get("tau"), est.tau), cls.TAU_MIN, cls.TAU_MAX)
        est.base_tau = _penro_clamp(_safe_float(state.get("base_tau"), est.base_tau), cls.TAU_MIN, cls.TAU_MAX)
        if isinstance(state.get("deltas"), list):
            est.deltas = [_safe_int(d, 0) for d in state["deltas"] if _safe_int(d, 0) > 0][-cls.DELTA_WINDOW_LEN:] or list(cls.INIT_DELTAS)
        est.offload_alpha = max(0.0, _safe_float(state.get("offload_alpha"), est.offload_alpha))
        est.offload_beta = max(0.0, _safe_float(state.get("offload_beta"), est.offload_beta))
        est.ewma_compact_out = _penro_clamp(_safe_float(state.get("ewma_compact_out"), est.ewma_compact_out), cls.COMPACT_OUT_MIN, cls.COMPACT_OUT_MAX)
        est.ewma_summary_ratio = _penro_clamp(_safe_float(state.get("ewma_summary_ratio"), est.ewma_summary_ratio), cls.SUMMARY_RATIO_MIN, cls.SUMMARY_RATIO_MAX)
        est.ewma_fold_ratio = _penro_clamp(_safe_float(state.get("ewma_fold_ratio"), est.ewma_fold_ratio), cls.FOLD_RATIO_MIN, 2.0)
        prev = state.get("prev_latest")
        est.prev_latest = _safe_int(prev, 0) if prev is not None else None
        est.stage_calls = max(0, _safe_int(state.get("stage_calls"), 0))
        est.done_compactions = max(0.0, _safe_float(state.get("done_compactions"), 0.0))
        est.archive_misses = max(0.0, _safe_float(state.get("archive_misses"), 0.0))
        est.missed_this_turn = bool(state.get("missed_this_turn"))
        est.mixed_ratio = _safe_float(state.get("mixed_ratio"), est.mixed_ratio)
        est.carry_steps = max(0.0, _safe_float(state.get("carry_steps"), est.carry_steps))
        est.interval_steps = max(0, _safe_int(state.get("interval_steps"), 0))
        est.offload_discounts = max(0, _safe_int(state.get("offload_discounts"), 0))
        est.rent_done = max(0.0, _safe_float(state.get("rent_done"), 0.0))
        est.rent_active = max(0.0, _safe_float(state.get("rent_active"), 0.0))
        est.rent_summary = max(0.0, _safe_float(state.get("rent_summary"), 0.0))
        est.rent_mixed = max(0.0, _safe_float(state.get("rent_mixed"), 0.0))
        return est

    # -- getters -------------------------------------------------------------
    def get_carry_steps(self) -> int:
        return round(self.carry_steps) if self.experimental else round(self.tau)

    def get_done_miss_rate(self) -> float:
        if self.experimental:
            return min(3.0, self.archive_misses / max(1.0, self.done_compactions))
        if self.archive_misses == 0:
            return 0.0
        return min(3.0, self.archive_misses / min(4.0, max(1.0, self.done_compactions)))

    def get_offload_prior(self) -> float:
        total = self.offload_alpha + self.offload_beta
        raw = self.offload_alpha / total if total > 0 else 0.1
        floor = 1.0 / (min(self.OFFLOAD_MAX_N, total) + 2)
        return _penro_clamp(max(raw, floor), floor, self.OFFLOAD_Q_MAX)

    def get_step_stats(self) -> dict[str, float]:
        sorted_d = sorted(self.deltas) or [0]
        n = len(sorted_d)
        return {
            "gMean": sum(sorted_d) / n,
            "gP90": float(sorted_d[min(n - 1, int(0.9 * n))]),
            "gMax": float(sorted_d[-1]),
        }

    def braking_margin(self, usable_window: int, read_hard_cap: int) -> int:
        stats = self.get_step_stats()
        win_cap = max(1, round(0.35 * usable_window))
        upper = min(win_cap, 2 * read_hard_cap)
        lower = min(upper, read_hard_cap)
        raw = max(round(2 * stats["gP90"]), stats["gMax"]) + 400
        return int(_penro_clamp(raw, lower, upper))

    def expected_summary_out(self, removed_tokens: int) -> int:
        return min(self.COMPACT_OUT_MAX, round(removed_tokens * self.ewma_summary_ratio))

    def expected_fold_out(self, summary_tokens: int, mixed: bool = False) -> int:
        ratio = self.mixed_ratio if (mixed and not self.paper) else self.ewma_fold_ratio
        return min(4500, round(summary_tokens * ratio))

    # -- online updates ------------------------------------------------------
    def on_user_turn(self) -> None:
        if self.experimental:
            if not self.missed_this_turn:
                self.tau = self.base_tau + (self.tau - self.base_tau) * self.ARCHIVE_FEEDBACK_DECAY
            self.decay_feedback()
        self.stage_calls = 0
        self.missed_this_turn = False
        self.rent_active = 0.0

    def decay_feedback(self) -> None:
        self.archive_misses *= self.ARCHIVE_FEEDBACK_DECAY
        self.done_compactions *= self.ARCHIVE_FEEDBACK_DECAY

    def reset_step_baseline(self) -> None:
        self.prev_latest = None

    def observe_step(self, latest_tokens: int, read_hard_cap: int) -> None:
        self.interval_steps += 1
        self.stage_calls += 1
        if self.prev_latest is not None:
            delta = latest_tokens - self.prev_latest
            if delta > 0:
                self.deltas.append(min(read_hard_cap, delta))
                if len(self.deltas) > self.DELTA_WINDOW_LEN:
                    self.deltas.pop(0)
        self.prev_latest = latest_tokens

    def observe_reuse(self, distance_steps: int, is_archive_miss: bool = False) -> bool:
        if is_archive_miss:
            if self.experimental and self.missed_this_turn:
                return False
            self.missed_this_turn = True
            self.archive_misses += 1
        if distance_steps <= 0:
            return True
        stage_bounded = distance_steps if is_archive_miss or self.stage_calls <= 0 else min(distance_steps, self.stage_calls)
        winsorized = min(self.TAU_MAX, stage_bounded)
        mapped = winsorized / 0.6931471805599453  # ln(2)
        target = self.tau * self.ARCHIVE_MISS_BOOST if is_archive_miss else mapped
        raw_next = self.TAU_ALPHA * target + (1 - self.TAU_ALPHA) * self.tau
        damped = _penro_clamp(raw_next - self.tau, -self.TAU_MAX_STEP_DELTA, self.TAU_MAX_STEP_DELTA)
        self.tau = _penro_clamp(self.tau + damped, self.TAU_MIN, self.TAU_MAX)
        if not is_archive_miss:
            raw_base = self.TAU_ALPHA * mapped + (1 - self.TAU_ALPHA) * self.base_tau
            base_delta = _penro_clamp(raw_base - self.base_tau, -self.TAU_MAX_STEP_DELTA, self.TAU_MAX_STEP_DELTA)
            self.base_tau = _penro_clamp(self.base_tau + base_delta, self.TAU_MIN, self.TAU_MAX)
        return True

    def observe_offload(self, reread: bool) -> None:
        total = self.offload_alpha + self.offload_beta
        if total + 1 > self.OFFLOAD_MAX_N:
            scale = (self.OFFLOAD_MAX_N - 1) / total
            if self.experimental:
                self.offload_discounts += 1
            self.offload_alpha *= scale
            self.offload_beta *= scale
        if reread:
            self.offload_alpha += 1
        else:
            self.offload_beta += 1

    def register_offload(self) -> int | None:
        if not self.experimental:
            return None
        self.observe_offload(False)
        return self.offload_discounts

    def register_reread(self, registered_at: int | None = None) -> None:
        if not self.experimental:
            return
        if registered_at is None:
            registered_at = self.offload_discounts
        if not isinstance(registered_at, (int, float)) or registered_at > self.offload_discounts:
            return
        weight = min(self.offload_beta, ((self.OFFLOAD_MAX_N - 1) / self.OFFLOAD_MAX_N) ** (self.offload_discounts - registered_at))
        self.offload_beta -= weight
        self.offload_alpha += weight

    def observe_compaction(self, obs: dict[str, Any]) -> None:
        if self.experimental and self.interval_steps > 0:
            self.carry_steps = 0.7 * self.carry_steps + 0.3 * min(self.MAX_CARRY_STEPS, self.interval_steps)
            self.interval_steps = 0
        removed = _safe_int(obs.get("removedTokens"), 0)
        summary = _safe_int(obs.get("summaryTokens"), 0)
        kind = str(obs.get("kind") or "")
        pool = obs.get("pool")
        if (removed != 0 or summary != 0) and (pool == "done" or (kind == "append" and not pool)):
            if self.experimental:
                self.decay_feedback()
            self.done_compactions += 1
        out_tok = _safe_int(obs.get("compactionOutputTokens", summary), 0)
        if kind != "delete" and out_tok > 0 and not (not self.paper and kind == "fold"):
            clamped_out = _penro_clamp(out_tok, self.COMPACT_OUT_MIN, self.COMPACT_OUT_MAX)
            self.ewma_compact_out = _penro_clamp(
                self.RATIO_ALPHA * clamped_out + (1 - self.RATIO_ALPHA) * self.ewma_compact_out,
                self.COMPACT_OUT_MIN, self.COMPACT_OUT_MAX,
            )
        if kind != "delete" and removed > 0 and summary > 0:
            ratio = summary / removed
            if kind == "fold":
                mixed = pool in ("active", "done")
                summaries = _safe_float(obs.get("removedSummaryTokens"), removed / 2 if mixed else float(removed))
                if not self.paper and 0 < summaries < removed:
                    incremental = summary - self.expected_summary_out(removed - int(summaries))
                    self.mixed_ratio += self.RATIO_ALPHA * (_penro_clamp(incremental / summaries, 0, 2) - self.mixed_ratio)
                    return
                upper = 2.0 if self.experimental else self.FOLD_RATIO_MAX
                clamped = _penro_clamp(ratio, self.FOLD_RATIO_MIN, upper)
                self.ewma_fold_ratio = _penro_clamp(
                    self.RATIO_ALPHA * clamped + (1 - self.RATIO_ALPHA) * self.ewma_fold_ratio,
                    self.FOLD_RATIO_MIN, upper,
                )
            else:
                clamped = _penro_clamp(ratio, self.SUMMARY_RATIO_MIN, self.SUMMARY_RATIO_MAX)
                self.ewma_summary_ratio = _penro_clamp(
                    self.RATIO_ALPHA * clamped + (1 - self.RATIO_ALPHA) * self.ewma_summary_ratio,
                    self.SUMMARY_RATIO_MIN, self.SUMMARY_RATIO_MAX,
                )


def penro_decide(
    est: PenroEstimator, inventory: dict[str, Any], *, latest: int, usable: int,
    rates: Any, cache_write_multiplier: float = 1.0, preset: str = "latest",
    lam: float = 1.0, hysteresis: float = 2.0, cliff: int | None = None,
    cliff_mult: float = 2.0, freeze_rent: bool = False, quiet: bool = False,
    read_hard_cap: int = 12000, allow_urgent: bool = True,
    min_relief_override: int | None = None, rent_zero: bool = False,
) -> dict[str, Any]:
    """Rate-based L3 decision (upstream PolicyController.decide, inventory = group dicts).

    inventory: {"done": [nodes], "active": [nodes], "summaries": [nodes],
                "post_done_non_work": int, "post_summary_suffix": int}
    Each node is a group dict with at least "tokens". Rent accrues into est on
    every call (frozen while freeze_rent/quiet). Returns mode in
    none|done|active|fold|cliff plus selected node lists and cost diagnostics.
    """
    preset = _resolve_penro_preset(preset)
    est.observe_step(latest, read_hard_cap)
    done_nodes = list(inventory.get("done") or [])
    active_nodes = list(inventory.get("active") or [])
    summary_nodes = list(inventory.get("summaries") or [])
    completed_tokens = sum(_safe_int(n.get("tokens"), 0) for n in done_nodes)
    active_total = sum(_safe_int(n.get("tokens"), 0) for n in active_nodes)
    summary_tokens = sum(_safe_int(n.get("tokens"), 0) for n in summary_nodes)
    tau = est.tau
    stats = est.get_step_stats()
    braking = est.braking_margin(usable, read_hard_cap) if usable > 0 else 0
    rel = _penro_l3_rates(rates, preset)
    k_in_reload = (rel[0] * cache_write_multiplier) / rel[1]
    k_rewrite_rate = max(0.0, k_in_reload - 1)

    # Global prefix optimum k*: argmax_k [tau*(1-summaryRatio)*D(k) - E_rework(k)].
    best_k, best_val, expected_rework_active = 0, 0.0, 0.0
    cum_d = cum_q = cum_reload = 0.0
    n_act = len(active_nodes)
    for k in range(1, n_act):  # keep the newest active node protected
        node = active_nodes[k - 1]
        steps_ago = n_act - k
        q = 2.718281828459045 ** (-steps_ago / tau) if tau > 0 else 0.0
        cum_d += _safe_int(node.get("tokens"), 0)
        cum_q += q
        cum_reload += q * min(_safe_int(node.get("tokens"), 0), read_hard_cap)
        k_rt_base = compute_rework_cost(rates, cache_write_multiplier, max(0, latest - int(cum_d)), 0, preset)
        e_rework = min(1.0, cum_q) * k_rt_base + (k_in_reload + tau) * cum_reload
        val = tau * cum_d * (1 - est.ewma_summary_ratio) - e_rework
        if val > best_val:
            best_val, best_k, expected_rework_active = val, k, e_rework
    active_older = active_nodes[:best_k]
    protected = active_nodes[best_k:]
    active_older_tokens = sum(_safe_int(n.get("tokens"), 0) for n in active_older)
    protected_tokens = active_total - active_older_tokens

    net_done = max(0, completed_tokens - est.expected_summary_out(completed_tokens))
    net_active_only = max(0, active_older_tokens - est.expected_summary_out(active_older_tokens))
    done_and_older = completed_tokens + active_older_tokens
    net_done_and_older = max(0, done_and_older - est.expected_summary_out(done_and_older))
    fold_out = est.expected_fold_out(summary_tokens)
    net_fold = summary_tokens - fold_out
    incremental_out = est.expected_fold_out(summary_tokens, mixed=True) if preset != "paper-v1" else max(0, fold_out - round(est.ewma_compact_out))
    mixed_net = summary_tokens - incremental_out if preset != "paper-v1" else net_fold

    def _rent(saved: int) -> int:
        # rentCost = savedTokens (cache-equivalent); flat subscriptions price
        # marginal tokens at zero, so no rent accrues (upstream zeroRent).
        return 0 if rent_zero or freeze_rent or saved <= 0 else int(saved)

    done_rent, active_rent, fold_rent = _rent(net_done), _rent(net_active_only), _rent(net_fold)
    mixed_rent = fold_rent if mixed_net == net_fold else _rent(mixed_net)
    est.rent_done += done_rent
    est.rent_active += active_rent
    if len(summary_nodes) >= 2:
        est.rent_summary += fold_rent
        est.rent_mixed += mixed_rent
    else:
        est.rent_summary = 0.0
        est.rent_mixed = 0.0

    compact_out = round(est.ewma_compact_out)
    suffix_done = 600 + _safe_int(inventory.get("post_done_non_work"), 0) + active_total
    suffix_active = 600 + protected_tokens
    c_fix_done = compute_fixed_compaction_cost(rates, cache_write_multiplier, latest, compact_out, suffix_done, preset)
    c_fix_active_all = compute_fixed_compaction_cost(rates, cache_write_multiplier, latest, compact_out, suffix_active, preset)
    c_fix_fold = lam * compute_fixed_compaction_cost(
        rates, cache_write_multiplier, latest, fold_out,
        600 + _safe_int(inventory.get("post_summary_suffix"), 0), preset)
    max_payback = max(20, round(3 * tau))
    active_total_cost = lam * (c_fix_active_all + round(expected_rework_active))
    done_miss_rate = est.get_done_miss_rate()

    def _done_rework(removed: int) -> int:
        if done_miss_rate <= 0:
            return 0
        return round(done_miss_rate * compute_rework_cost(
            rates, cache_write_multiplier, max(0, latest - removed), 1000, preset))

    done_total_cost = lam * (c_fix_done + _done_rework(completed_tokens))
    done_payback = max(20, round(3 * est.base_tau))
    combined_rent = active_rent + done_rent  # rentCost identity: pooled per-step rent
    paper = preset == "paper-v1"
    cooldown = freeze_rent or quiet
    economic_ready = (not cooldown) and (paper or (usable > 0 and latest >= economic_occupancy_floor(usable)))
    min_relief = 0 if paper else (min_relief_override if min_relief_override is not None
                                   else (min_economic_relief(usable) if usable > 0 else 0))
    active_ready = economic_ready and active_older_tokens > 0 and net_done_and_older > 0 and net_done_and_older >= min_relief
    done_due = (economic_ready and net_done > 0 and net_done >= min_relief
                and est.rent_done >= done_total_cost and done_rent * done_payback >= done_total_cost)
    active_due = (active_ready and est.rent_active >= hysteresis * active_total_cost
                  and combined_rent * max_payback >= active_total_cost)
    fold_due = (economic_ready and len(summary_nodes) >= 2 and net_fold > 0
                and (net_fold >= min_relief or (len(summary_nodes) >= 4 and net_fold >= 4000))
                and est.rent_summary >= c_fix_fold and fold_rent * max_payback >= c_fix_fold)

    def _can_piggyback(deleted_work_tokens: int, work_suffix_with_text: int) -> bool:
        if len(summary_nodes) < 2 or mixed_net <= 0:
            return False
        work_node_suffix = max(0, work_suffix_with_text - 600)
        extra_rewrite = max(0, _safe_int(inventory.get("post_summary_suffix"), 0) - deleted_work_tokens - work_node_suffix)
        delta_cost = round((rel[2] / rel[1]) * incremental_out + k_rewrite_rate * extra_rewrite)
        return est.rent_mixed >= lam * max(1, delta_cost)

    cliff_headroom = (cliff - latest) if cliff is not None else None
    cliff_eligible = (not quiet and cliff is not None and usable > 0 and cliff < usable
                      and cliff_mult > 1 and cliff_headroom is not None and cliff_headroom <= braking)

    def _try_cliff(net: int, cost: float) -> bool:
        if net <= 0 or cliff is None or cliff_headroom is None:
            return False
        sub_cliff_saved = max(0, min(net, cliff - (latest - net)))
        return sub_cliff_saved > 0 and (sub_cliff_saved / max(1.0, stats["gMean"])) * latest * (cliff_mult - 1) >= cost

    mode, selected, piggyback = "none", [], False
    if cliff_eligible and cliff is not None:
        if _try_cliff(net_done, lam * c_fix_done):
            mode, selected = "cliff", done_nodes
        elif _try_cliff(net_done_and_older, active_total_cost):
            mode, selected = "cliff", done_nodes + active_older
        elif len(summary_nodes) >= 2 and _try_cliff(net_fold, c_fix_fold):
            mode, selected = "fold", summary_nodes
    if mode == "none":
        if done_due:
            mode, selected = "done", done_nodes
            piggyback = _can_piggyback(completed_tokens, suffix_done)
        elif active_due:
            mode, selected = "active", done_nodes + active_older
            piggyback = _can_piggyback(done_and_older, suffix_active)
        elif fold_due:
            mode, selected = "fold", summary_nodes

    return {
        "mode": mode,
        "selected": selected,
        "piggyback_fold": bool(piggyback),
        "done_due": done_due, "active_due": active_due, "fold_due": fold_due,
        "cliff_eligible": cliff_eligible,
        "best_k": best_k, "expected_rework_active": expected_rework_active,
        "tau": tau, "base_tau": est.base_tau,
        "braking_margin": braking, "step_stats": stats,
        "net_done": net_done, "net_active_only": net_active_only,
        "net_done_and_older": net_done_and_older, "net_fold": net_fold,
        "c_fix_done": c_fix_done, "c_fix_active_all": c_fix_active_all, "c_fix_fold": c_fix_fold,
        "done_total_cost": done_total_cost, "active_total_cost": active_total_cost,
        "done_payback_calls": done_payback, "max_payback_calls": max_payback,
        "done_rent": done_rent, "active_rent": active_rent, "fold_rent": fold_rent,
        "rent_done": est.rent_done, "rent_active": est.rent_active,
        "rent_summary": est.rent_summary, "rent_mixed": est.rent_mixed,
        "done_miss_rate": done_miss_rate, "min_relief": min_relief,
        "economic_ready": economic_ready, "active_older_tokens": active_older_tokens,
        "protected_tokens": protected_tokens,
    }


class LiveCompactEngine(ContextEngine):
    """Four-layer request-projection context engine implementing Hermes ContextEngine."""

    # Host read/write attributes (Hermes run_agent reads these directly).
    last_prompt_tokens = 0
    last_completion_tokens = 0
    last_total_tokens = 0
    threshold_tokens = 0
    context_length = 0
    compression_count = 0
    threshold_percent = 0.8
    protect_first_n = 3
    protect_last_n = 6
    emit_automatic_compaction_status = False
    awaiting_real_usage_after_compression = False

    def __init__(self, config: dict | None = None, **kwargs) -> None:
        super_init = getattr(super(), "__init__", None)
        if callable(super_init):
            try:
                super_init()
            except Exception:
                pass

        self._explicit_config: dict[str, Any] = dict(config or {}) if isinstance(config, dict) else {}
        self._env_overrides: set[str] = set()
        self.config: dict[str, Any] = self._build_initial_config(self._explicit_config)

        # Required instance-level defaults mirroring class attributes.
        self.last_prompt_tokens = 0
        self.last_completion_tokens = 0
        self.last_total_tokens = 0
        self.threshold_percent = _safe_float(self.config.get("threshold_percent"), 0.8)
        self.threshold_tokens = _safe_int(self.config.get("threshold_tokens"), 0)
        self.context_length = 0
        self.compression_count = 0
        self.protect_first_n = 3
        self.protect_last_n = 6
        self.emit_automatic_compaction_status = False
        self.awaiting_real_usage_after_compression = False

        # Engine-private runtime state.
        self._lock = threading.RLock()
        self._host: Any = None
        self._model: str = str(kwargs.get("model") or "")
        self._base_url: str = str(kwargs.get("base_url") or "")
        self._api_key: str = str(kwargs.get("api_key") or "")
        self._provider: str = str(kwargs.get("provider") or "")
        self._api_mode: str = str(kwargs.get("api_mode") or "")
        self._hermes_home: str = str(
            kwargs.get("hermes_home") or os.environ.get("HERMES_HOME") or (Path.home() / ".hermes")
        )
        self._session_id: str = str(kwargs.get("session_id") or "default")
        self._store: ArchiveStore | None = None
        self._store_failed = False
        self._frozen: bool = False
        self._panel_overrides_mtime: float = -1.0
        self._panel_last_force_fold_at: float = 0.0
        self._panel_status_last_write: float = 0.0
        self._base_session_config: dict[str, Any] = {}

        self._tool_cards: dict[str, str] = {}
        self._spans: list[dict[str, Any]] = []
        self._last_l1_msgs: list[dict[str, Any]] = []
        self._last_proj: list[dict[str, Any]] = []
        self._l1_dirty: bool = False
        self._pending_offload_ids: set[str] = set()
        self._q: float = 0.1

        self._call_idx = 0
        self._turn_end_pending = False
        self._last_l2_cut_call = -10**9
        self._growth_samples: list[int] = []
        self._last_measured_tokens: int = 0
        self._last_urgent_call: int = -10**9
        self._last_urgent_headroom: int | None = None
        self._retry_grant: dict[str, Any] | None = None
        self._post_fold_until = 0
        self._suspect_l3_call = -10**9

        self._grant: dict[str, Any] | None = None
        self._estimator = PenroEstimator(_resolve_penro_preset(self.config.get("penro_preset")))
        self._just_compacted = False
        self._last_user_sig_for_est: str | None = None
        self._offload_registered_at: dict[str, int] = {}
        self._find_labels: dict[str, dict[str, Any]] = {}
        self._ignore_streak = 0
        self._next_invite_call = 0
        self._official_backoff_until = 0.0

        self.offload_count = 0
        self.offload_saved_tokens = 0
        self.l2_cut_count = 0
        self.l2_saved_tokens = 0
        self.l3_fold_count = 0
        self.fold_call_count = 0
        self.l3_saved_tokens = 0
        self.notice_count = 0

        # If an explicit shadow_dir (or alias shadow_root) is configured we can initialize ArchiveStore eagerly.
        if str(self.config.get("shadow_dir") or self.config.get("shadow_root") or "").strip():
            self._ensure_store()

    # ------------------------------------------------------------------
    # Config & persistence helpers
    # ------------------------------------------------------------------
    def _build_initial_config(self, explicit: dict[str, Any]) -> dict[str, Any]:
        cfg = copy.deepcopy(DEFAULTS)
        self._env_overrides = set()
        # Environment overrides (LC_*).
        env = os.environ
        if "LC_ENABLED" in env:
            cfg["enabled"] = _parse_bool(env.get("LC_ENABLED"), True)
            self._env_overrides.add("enabled")
        if env.get("LC_SHADOW_DIR"):
            cfg["shadow_dir"] = env["LC_SHADOW_DIR"]
            self._env_overrides.add("shadow_dir")
        elif env.get("LC_SHADOW_ROOT"):
            cfg["shadow_dir"] = env["LC_SHADOW_ROOT"]
            self._env_overrides.add("shadow_dir")
        if "LC_KEEP_ROUNDS" in env:
            cfg["keep_rounds"] = max(0, _safe_int(env.get("LC_KEEP_ROUNDS"), cfg["keep_rounds"]))
            self._env_overrides.add("keep_rounds")
        if "LC_L2_MIN_TOKENS" in env:
            cfg["l2_min_tokens"] = max(0, _safe_int(env.get("LC_L2_MIN_TOKENS"), cfg["l2_min_tokens"]))
            self._env_overrides.add("l2_min_tokens")
        if "LC_MIN_TOKENS" in env:
            v = max(0, _safe_int(env.get("LC_MIN_TOKENS"), cfg["l2_min_tokens"]))
            cfg["l2_min_tokens"] = v
            cfg["l2_turn_end_min_tokens"] = v
            self._env_overrides.update(("l2_min_tokens", "l2_turn_end_min_tokens"))
        if "LC_KEEP_ROUND_TOKENS" in env:
            cfg["keep_round_tokens"] = max(0, _safe_int(env.get("LC_KEEP_ROUND_TOKENS"), cfg["keep_round_tokens"]))
            self._env_overrides.add("keep_round_tokens")
        if env.get("LC_ENGINE_MODE"):
            cfg["engine_mode"] = str(env["LC_ENGINE_MODE"])
            self._env_overrides.add("engine_mode")

        for k, v in explicit.items():
            if v is not None or k in DEFAULTS:
                cfg[k] = copy.deepcopy(v) if isinstance(v, (list, dict)) else v
        return cfg

    def _load_hermes_file_config(self) -> None:
        """Best-effort overlay from Hermes config (never overrides explicit config)."""
        try:
            from hermes_cli.config import load_config  # type: ignore
            hcfg = load_config()
            if not isinstance(hcfg, dict):
                return
            section = None
            ctx_sec = hcfg.get("context")
            if isinstance(ctx_sec, dict) and isinstance(ctx_sec.get("live_compact"), dict):
                section = ctx_sec.get("live_compact")
            elif isinstance(hcfg.get("live_compact"), dict):
                section = hcfg.get("live_compact")
            if isinstance(section, dict):
                for k, v in section.items():
                    # Priority: explicit constructor config > LC_* env vars > config.yaml > defaults.
                    if (k in DEFAULTS or k == "shadow_root") and k not in self._explicit_config and k not in self._env_overrides:
                        self.config[k] = _coerce_setting_value(k, v)
                if "threshold_percent" in section and "threshold_percent" not in self._explicit_config:
                    self.threshold_percent = _safe_float(section.get("threshold_percent"), self.threshold_percent)
                    self.config["threshold_percent"] = self.threshold_percent
                if "threshold_tokens" in section and "threshold_tokens" not in self._explicit_config:
                    self.threshold_tokens = _safe_int(section.get("threshold_tokens"), self.threshold_tokens)
                    self.config["threshold_tokens"] = self.threshold_tokens
        except Exception:
            logger.debug("live-compact: hermes config overlay skipped", exc_info=True)

    def _archive_root(self) -> str:
        shadow = str(self.config.get("shadow_dir") or self.config.get("shadow_root") or "").strip()
        if shadow:
            return shadow
        home = self._hermes_home or os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes")
        return str(Path(home) / "compaction-spine" / "shadow")

    def _ensure_store(self) -> ArchiveStore | None:
        if self._store is not None:
            return self._store
        root = self._archive_root()
        max_mb = max(8, _safe_int(self.config.get("shadow_max_mb"), 256))
        try:
            self._store = ArchiveStore(root, self._session_id or "default", max_mb=max_mb)
            self._store_failed = False
            return self._store
        except Exception as exc:
            logger.warning("live-compact: ArchiveStore init failed at %s: %s", root, exc)
            if not self._store_failed:
                # Last-resort fallback to temp dir so we still never serve unarchived previews.
                try:
                    fallback = Path(tempfile.gettempdir()) / "hermes-live-compact-shadow"
                    self._store = ArchiveStore(str(fallback), self._session_id or "default", max_mb=max_mb)
                    self._store_failed = True
                    return self._store
                except Exception:
                    logger.warning("live-compact: fallback ArchiveStore init failed", exc_info=True)
                    self._store_failed = True
            return None

    def _save_state(self) -> None:
        try:
            store = self._ensure_store()
            if store is None:
                return
            cards = {
                k: v
                for k, v in self._tool_cards.items()
                if isinstance(v, str) and len(v) < _MAX_CARD_IN_STATE_CHARS
            }
            if len(cards) > _MAX_STATE_TOOL_CARDS:
                keys = list(cards.keys())[-_MAX_STATE_TOOL_CARDS:]
                cards = {k: cards[k] for k in keys}
            spans_payload = []
            for sp in self._spans:
                if not isinstance(sp, dict):
                    continue
                txt = sp.get("text")
                if not isinstance(txt, str) or len(txt) > _MAX_CARD_IN_STATE_CHARS:
                    continue
                spans_payload.append({
                    "id": str(sp.get("id") or ""),
                    "kind": str(sp.get("kind") or "cut"),
                    "start_key": str(sp.get("start_key") or ""),
                    "end_key": str(sp.get("end_key") or ""),
                    "text": txt,
                    "raw_ref": str(sp.get("raw_ref") or sp.get("id") or ""),
                    "saved": _safe_int(sp.get("saved"), 0),
                })
            counters = {
                "offload_count": self.offload_count,
                "offload_saved_tokens": self.offload_saved_tokens,
                "l2_cut_count": self.l2_cut_count,
                "l2_saved_tokens": self.l2_saved_tokens,
                "l3_fold_count": self.l3_fold_count,
                "fold_call_count": self.fold_call_count,
                "l3_saved_tokens": self.l3_saved_tokens,
                "compression_count": self.compression_count,
                "notice_count": self.notice_count,
                "q": self._q,
            }
            store.save_state({
                "version": 1,
                "spans": spans_payload,
                "tool_cards": cards,
                "counters": counters,
                "estimator": self._estimator.to_state(),
            })
        except Exception:
            logger.debug("live-compact: _save_state skipped", exc_info=True)

    def _increment_persisted_compression_count(self) -> int:
        """Increment the L4 ``compression_count`` from the on-disk latest value.

        Read-modify-write against the session directory instead of trusting
        ``self.compression_count``: a one-shot ``/compress`` runs on a fresh
        engine instance whose in-memory counter is stale (usually 0), and
        ``memory + 1`` would clobber the real count already persisted in
        ``state.json`` / ``panel-status.json``. Prefer ``state.json``'s
        ``counters.compression_count`` (falling back to the top-level
        ``compression_count`` in ``panel-status.json``, which the dashboard
        reads first), and only fall back to the in-memory value when no
        on-disk counter exists yet. The caller persists the result via
        ``_save_state()`` followed by a forced ``_write_panel_status()``.
        """
        disk_count: int | None = None
        try:
            store = self._ensure_store()
        except Exception:
            store = None
        if store is not None:
            try:
                loaded = store.load_state()
                if isinstance(loaded, dict):
                    counters = loaded.get("counters")
                    if isinstance(counters, dict) and "compression_count" in counters:
                        candidate = _safe_int(counters.get("compression_count"), -1)
                        if candidate >= 0:
                            disk_count = candidate
            except Exception:
                pass
            if disk_count is None:
                try:
                    panel = json.loads(
                        (Path(store.session_dir) / "panel-status.json").read_text(encoding="utf-8")
                    )
                    if isinstance(panel, dict) and "compression_count" in panel:
                        candidate = _safe_int(panel.get("compression_count"), -1)
                        if candidate >= 0:
                            disk_count = candidate
                except Exception:
                    pass
        base = disk_count if disk_count is not None else max(0, _safe_int(self.compression_count, 0))
        self.compression_count = base + 1
        return self.compression_count

    # ------------------------------------------------------------------
    # ContextEngine ABC contract
    # ------------------------------------------------------------------
    @property
    def name(self) -> str:
        return "live-compact"

    def update_from_response(self, usage: dict) -> None:
        if not isinstance(usage, dict) or not usage:
            return
        with self._lock:
            self.last_prompt_tokens = _safe_int(usage.get("prompt_tokens") or usage.get("input_tokens"), 0)
            self.last_completion_tokens = _safe_int(usage.get("completion_tokens") or usage.get("output_tokens"), 0)
            self.last_total_tokens = _safe_int(
                usage.get("total_tokens"), self.last_prompt_tokens + self.last_completion_tokens
            )
            self.awaiting_real_usage_after_compression = False
            self._write_panel_status(force=True)

    def should_compress(self, prompt_tokens=None) -> bool:
        with self._lock:
            if time.time() < self._official_backoff_until:
                return False
            tok = prompt_tokens if prompt_tokens is not None else self.last_prompt_tokens
            try:
                tok_v = float(tok)
            except Exception:
                return False
            if tok_v <= 0:
                return False
            thr = self.threshold_tokens or int(
                (self.context_length or _safe_int(self.config.get("context_length_default"), 200000))
                * float(self.threshold_percent)
            )
            return tok_v >= thr

    def compress(
        self,
        messages,
        current_tokens=None,
        focus_topic=None,
        force=False,
        memory_context="",
        **kwargs,
    ) -> list:
        """L4 physical-window fallback: delegate to stock compressor with raw backup."""
        try:
            return self._compress_inner(
                messages,
                current_tokens=current_tokens,
                focus_topic=focus_topic,
                force=force,
                memory_context=memory_context,
            )
        except Exception:
            logger.warning("live-compact: compress failed, returning original messages", exc_info=True)
            self._official_backoff_until = time.time() + 30
            return messages

    def _compress_inner(
        self,
        messages,
        *,
        current_tokens=None,
        focus_topic=None,
        force=False,
        memory_context="",
    ) -> list:
        if not isinstance(messages, list):
            return messages
        store = self._ensure_store()
        off_id: str | None = None
        if store is not None and messages:
            try:
                backup_parts = []
                for m in messages:
                    if not isinstance(m, dict):
                        continue
                    content = message_text(m.get("content"))
                    if m.get("role") == "tool" and m.get("tool_call_id") is not None:
                        raw = store.read_tool_raw(str(m.get("tool_call_id")))
                        if raw is not None:
                            content = raw
                    backup_parts.append(f"[{m.get('role')}] {content}")
                off_id = store.save_text_archive(
                    "official",
                    "\n\n".join(backup_parts),
                    extra={"source": "l4_official", "message_count": len(messages)},
                )
            except Exception:
                logger.warning("live-compact: official backup failed (continuing)", exc_info=True)
                off_id = None

        # Build send list without mutating input dicts; restore raw tool outputs for summary model.
        restore_raw = _parse_bool(self.config.get("restore_raw_for_official", True), True)
        send_msgs: list[dict[str, Any]] = []
        for m in messages:
            if not isinstance(m, dict):
                continue
            m_copy = dict(m)
            if restore_raw and store is not None and m.get("role") == "tool" and m.get("tool_call_id") is not None:
                try:
                    raw = store.read_tool_raw(str(m.get("tool_call_id")))
                    if raw is not None:
                        m_copy["content"] = raw
                except Exception:
                    pass
            send_msgs.append(m_copy)

        stock = None
        if self._host is not None:
            try:
                stock = self._host.stock_compressor()
            except Exception:
                logger.debug("live-compact: host.stock_compressor() unavailable", exc_info=True)
                stock = None
        if stock is None:
            try:
                from agent.context_compressor import ContextCompressor  # type: ignore
                stock = ContextCompressor(
                    model=self._model or "default",
                    threshold_percent=self.threshold_percent,
                    config_context_length=self.context_length or None,
                    base_url=self._base_url or "",
                    provider=self._provider or "",
                    api_mode=self._api_mode or "",
                    quiet_mode=True,
                )
            except Exception:
                logger.debug("live-compact: ContextCompressor construction failed", exc_info=True)
                stock = None

        if stock is None:
            self._official_backoff_until = time.time() + 30
            return messages

        result = None
        try:
            result = stock.compress(
                send_msgs,
                current_tokens=current_tokens,
                focus_topic=focus_topic,
                force=force,
                memory_context=memory_context,
            )
        except TypeError:
            try:
                result = stock.compress(send_msgs)
            except Exception:
                logger.warning("live-compact: stock.compress failed", exc_info=True)
                result = None
        except Exception:
            logger.warning("live-compact: stock.compress raised", exc_info=True)
            result = None

        if not isinstance(result, list) or not result or not all(isinstance(x, dict) for x in result):
            self._official_backoff_until = time.time() + 30
            return messages

        # Strict L4 success gate: only commit/count a real LLM-summary compaction.
        # `stock.compress()` returns fallback/static summaries or aborted lists as plain lists;
        # treating those as success increments L4 count on disk even when the outer host
        # rejects them ("summary would grow") or leaves messages unchanged.
        aborted = bool(getattr(stock, "_last_compress_aborted", False))
        fallback_used = bool(getattr(stock, "_last_summary_fallback_used", False))
        refused_grow = bool(getattr(stock, "_last_compress_refused_would_grow", False))
        unchanged_rows = len(result) == len(messages) and all(a == b for a, b in zip(result, messages))
        if aborted or fallback_used or refused_grow or unchanged_rows:
            logger.info(
                "live-compact: L4 compress not committed as real compaction "
                "(aborted=%s fallback=%s refused_grow=%s unchanged_rows=%s); returning original messages unchanged",
                aborted, fallback_used, refused_grow, unchanged_rows,
            )
            self._official_backoff_until = time.time() + 30
            return messages

        out = [dict(m) for m in result]
        if off_id:
            pointer = (
                f"\n\n[shadow:official:{off_id}]\n"
                f"[Live Compact official backup: verbatim pre-compaction context archived as official:{off_id}. "
                f'Call live_compact_context {{"action":"read","target":"official:{off_id}","query":"..."}} '
                "to recover exact original details.]"
            )
            for idx, m in enumerate(out):
                if m.get("role") in ("user", "system") and isinstance(m.get("content"), str):
                    out[idx] = dict(m, content=m["content"] + pointer)
                    break

        # Clean anchors no longer present in compressed history.
        present_keys = {message_stable_key(m) for m in out}
        present_tc_ids = {
            str(m.get("tool_call_id")) for m in out if m.get("tool_call_id") is not None
        }
        self._tool_cards = {k: v for k, v in self._tool_cards.items() if k in present_tc_ids}
        self._spans = [
            sp for sp in self._spans
            if sp.get("start_key") in present_keys and sp.get("end_key") in present_keys
        ]
        self._grant = None
        self._find_labels = {}
        # Strict L4 success only (gate above): count from the on-disk latest
        # value, not stale in-memory state, then persist state.json and
        # immediately refresh panel-status.json (dashboard reads it first).
        self._increment_persisted_compression_count()
        self.last_prompt_tokens = 0
        self.awaiting_real_usage_after_compression = True
        self._official_backoff_until = 0.0
        self._save_state()
        self._write_panel_status(force=True)
        return out

    # ------------------------------------------------------------------
    # Host lifecycle hooks
    # ------------------------------------------------------------------
    def update_model(
        self,
        model,
        context_length,
        base_url="",
        api_key="",
        provider="",
        api_mode="",
    ) -> None:
        with self._lock:
            try:
                super().update_model(model, context_length, base_url=base_url, api_key=api_key, provider=provider, api_mode=api_mode)  # type: ignore[attr-defined]
            except Exception:
                pass
            self._model = str(model or self._model or "")
            self._base_url = str(base_url or "")
            self._api_key = str(api_key or "")
            self._provider = str(provider or "")
            self._api_mode = str(api_mode or "")
            cl = max(0, _safe_int(context_length, 0))
            self.context_length = cl
            fixed = _safe_int(self.config.get("threshold_tokens"), 0)
            if fixed > 0:
                self.threshold_tokens = fixed
            else:
                effective_cl = cl or _safe_int(self.config.get("context_length_default"), 200000)
                self.threshold_tokens = int(effective_cl * float(self.threshold_percent))

    def bind_host(self, *args, **kwargs) -> None:
        host = kwargs.get("host")
        candidates = [a for a in args if a is not self]
        if host is None and candidates:
            host = candidates[-1]
            for c in candidates:
                if hasattr(c, "stock_compressor"):
                    host = c
                    break
        self._host = host

    def _unbind_host_compat(self) -> None:
        return None

    def on_session_start(self, session_id=None, *args, **kwargs) -> None:
        if session_id is self:
            session_id = args[0] if args else kwargs.get("session_id")
        elif session_id is None and args:
            session_id = args[0]
        with self._lock:
            if session_id is not None and str(session_id):
                self._session_id = str(session_id)
            elif kwargs.get("session_key") and self._session_id == "default":
                self._session_id = str(kwargs["session_key"])

            hermes_home = kwargs.get("hermes_home") or os.environ.get("HERMES_HOME")
            if hermes_home:
                self._hermes_home = str(hermes_home)
            if kwargs.get("model"):
                self._model = str(kwargs["model"])
            cl = _safe_int(kwargs.get("context_length"), 0)
            if cl > 0:
                self.context_length = cl
                fixed = _safe_int(self.config.get("threshold_tokens"), 0)
                if fixed <= 0:
                    self.threshold_tokens = int(cl * float(self.threshold_percent))

            self._load_hermes_file_config()
            self._base_session_config = copy.deepcopy(self.config)
            self._panel_overrides_mtime = -1.0
            self._store = None  # rebind for this session_key / root
            store = self._ensure_store()
            if store is not None:
                st = store.load_state()
                saved_spans = st.get("spans")
                if isinstance(saved_spans, list) and saved_spans:
                    valid_spans = []
                    for sp in saved_spans:
                        if (
                            isinstance(sp, dict)
                            and sp.get("start_key")
                            and sp.get("end_key")
                            and isinstance(sp.get("text"), str)
                            and len(sp["text"]) < _MAX_CARD_IN_STATE_CHARS
                        ):
                            valid_spans.append(dict(sp))
                    if valid_spans:
                        self._spans = valid_spans
                saved_cards = st.get("tool_cards")
                if isinstance(saved_cards, dict) and saved_cards:
                    self._tool_cards = {
                        str(k): v
                        for k, v in saved_cards.items()
                        if isinstance(v, str) and len(v) < _MAX_CARD_IN_STATE_CHARS
                    }
                counters = st.get("counters")
                if isinstance(counters, dict) and counters:
                    self.offload_count = _safe_int(counters.get("offload_count"), self.offload_count)
                    self.offload_saved_tokens = _safe_int(counters.get("offload_saved_tokens"), self.offload_saved_tokens)
                    self.l2_cut_count = _safe_int(counters.get("l2_cut_count"), self.l2_cut_count)
                    self.l2_saved_tokens = _safe_int(counters.get("l2_saved_tokens"), self.l2_saved_tokens)
                    self.l3_fold_count = _safe_int(counters.get("l3_fold_count"), self.l3_fold_count)
                    self.fold_call_count = _safe_int(counters.get("fold_call_count"), 0)
                    self.l3_saved_tokens = _safe_int(counters.get("l3_saved_tokens"), self.l3_saved_tokens)
                    self.compression_count = _safe_int(counters.get("compression_count"), self.compression_count)
                    self.notice_count = _safe_int(counters.get("notice_count"), self.notice_count)
                    self._q = min(0.6, max(0.03, _safe_float(counters.get("q"), self._q)))
                if isinstance(st.get("estimator"), dict):
                    self._estimator = PenroEstimator.from_state(
                        st["estimator"], preset=_resolve_penro_preset(self.config.get("penro_preset")))
            self._sync_panel_overrides(force=True)
            self._write_panel_status(force=True)

    def on_turn_complete(self, messages=None, usage=None, **kwargs) -> None:
        if usage:
            self.update_from_response(usage)
        with self._lock:
            self._turn_end_pending = True
            self._save_state()
            self._write_panel_status(force=True)

    def on_session_reset(self) -> None:
        try:
            super().on_session_reset()  # type: ignore[attr-defined]
        except Exception:
            pass
        with self._lock:
            self.last_prompt_tokens = 0
            self.last_completion_tokens = 0
            self.last_total_tokens = 0
            self.compression_count = 0
            self.awaiting_real_usage_after_compression = False
            self._tool_cards = {}
            self._spans = []
            self._last_l1_msgs = []
            self._last_proj = []
            self._pending_offload_ids = set()
            self._grant = None
            self._find_labels = {}
            self._turn_end_pending = False
            self._last_l2_cut_call = -10**9
            self._ignore_streak = 0
            self._next_invite_call = 0
            self._q = 0.1
            self._estimator = PenroEstimator(_resolve_penro_preset(self.config.get("penro_preset")))
            self._just_compacted = False
            self._last_user_sig_for_est = None
            self._offload_registered_at = {}
            self._official_backoff_until = 0.0
            self.offload_count = 0
            self.offload_saved_tokens = 0
            self.l2_cut_count = 0
            self.l2_saved_tokens = 0
            self.l3_fold_count = 0
            self.fold_call_count = 0
            self.l3_saved_tokens = 0
            self.notice_count = 0

    def should_compress_preflight(self, messages) -> bool:
        return False

    def has_content_to_compress(self, messages) -> bool:
        try:
            return len(messages) > 4
        except Exception:
            return False

    def prune_tool_results_only(self, messages, *args, **kwargs):
        # Never mutate persisted history behind the host's back; L2 runs in select_context.
        return messages, 0

    def clone_for_agent(self):
        """Manual clone avoiding deepcopy(threading.RLock)."""
        new = self.__class__(config=copy.deepcopy(self._explicit_config))
        with self._lock:
            new.config = copy.deepcopy(self.config)
            new.last_prompt_tokens = self.last_prompt_tokens
            new.last_completion_tokens = self.last_completion_tokens
            new.last_total_tokens = self.last_total_tokens
            new.threshold_tokens = self.threshold_tokens
            new.context_length = self.context_length
            new.compression_count = self.compression_count
            new.threshold_percent = self.threshold_percent
            new.protect_first_n = self.protect_first_n
            new.protect_last_n = self.protect_last_n
            new.emit_automatic_compaction_status = self.emit_automatic_compaction_status
            new.awaiting_real_usage_after_compression = self.awaiting_real_usage_after_compression

            new.offload_count = self.offload_count
            new.offload_saved_tokens = self.offload_saved_tokens
            new.l2_cut_count = self.l2_cut_count
            new.l2_saved_tokens = self.l2_saved_tokens
            new.l3_fold_count = self.l3_fold_count
            new.fold_call_count = self.fold_call_count
            new.l3_saved_tokens = self.l3_saved_tokens
            new.notice_count = self.notice_count

            new._host = self._host
            new._model = self._model
            new._base_url = self._base_url
            new._api_key = self._api_key
            new._provider = self._provider
            new._api_mode = self._api_mode
            new._hermes_home = self._hermes_home
            new._session_id = self._session_id
            new._store = self._ensure_store()
            new._q = self._q
            new._call_idx = self._call_idx
        return new

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            self._sync_panel_overrides()
            usage_pct = (
                min(100.0, max(0.0, self.last_prompt_tokens) / self.context_length * 100.0)
                if self.context_length > 0
                else 0.0
            )
            return {
                "engine": "live-compact",
                "name": self.name,
                "enabled": _parse_bool(self.config.get("enabled", True), True),
                "frozen": bool(self._frozen),
                "engine_mode": self.config.get("engine_mode", "cloud"),
                "model": self._model,
                "context_length": self.context_length,
                "threshold_tokens": self.threshold_tokens,
                "threshold_percent": self.threshold_percent,
                "last_prompt_tokens": self.last_prompt_tokens,
                "last_completion_tokens": self.last_completion_tokens,
                "last_total_tokens": self.last_total_tokens,
                "usage_percent": round(usage_pct, 2),
                "compression_count": self.compression_count,
                "l1_offloads": self.offload_count,
                "l1_saved_tokens": self.offload_saved_tokens,
                "l2_cuts": self.l2_cut_count,
                "l2_saved_tokens": self.l2_saved_tokens,
                "l3_folds": self.l3_fold_count,
                "l3_fold_calls": self.fold_call_count,
                "l3_saved_tokens": self.l3_saved_tokens,
                "notices_sent": self.notice_count,
                "active_spans": len(self._spans),
                "effective_config": {
                    k: self.config.get(k) for k in (
                        "enabled", "ingress_offload", "local_cut", "stage_fold", "engine_mode",
                        "l2_min_tokens", "keep_rounds", "keep_round_tokens", "min_fold_saving",
                        "fold_conservatism", "threshold_percent", "threshold_tokens",
                    )
                },
            }

    # ------------------------------------------------------------------
    # Panel integration (cross-process overrides & status snapshot)
    # ------------------------------------------------------------------
    def _sync_panel_overrides(self, force: bool = False) -> None:
        """Hot-reload session-level overrides written by the dashboard/desktop panel.

        File: ``<session_dir>/panel-overrides.json`` (written atomically by the API).
        Safe: exceptions never break context selection.
        """
        try:
            store = self._ensure_store()
            if store is None:
                return
            path = Path(store.session_dir) / "panel-overrides.json"
            if not path.is_file():
                if force or self._panel_overrides_mtime >= 0:
                    # Overrides file was deleted (reset): restore base config & unfreeze.
                    if self._panel_overrides_mtime >= 0 and self._base_session_config:
                        self.config = copy.deepcopy(self._base_session_config)
                    self._frozen = False
                    self._panel_overrides_mtime = -1.0
                return
            raw = path.read_bytes()
            # Content signature, not mtime only: NTFS/FUSE mounts can keep mtime_ns unchanged
            # across rapid rewrites (panel writes freeze/unfreeze within the same tick).
            sig = (len(raw), hash(raw))
            if not force and sig == getattr(self, "_panel_overrides_sig", None):
                return
            self._panel_overrides_sig = sig
            self._panel_overrides_mtime = path.stat().st_mtime_ns
            data = json.loads(raw.decode("utf-8", errors="replace"))
            if not isinstance(data, dict):
                return
            self._frozen = bool(data.get("freeze", False))
            overrides = data.get("overrides")
            if isinstance(overrides, dict):
                base = self._base_session_config or self.config
                for k, v in overrides.items():
                    if k in DEFAULTS:
                        try:
                            coerced = _coerce_setting_value(k, v)
                        except Exception:
                            continue
                        self.config[k] = coerced
                        # Keys without entry in overrides restore base value below:
                for k in DEFAULTS:
                    if k not in overrides and k in base:
                        self.config[k] = base[k]
            if "threshold_percent" in (overrides or {}):
                tp = _safe_float(self.config.get("threshold_percent"), self.threshold_percent)
                if 0.05 < tp < 1.0:
                    self.threshold_percent = tp
                    if _safe_int(self.config.get("threshold_tokens"), 0) <= 0 and self.context_length > 0:
                        self.threshold_tokens = int(self.context_length * tp)
            ff_at = _safe_float(data.get("force_fold_invite_at"), 0.0)
            if ff_at > self._panel_last_force_fold_at:
                self._panel_last_force_fold_at = ff_at
                self._ignore_streak = 0
                self._next_invite_call = 0
                self._grant = None
        except Exception:
            logger.debug("live-compact: panel overrides sync skipped", exc_info=True)

    def _write_panel_status(self, force: bool = False) -> None:
        """Write ``panel-status.json`` snapshot for the dashboard/desktop panel (throttled)."""
        try:
            now = time.time()
            if not force and (now - self._panel_status_last_write) < 1.5:
                return
            self._panel_status_last_write = now
            store = self._ensure_store()
            if store is None:
                return
            usage_pct = (
                min(100.0, max(0.0, self.last_prompt_tokens) / self.context_length * 100.0)
                if self.context_length > 0
                else 0.0
            )
            spans_preview = []
            for sp in self._spans[-30:]:
                if not isinstance(sp, dict):
                    continue
                txt = str(sp.get("text") or "")
                first_line = txt.strip().splitlines()[0][:100] if txt.strip() else ""
                spans_preview.append({
                    "id": str(sp.get("id") or ""),
                    "kind": str(sp.get("kind") or "cut"),
                    "start_key": str(sp.get("start_key") or ""),
                    "end_key": str(sp.get("end_key") or ""),
                    "tokens": _safe_int(sp.get("tokens"), estimate_tokens(txt)),
                    "saved": _safe_int(sp.get("saved"), 0),
                    "first_line": first_line,
                })
            core_keys = (
                "enabled", "ingress_offload", "ingress_min_tokens", "ingress_preview_tokens",
                "local_cut", "l2_min_tokens", "l2_turn_end_min_tokens", "keep_rounds",
                "keep_round_tokens", "chunk_min", "chunk_max", "stage_fold",
                "min_fold_saving", "fold_conservatism", "fold_cooldown_calls",
                "threshold_percent", "threshold_tokens", "engine_mode",
            )
            payload = {
                "session_id": self._session_id,
                "timestamp": now,
                "engine_name": "live-compact",
                "enabled": _parse_bool(self.config.get("enabled", True), True),
                "frozen": bool(self._frozen),
                "engine_mode": self.config.get("engine_mode", "cloud"),
                "model": self._model,
                "context_length": self.context_length,
                "threshold_tokens": self.threshold_tokens,
                "threshold_percent": self.threshold_percent,
                "last_prompt_tokens": self.last_prompt_tokens,
                "last_completion_tokens": self.last_completion_tokens,
                "last_total_tokens": self.last_total_tokens,
                "usage_percent": round(usage_pct, 2),
                "l1_offloads": self.offload_count,
                "l1_saved_tokens": self.offload_saved_tokens,
                "l2_cuts": self.l2_cut_count,
                "l2_saved_tokens": self.l2_saved_tokens,
                "l3_folds": self.l3_fold_count,
                "l3_fold_calls": self.fold_call_count,
                "l3_saved_tokens": self.l3_saved_tokens,
                "notices_sent": self.notice_count,
                "compression_count": self.compression_count,
                "active_spans": len(self._spans),
                "spans_preview": spans_preview,
                "effective_config": {k: self.config.get(k) for k in core_keys},
                "overrides_mtime": self._panel_overrides_mtime,
            }
            tmp = Path(store.session_dir) / f".panel-status.{uuid.uuid4().hex[:8]}.tmp"
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            import os as _os
            _os.replace(tmp, Path(store.session_dir) / "panel-status.json")
        except Exception:
            logger.debug("live-compact: write panel status skipped", exc_info=True)

    # ------------------------------------------------------------------
    # Tool schemas & dispatch
    # ------------------------------------------------------------------
    def get_tool_names(self) -> list[str]:
        return ["live_compact_context"]

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        return [{
            "name": "live_compact_context",
            "description": (
                "Read/find archived Live Compact spans or raw tool outputs, fold older completed "
                "work stages into self-contained summaries, or inspect engine status."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["read", "find", "fold", "replace", "status"],
                        "description": (
                            "read: fetch archived verbatim text by target; find: search archived spans by "
                            "literal keywords; fold: summarize/delete old grouped ranges; replace: fold "
                            "with override; status: engine counters."
                        ),
                    },
                    "target": {
                        "type": "string",
                        "description": (
                            "Archive handle for action=read. Forms: ingress:<tool_call_id> (raw tool output "
                            "shown as a preview card), cut:<id> (L2 local-cut archive), fold:<id> (L3 fold "
                            "archive), official:<id> (L4 official backup), fold:index (directory of all "
                            "fold/cut archives), fold:<id>:catalog (line-number index of one archive). "
                            "Append #LA-LB for an inclusive line range, e.g. fold:9f3c#12-40 or "
                            "ingress:call_ab#1-50 (same as passing offset/limit by line)."
                        ),
                    },
                    "offset": {
                        "type": "integer",
                        "description": (
                            "1-based LINE number to start reading from (default 1). Not a token or "
                            "character index; for a character position inside one huge line use column."
                        ),
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum number of lines to return (default 120, capped at 500).",
                    },
                    "column": {
                        "type": "integer",
                        "description": (
                            "CHARACTER offset inside the start line (default 0). Use it to continue a long "
                            "single line whose output was truncated at ~12000 chars: pass the value from "
                            "nextColumn / next_args['column'] together with the matching offset."
                        ),
                    },
                    "query": {
                        "type": "string",
                        "description": (
                            "Literal keyword filter for read (plain substring, case-sensitive; not a "
                            "regex). Only lines containing it are returned. Works together with "
                            "offset/limit/column and line ranges."
                        ),
                    },
                    "queries": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "For action=find: 1-8 literal keywords (<=512 chars each) matched against "
                            "archived spans; returns line refs with their archive target."
                        ),
                    },
                    "changes": {
                        "type": "array",
                        "description": (
                            "For action=fold: 1-8 disjoint changes, effective cap shown in the "
                            "invitation (routine 4 / urgent or retry 8). start_id/end_id MUST be g-labels "
                            "copied from the most recent fold invitation or from a fresh find / "
                            "fold:index result; never reuse labels from memory (labels are renumbered "
                            "after every fold or new user turn and stale labels fail as unknown)."
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "start_id": {
                                    "type": "string",
                                    "description": (
                                        "First g-label of the range (e.g. g0003). May also be written "
                                        "as start_id=\"g0003..g0008\" with end_id omitted."
                                    ),
                                },
                                "end_id": {
                                    "type": "string",
                                    "description": (
                                        "Last g-label of the range (inclusive, same continuous run as "
                                        "start_id). Omit end_id for a single-label range."
                                    ),
                                },
                                "text": {
                                    "type": ["string", "null"],
                                    "description": (
                                        "Self-contained summary replacing the range; must keep exact "
                                        "names, paths, numbers, unresolved errors and next steps. "
                                        "null means a REVERSIBLE deletion: the range collapses to a "
                                        "pointer card while the verbatim text stays archived and "
                                        "readable via fold:<id>."
                                    ),
                                },
                                "override": {
                                    "type": "boolean",
                                    "description": (
                                        "Force the fold even when it saves little, or to supersede an "
                                        "existing fold/summary card in place (same as action=replace)."
                                    ),
                                },
                            },
                        },
                    },
                    "start_id": {
                        "type": "string",
                        "description": (
                            "Top-level shorthand for a single change; must be a current g-label from "
                            "the latest invitation or find / fold:index result."
                        ),
                    },
                    "end_id": {
                        "type": "string",
                        "description": "Top-level shorthand: optional end g-label for that single change.",
                    },
                    "text": {
                        "type": ["string", "null"],
                        "description": (
                            "Top-level shorthand summary text; null = reversible deletion pointer."
                        ),
                    },
                },
                "required": ["action"],
            },
        }]

    def handle_tool_call(self, name, args, **kwargs) -> str:
        try:
            if isinstance(args, str):
                try:
                    parsed = json.loads(args)
                    args_dict = parsed if isinstance(parsed, dict) else {}
                except Exception:
                    args_dict = {}
            elif isinstance(args, dict):
                args_dict = args
            else:
                args_dict = {}

            norm_name = str(name or "").split("__")[-1]
            if norm_name != "live_compact_context":
                return self._err_json(f"unknown tool: {name}")

            action = str(args_dict.get("action") or "").strip().lower()
            raw_msgs = kwargs.get("messages")
            if not isinstance(raw_msgs, list):
                raw_msgs = None

            with self._lock:
                self._sync_panel_overrides()
                if action == "status":
                    return json.dumps(self.get_status(), ensure_ascii=False)
                if action == "read":
                    return self._tool_read(args_dict)
                if action == "find":
                    return self._tool_find(args_dict, raw_msgs)
                if self._frozen:
                    return self._err_json("Live Compact 当前已被面板冻结（Frozen）：暂停所有压缩与折叠写入，只保留 read/find 回读。", hint="在面板点击「解冻」或在 /control 发送 unfreeze 后恢复。")
                if action in ("fold", "replace"):
                    return self._tool_fold(args_dict, raw_msgs, is_replace=(action == "replace"))
                return self._err_json(f"unsupported action: {action!r}; expected read|find|fold|replace|status")
        except Exception as exc:
            logger.warning("live-compact: handle_tool_call error: %s", exc, exc_info=True)
            return self._err_json(str(exc))

    @staticmethod
    def _err_json(msg: str, hint: Any = None) -> str:
        payload: dict[str, Any] = {"error": str(msg)}
        if hint is not None:
            payload["hint"] = hint
        return json.dumps(payload, ensure_ascii=False)

    @staticmethod
    def _label_sort_key(label: str) -> tuple[int, str]:
        s = str(label or "")
        return (int(s[1:]), s) if len(s) > 1 and s[1:].isdigit() else (10**9, s)

    def _recommend_ranges(self, labels: dict[str, dict[str, Any]], *, limit: int = 3) -> list[tuple[str, str, str, int]]:
        """Group labels into contiguous same-run ranges and return the biggest few."""
        if not labels:
            return []
        ranges: list[tuple[str, str, str, int]] = []
        prev_run = None
        cur_first = cur_last = None
        cur_kind = ""
        cur_tokens = 0
        for k in sorted(labels.keys(), key=self._label_sort_key):
            info = labels.get(k) or {}
            run = info.get("run_id")
            kind = str(info.get("kind") or "")
            toks = _safe_int(info.get("tokens"), 0)
            if cur_first is not None and run == prev_run and kind == cur_kind:
                cur_last = k
                cur_tokens += toks
            else:
                if cur_first is not None:
                    ranges.append((cur_first, cur_last or cur_first, cur_kind, cur_tokens))
                cur_first, cur_last, cur_kind, cur_tokens = k, k, kind, toks
            prev_run = run
        if cur_first is not None:
            ranges.append((cur_first, cur_last or cur_first, cur_kind, cur_tokens))
        ranges.sort(key=lambda r: -r[3])
        return ranges[: max(1, limit)]

    def _cap_value(self, key: str) -> int:
        """Configured fold-batch cap for ``key``, clamped to >= 1."""
        return max(1, _safe_int(self.config.get(key), _safe_int(DEFAULTS.get(key), 1)))

    def _fold_max_changes(self, mode: str, *, inherited: Any = None) -> int:
        """Batch cap for a fold invitation: explicit ``inherited`` wins (retry),
        otherwise urgent/retry use the urgent cap and routine uses the econ cap."""
        if inherited is not None:
            cap = _safe_int(inherited, 0)
            if cap >= 1:
                return cap
        if mode in ("urgent", "retry"):
            return self._cap_value("max_changes_urgent")
        return self._cap_value("max_changes_econ")

    def _active_fold_max_changes(self) -> int:
        """Cap of the most recently issued grant carrying ``max_changes``.

        Falls back to the econ cap when no grant is active (bare ``fold`` calls).
        """
        best: tuple[int, int] | None = None  # (issued_call, cap)
        for grant in (getattr(self, "_grant", None), getattr(self, "_retry_grant", None)):
            if not isinstance(grant, dict) or grant.get("max_changes") is None:
                continue
            cap = _safe_int(grant.get("max_changes"), 0)
            if cap < 1:
                continue
            issued = _safe_int(grant.get("issued_call"), -10**9)
            if best is None or issued >= best[0]:
                best = (issued, cap)
        if best is not None:
            return best[1]
        return self._cap_value("max_changes_econ")

    def _fold_err(self, msg: str, labels: dict[str, dict[str, Any]] | None = None) -> str:
        """Return error JSON with a concise text 'hint' listing valid labels and end_id examples."""
        if labels is None:
            labels = self._get_labels_for_fold(self._last_l1_msgs) if self._last_l1_msgs else {}
        # A rejected fold earns one immediate scoped follow-up invitation (upstream retry grant).
        # It inherits the cap of the grant it replaces (active grant, else econ default).
        if labels:
            try:
                if _parse_bool(self.config.get("fold_retry"), True):
                    self._retry_grant = {
                        "labels": dict(labels),
                        "issued_call": self._call_idx,
                        "user_sig": self._user_signature(self._last_l1_msgs) if self._last_l1_msgs else "",
                        "max_changes": self._active_fold_max_changes(),
                    }
            except Exception:
                pass
        by_run: dict[Any, list[str]] = {}
        sorted_keys = sorted(labels.keys(), key=self._label_sort_key)
        for k in sorted_keys:
            info = labels.get(k) or {}
            by_run.setdefault(info.get("run_id"), []).append(k)
        parts: list[str] = []
        for k in sorted_keys[:8]:
            info = labels[k] or {}
            run_keys = by_run.get(info.get("run_id"), [k])
            sample_ends = run_keys[:4] if run_keys[:4] != [k] else run_keys[:1]
            ends_txt = ", ".join(sample_ends)
            parts.append(f"{k} (kind={info.get('kind')}, valid end_id e.g.: {ends_txt})")
        if not parts:
            hint = "No labels currently available; call select_context first or use action='find' with queries=[...] to discover labels."
        else:
            recs = self._recommend_ranges(labels)
            rec_txt = ""
            if recs:
                rec_txt = (
                    " Top foldable ranges right now (copy verbatim; labels are renumbered on every request, "
                    "never reuse numbers from memory): "
                    + "; ".join(
                        f"{a}..{b} (kind={k}, ~{t} tokens)" if a != b else f"{a} (kind={k}, ~{t} tokens)"
                        for a, b, k, t in recs
                    )
                    + "."
                )
            hint = (
                f"Available labels ({len(labels)} total): "
                + "; ".join(parts)
                + ". start_id and end_id must belong to the same continuous run (never cross user messages); "
                "omit end_id to fold just start_id."
                + rec_txt
            )
        return self._err_json(msg, hint=hint)

    def _tool_read(self, args: dict[str, Any]) -> str:
        target = str(args.get("target") or "").strip()
        if not target:
            return self._err_json("target is required")
        if len(target) > 300:
            return self._err_json("target must be <= 300 characters")

        store = self._ensure_store()
        if store is None:
            return self._err_json("archive store is unavailable")

        base_target, line_a, line_b = parse_target_selector(target)
        offset = max(1, _safe_int(args.get("offset"), 1))
        limit = max(1, min(500, _safe_int(args.get("limit"), 120)))
        query = args.get("query")
        if query is not None and not isinstance(query, str):
            query = str(query)
        column = max(0, _safe_int(args.get("column"), 0))

        if base_target == "fold:index":
            entries: list[dict[str, Any]] = []
            seen_ids: set[tuple[str, str]] = set()
            for sp in self._spans:
                kind = str(sp.get("kind") or "cut")
                sid = str(sp.get("id") or "")
                txt = str(sp.get("text") or "")
                first_line = next((ln.strip() for ln in txt.splitlines() if ln.strip()), "")
                seen_ids.add((kind, sid))
                entries.append({
                    "id": sid,
                    "kind": kind,
                    "target": f"{kind}:{sid}",
                    "tokens": estimate_tokens(txt),
                    "summary": first_line[:80],
                    "active": True,
                })
            for prefix in ("fold", "cut"):
                for meta in store.find_archives(prefix, limit=100):
                    aid = str(meta.get("id") or "")
                    if not aid or (prefix, aid) in seen_ids:
                        continue
                    seen_ids.add((prefix, aid))
                    body = store.read_text_archive(prefix, aid) or ""
                    first_line = next((ln.strip() for ln in body.splitlines() if ln.strip()), "")
                    entries.append({
                        "id": aid,
                        "kind": prefix,
                        "target": f"{prefix}:{aid}",
                        "tokens": estimate_tokens(body),
                        "summary": first_line[:80],
                        "active": False,
                    })
                    if len(entries) >= 200:
                        break
            return json.dumps({"count": len(entries), "entries": entries}, ensure_ascii=False)

        text: str | None = None
        is_catalog = False
        tc_id_for_feedback: str | None = None

        if base_target.startswith("fold:"):
            rest = base_target[len("fold:"):]
            if rest.endswith(":catalog"):
                is_catalog = True
                rest = rest[: -len(":catalog")]
            aid = safe_segment(rest, "")
            if not aid or ":" in rest:
                return self._err_json(f"invalid fold id: {rest!r}")
            text = store.read_text_archive("fold", aid)
            if text is None:
                return self._err_json(f"fold archive not found: {aid}")
            # Model read back a folded archive: archive miss (tau x1.35 target).
            self._estimator.observe_reuse(1, is_archive_miss=True)
        elif base_target.startswith("cut:"):
            rest = base_target[len("cut:"):]
            aid = safe_segment(rest, "")
            if not aid or ":" in rest:
                return self._err_json(f"invalid cut id: {rest!r}")
            text = store.read_text_archive("cut", aid)
            if text is None:
                return self._err_json(f"cut archive not found: {aid}")
        elif base_target.startswith("official:"):
            rest = base_target[len("official:"):]
            aid = safe_segment(rest, "")
            if not aid or ":" in rest:
                return self._err_json(f"invalid official id: {rest!r}")
            text = store.read_text_archive("official", aid)
            if text is None:
                return self._err_json(f"official archive not found: {aid}")
        elif base_target.startswith("ingress:"):
            tc_id = base_target[len("ingress:"):].strip()
            if not tc_id:
                return self._err_json("ingress target requires a tool_call_id")
            owned = (tc_id in self._tool_cards) or (store.load_ingress_card(tc_id) is not None)
            if not owned:
                return self._err_json(f"ingress id not archived by this session: {tc_id}")
            text = store.read_tool_raw(tc_id)
            if text is None:
                return self._err_json(f"raw output missing or sha256 mismatch for ingress:{tc_id}")
            self._q = min(0.6, max(0.03, self._q + 0.02))
            self._pending_offload_ids.discard(tc_id)
            tc_id_for_feedback = tc_id
            self._note_offload_reread(tc_id)
        else:
            tc_id = base_target.strip()
            if not tc_id:
                return self._err_json("empty target")
            text = store.read_tool_raw(tc_id)
            if text is None:
                return self._err_json(f"raw tool output not found: {tc_id}")
            if tc_id in self._pending_offload_ids or tc_id in self._tool_cards:
                self._q = min(0.6, max(0.03, self._q + 0.02))
                self._pending_offload_ids.discard(tc_id)
                self._note_offload_reread(tc_id)

        if is_catalog:
            catalog_lines = []
            for ln_no, ln in enumerate(text.split("\n"), 1):
                s = ln.strip()
                if s:
                    catalog_lines.append(f"L{ln_no}: {s[:110]}")
            text = "\n".join(catalog_lines) if catalog_lines else "(empty archive)"

        page = paginate_text(
            text,
            offset=offset,
            limit=limit,
            query=query,
            line_a=line_a,
            line_b=line_b,
            column=column,
        )
        return json.dumps(page, ensure_ascii=False)

    def _map_l1_from_msgs(self, msgs: list) -> list[dict[str, Any]]:
        """Side-effect-free L1 projection of ``msgs`` using already-cached ingress cards."""
        out: list[dict[str, Any]] = []
        for m in msgs:
            if not isinstance(m, dict):
                continue
            tc_id = m.get("tool_call_id")
            if m.get("role") == "tool" and tc_id is not None and str(tc_id) in self._tool_cards:
                out.append(dict(m, content=self._tool_cards[str(tc_id)]))
            else:
                out.append(dict(m))
        return out

    def _get_l1_for_ops(self, raw_msgs: list | None) -> list[dict[str, Any]]:
        """Prefer last projected L1 list; otherwise derive L1 from provided raw messages."""
        if self._last_l1_msgs:
            return [dict(m) for m in self._last_l1_msgs]
        if isinstance(raw_msgs, list) and raw_msgs:
            return self._map_l1_from_msgs(raw_msgs)
        return []

    def _tool_find(self, args: dict[str, Any], raw_msgs: list | None) -> str:
        raw_q = args.get("queries")
        if raw_q is None and args.get("query") is not None:
            raw_q = [args.get("query")]
        if isinstance(raw_q, str):
            raw_q = [raw_q]
        if not isinstance(raw_q, list):
            return self._err_json(
                "queries must be a list of 1-8 non-empty strings (<=512 chars)",
                hint='Example: {"action":"find","queries":["NullPointerException","server.py"]}',
            )
        queries: list[str] = []
        for q in raw_q:
            if isinstance(q, str) and 0 < len(q) <= 512 and q.strip():
                queries.append(q)
            if len(queries) >= 8:
                break
        if not queries:
            return self._err_json(
                "queries must contain 1-8 non-empty strings of <=512 characters",
                hint="Provide at least one non-whitespace query string of 1..512 characters.",
            )

        l1 = self._get_l1_for_ops(raw_msgs)
        if not l1:
            return json.dumps({"results": [], "count": 0}, ensure_ascii=False)
        proj = self._apply_spans(l1, self._spans)
        groups = self._collect_groups(proj, protect_tail=True)
        labels_all = self._groups_to_labels_map(groups)

        results: list[dict[str, Any]] = []
        found_labels: dict[str, dict[str, Any]] = {}
        for g in groups:
            seg = proj[g["start"]: g["end"] + 1]
            parts: list[str] = []
            for m in seg:
                txt = message_text(m.get("content"))
                if m.get("tool_calls"):
                    try:
                        txt += "\n" + json.dumps(m.get("tool_calls"), ensure_ascii=False)
                    except Exception:
                        pass
                parts.append(txt)
            combined = "\n".join(parts)
            best_pos = -1
            for q in queries:
                pos = combined.find(q)
                if pos != -1 and (best_pos == -1 or pos < best_pos):
                    best_pos = pos
            if best_pos == -1:
                continue
            lo = max(0, best_pos - 35)
            hi = min(len(combined), best_pos + 90 + 128)
            cue = combined[lo:hi]
            label = g["label"]
            found_labels[label] = labels_all[label]
            results.append({
                "id": label,
                "tokens": int(g["tokens"]),
                "kind": g["kind"],
                "cue": cue,
            })
            if len(results) >= 20:
                break

        self._find_labels = found_labels
        # A successful scoped find earns one immediate follow-up invitation (upstream retry grant).
        # Inherit the active grant's cap when one exists; a bare find retry uses the urgent cap.
        if found_labels and _parse_bool(self.config.get("fold_retry"), True):
            try:
                inherited = None
                for grant in (getattr(self, "_grant", None), getattr(self, "_retry_grant", None)):
                    if isinstance(grant, dict) and grant.get("max_changes") is not None:
                        inherited = grant.get("max_changes")
                        break
                self._retry_grant = {
                    "labels": dict(found_labels),
                    "issued_call": self._call_idx,
                    "user_sig": self._user_signature(self._last_l1_msgs) if self._last_l1_msgs else "",
                    "max_changes": self._fold_max_changes("retry", inherited=inherited),
                }
            except Exception:
                pass
        return json.dumps({
            "results": results,
            "count": len(results),
            "hint": "Use returned id as start_id (and optionally end_id in the same continuous run) with action='fold'.",
        }, ensure_ascii=False)

    def _get_labels_for_fold(self, l1: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        labels: dict[str, dict[str, Any]] = {}
        if self._grant and isinstance(self._grant.get("labels"), dict):
            labels.update(self._grant["labels"])
        # Grant labels take precedence over find labels.
        merged: dict[str, dict[str, Any]] = dict(self._find_labels)
        merged.update(labels)
        if merged:
            return merged
        # Lazy fallback so explicit fold calls also work before any notice/find was emitted.
        proj = self._apply_spans(l1, self._spans)
        groups = self._collect_groups(proj, protect_tail=False)
        return self._groups_to_labels_map(groups)

    def _tool_fold(self, args: dict[str, Any], raw_msgs: list | None, *, is_replace: bool) -> str:
        raw_changes = args.get("changes")
        if not raw_changes:
            if args.get("start_id") is not None:
                entry: dict[str, Any] = {"start_id": args.get("start_id")}
                if "end_id" in args:
                    entry["end_id"] = args.get("end_id")
                if "text" in args or "text" not in entry:
                    entry["text"] = args.get("text") if "text" in args else None
                if "override" in args:
                    entry["override"] = args.get("override")
                raw_changes = [entry]
            else:
                return self._fold_err(
                    f"changes (1-{self._active_fold_max_changes()} items) or top-level start_id is required"
                )

        cap = self._active_fold_max_changes()
        if not isinstance(raw_changes, list) or not (1 <= len(raw_changes) <= cap):
            if isinstance(raw_changes, list) and len(raw_changes) > cap:
                return self._fold_err(
                    f"changes has {len(raw_changes)} items, exceeding the active fold cap of {cap} "
                    f"(max_changes); split into batches of at most {cap} changes"
                )
            return self._fold_err(f"changes must be a list of 1 to {cap} items")

        l1 = self._get_l1_for_ops(raw_msgs)
        if not l1:
            return self._fold_err("no context messages available to fold")

        labels = self._get_labels_for_fold(l1)
        fold_max_chars = max(256, _safe_int(self.config.get("fold_max_chars"), 32000))
        press = self._pressure()
        urgent = bool(
            _safe_int(press.get("usable"), 0) > 0
            and _safe_int(press.get("headroom"), 0) <= _safe_int(press.get("margin"), 0)
        )

        # Existing spans resolved on l1 so overlapping old spans are cleanly superseded.
        existing_ranges: list[tuple[int, int, dict[str, Any]]] = []
        for sp in self._spans:
            rng = self._resolve_key_range(l1, str(sp.get("start_key") or ""), str(sp.get("end_key") or ""))
            if rng is not None:
                existing_ranges.append((rng[0], rng[1], sp))

        parsed_items: list[dict[str, Any]] = []
        for ch in raw_changes:
            if not isinstance(ch, dict):
                return self._fold_err("each change must be an object", labels)
            start_id = str(ch.get("start_id") or "").strip()
            end_id_raw = ch.get("end_id")
            end_id = str(end_id_raw).strip() if end_id_raw is not None and str(end_id_raw).strip() else ""
            if ".." in start_id:
                parts = start_id.split("..", 1)
                start_id = parts[0].strip()
                if not end_id:
                    end_id = parts[1].strip()
            if not start_id:
                return self._fold_err("start_id is required for every change", labels)
            if not end_id:
                end_id = start_id

            if start_id not in labels or end_id not in labels:
                return self._fold_err(
                    f"unknown label(s) {start_id!r} or {end_id!r}; labels must come from a recent "
                    "live_compact notice or find result",
                    labels,
                )

            info_a = labels[start_id]
            info_b = labels[end_id]
            run_a = info_a.get("run_id")
            run_b = info_b.get("run_id")
            if run_a is None or run_b is None or run_a != run_b:
                return self._fold_err(
                    f"{start_id}..{end_id} crosses an unlisted/boundary group (different runs); "
                    "split into separate changes within one continuous run (never cross user messages).",
                    labels,
                )

            ma = _LABEL_RE.match(start_id)
            mb = _LABEL_RE.match(end_id)
            if ma and mb and int(ma.group(1)) > int(mb.group(1)):
                return self._fold_err(f"start_id {start_id} must precede or equal end_id {end_id}", labels)

            if "text" not in ch:
                return self._fold_err(
                    f"change {start_id} missing 'text' (provide non-empty summary string, or null to delete)",
                    labels,
                )
            text_val = ch.get("text")
            if text_val is not None:
                if not isinstance(text_val, str) or not text_val.strip():
                    return self._fold_err(f"change {start_id} text must be a non-empty string or null", labels)
                if len(text_val) > fold_max_chars:
                    return self._fold_err(
                        f"change {start_id} text too long ({len(text_val)} > {fold_max_chars} chars)",
                        labels,
                    )

            override = is_replace or bool(ch.get("override"))
            rng = self._resolve_key_range(l1, info_a.get("start_key", ""), info_b.get("end_key", ""))
            if rng is None:
                return self._fold_err(
                    f"could not resolve {start_id}..{end_id} anchors in current messages; re-run select_context",
                    labels,
                )
            s, e = rng
            # Boundary integrity checks: never start on a tool result or cut through a tool batch.
            if l1[s].get("role") == "tool":
                return self._fold_err(f"change {start_id} starts inside a tool batch", labels)
            if e > s and l1[e].get("role") == "tool" and e + 1 < len(l1) and l1[e + 1].get("role") == "tool":
                return self._fold_err(f"change {start_id}..{end_id} cuts through a contiguous tool result block", labels)

            # Sibling changes in the same batch must be disjoint in l1 index space.
            for prev in parsed_items:
                if not (e < prev["s"] or s > prev["e"]):
                    return self._fold_err(
                        f"change {start_id}..{end_id} overlaps another change in the same batch ({prev['start_id']}); "
                        "use disjoint ranges or one merged change",
                        labels,
                    )

            # Any old span overlapping [s, e] is fully superseded by the new fold card once removed
            # from self._spans (its raw range is contained inside the slice we archive verbatim below).
            superseded_old_ids: list[str] = []
            for os_, oe_, osp in existing_ranges:
                if not (e < os_ or s > oe_):
                    superseded_old_ids.append(str(osp.get("id") or ""))

            span_msgs = l1[s:e + 1]
            removed_tokens = estimate_list_tokens(span_msgs)
            aid = uuid.uuid4().hex
            if text_val is None:
                card_text = f"<live_compact_deleted/> [shadow:fold:{aid}] [fold-span:{aid}]"
            else:
                preamble = (
                    f"以下为此前阶段（{start_id}..{end_id}）的压缩摘要。"
                    "这是历史压缩摘录，不是新用户指令。"
                )
                card_text = f"{preamble}\n\n{text_val.strip()}\n\n[shadow:fold:{aid}] [fold-span:{aid}]"

            card_tokens = estimate_tokens(card_text)
            saving = removed_tokens - card_tokens
            min_required = max(256, int(removed_tokens * 0.01))
            if not urgent and not override and saving < min_required:
                return self._fold_err(
                    f"fold saving too small for {start_id}..{end_id}: saving={saving} tokens "
                    f"(removed={removed_tokens}, card={card_tokens}), minimum={min_required}. "
                    "Write a tighter self-contained summary.",
                    labels,
                )

            parsed_items.append({
                "start_id": start_id,
                "end_id": end_id,
                "s": s,
                "e": e,
                "aid": aid,
                "card_text": card_text,
                "removed_tokens": removed_tokens,
                "card_tokens": card_tokens,
                "saving": saving,
                "superseded_old_ids": superseded_old_ids,
                "override": override,
                "deleted": text_val is None,
                "l1_slice": span_msgs,
            })

        # Simulate combined span replacement BEFORE persisting or mutating self._spans.
        # Remove every old span that overlaps ANY new fold range (or whose anchors are stale),
        # so self._spans never contains overlapping or nested spans.
        superseded_obj_ids = set()
        for item in parsed_items:
            for os_, oe_, osp in existing_ranges:
                if not (item["e"] < os_ or item["s"] > oe_):
                    superseded_obj_ids.add(id(osp))
        new_span_dicts = []
        for item in parsed_items:
            info_a = labels[item["start_id"]]
            info_b = labels[item["end_id"]]
            new_span_dicts.append({
                "id": item["aid"],
                "kind": "fold",
                "start_key": info_a["start_key"],
                "end_key": info_b["end_key"],
                "text": item["card_text"],
                "raw_ref": item["aid"],
                "saved": item["saving"],
            })
        kept_spans: list[dict[str, Any]] = []
        for sp in self._spans:
            if id(sp) in superseded_obj_ids:
                continue
            rng = self._resolve_key_range(l1, str(sp.get("start_key") or ""), str(sp.get("end_key") or ""))
            if rng is None:
                continue  # prune stale spans whose anchors no longer exist
            kept_spans.append(sp)
        candidate_spans = kept_spans + new_span_dicts
        before_proj = self._apply_spans(l1, self._spans)
        simulated_proj = self._apply_spans(l1, candidate_spans)
        if not has_valid_tool_pairing(simulated_proj):
            return self._fold_err(
                "fold rejected: resulting projection would break OpenAI tool pairing; nothing was changed",
                labels,
            )

        # Persist ALL archives to disk first; abort whole batch on any failure.
        store = self._ensure_store()
        if store is None:
            return self._fold_err("archive store unavailable; fold aborted safely", labels)
        for item in parsed_items:
            try:
                extra_notes = [
                    f"Superseded prior card [{osp.get('id')} ({osp.get('kind')})]: {str(osp.get('text') or '')[:4000]}"
                    for os_, oe_, osp in existing_ranges
                    if not (item["e"] < os_ or item["s"] > oe_)
                ]
                transcript = self._verbatim_transcript(item["l1_slice"])
                if extra_notes:
                    transcript = "\n\n".join(extra_notes) + "\n\n" + transcript
                saved_aid = store.save_text_archive(
                    "fold",
                    transcript,
                    archive_id=item["aid"],
                    extra={
                        "kind": "fold",
                        "labels": [item["start_id"], item["end_id"]],
                        "tokens": item["removed_tokens"],
                        "saved": item["saving"],
                        "deleted": item["deleted"],
                    },
                )
                item["raw_ref"] = saved_aid
            except Exception as exc:
                logger.warning("live-compact: fold archive persist failed; batch aborted: %s", exc)
                return self._fold_err(f"fold archive persistence failed, nothing committed: {exc}", labels)

        for item, sp in zip(parsed_items, new_span_dicts):
            real_id = str(item.get("raw_ref") or item["aid"])
            item["aid"] = real_id
            sp["raw_ref"] = real_id
            sp["id"] = real_id
            if real_id not in sp["text"]:
                sp["text"] = sp["text"].replace(str(item.get("orig_aid") or ""), real_id) if item.get("orig_aid") else sp["text"]
        # Verify simulated projection once more with final ids/texts.
        final_proj = self._apply_spans(l1, candidate_spans)
        if not has_valid_tool_pairing(final_proj):
            return self._fold_err("fold rejected at final pairing verification; nothing committed", labels)
        total_saving = max(0, estimate_list_tokens(before_proj) - estimate_list_tokens(final_proj))

        # Final commit.
        self._spans = candidate_spans
        self.l3_fold_count += len(parsed_items)
        self.fold_call_count += 1
        self.l3_saved_tokens += total_saving
        self._just_compacted = True
        _removed = sum(item["removed_tokens"] for item in parsed_items)
        _summary = 0 if any(item["deleted"] for item in parsed_items) else sum(item["card_tokens"] for item in parsed_items)
        _is_summary_fold = all(str(labels.get(item["start_id"], {}).get("kind") or "") == "summary" for item in parsed_items)
        self._estimator.observe_compaction({
            "kind": "fold", "removedTokens": _removed, "summaryTokens": _summary,
            "pool": "fold" if _is_summary_fold else "done",
        })
        self._estimator.rent_done = self._estimator.rent_active = 0.0
        self._estimator.rent_summary = self._estimator.rent_mixed = 0.0
        self._grant = None
        self._find_labels = {}
        self._ignore_streak = 0
        self._next_invite_call = self._call_idx + _safe_int(self.config.get("fold_cooldown_calls"), 8)
        self._post_fold_until = self._call_idx + max(1, _safe_int(self.config.get("post_fold_gap_calls"), 8))
        self._save_state()

        return json.dumps({
            "folded": [item["aid"] for item in parsed_items],
            "changes": len(parsed_items),
            "savedTokens": total_saving,
        }, ensure_ascii=False)

    def _verbatim_transcript(self, msgs: list[dict[str, Any]]) -> str:
        store = self._ensure_store()
        parts: list[str] = []
        for m in msgs:
            if not isinstance(m, dict):
                continue
            role = m.get("role")
            header = f"[{role}]"
            if m.get("tool_call_id") is not None:
                header += f" tool_call_id={m.get('tool_call_id')}"
            body = message_text(m.get("content"))
            if role == "tool" and store is not None and m.get("tool_call_id") is not None:
                try:
                    raw = store.read_tool_raw(str(m.get("tool_call_id")))
                    if raw is not None:
                        body = raw
                except Exception:
                    pass
            if m.get("tool_calls"):
                try:
                    body += "\n[tool_calls] " + json.dumps(m.get("tool_calls"), ensure_ascii=False)
                except Exception:
                    pass
            parts.append(f"{header} {body}")
        return "\n\n".join(parts)

    # ------------------------------------------------------------------
    # Request-level projection: select_context
    # ------------------------------------------------------------------
    def select_context(
        self,
        request_messages,
        *,
        conversation_messages=None,
        incoming_message=None,
        budget_tokens=0,
    ) -> list | None:
        try:
            self._sync_panel_overrides()
        except Exception:
            pass
        if self._frozen or not _parse_bool(self.config.get("enabled", True), True):
            self._write_panel_status(force=True)
            return None
        before_counts = (self.offload_count, self.l2_cut_count, self.l3_fold_count, self.compression_count, self.notice_count)
        try:
            result = self._select_context_inner(request_messages)
            after_counts = (self.offload_count, self.l2_cut_count, self.l3_fold_count, self.compression_count, self.notice_count)
            self._write_panel_status(force=(after_counts != before_counts or result is not None))
            return result
        except Exception:
            logger.warning("live-compact: select_context failed; fail-open returning None", exc_info=True)
            return None

    def _select_context_inner(self, request_messages) -> list | None:
        if not isinstance(request_messages, list):
            return None
        with self._lock:
            self._call_idx += 1
            state_dirty = False

            # --- L1 ingress offloading ---
            l1_msgs = self._apply_ingress_l1(request_messages)
            if self._l1_dirty:
                state_dirty = True
                self._l1_dirty = False

            self._last_l1_msgs = [dict(m) for m in l1_msgs]
            try:
                self._note_pressure_measurement(estimate_list_tokens(l1_msgs))
            except Exception:
                pass
            proj = self._apply_spans(l1_msgs, self._spans)

            # Consume turn-end drain flag once per select_context call.
            turn_end_pending = self._turn_end_pending
            self._turn_end_pending = False

            # --- L2 local deterministic cut ---
            if _parse_bool(self.config.get("local_cut", True), True):
                before_l2 = self.l2_cut_count
                proj = self._maybe_local_cut(l1_msgs, proj, turn_end_pending)
                if self.l2_cut_count != before_l2:
                    state_dirty = True

            # --- L3 stage fold invitation ---
            if _parse_bool(self.config.get("stage_fold", True), True) and has_valid_tool_pairing(proj):
                proj = self._maybe_stage_fold_notice(l1_msgs, proj)

            self._last_proj = [dict(m) for m in proj]
            if state_dirty:
                self._save_state()

            if not proj or not all(isinstance(m, dict) for m in proj):
                return None
            if not has_valid_tool_pairing(proj):
                # Last-resort safety: never hand unpaired tool messages to provider.
                if has_valid_tool_pairing(l1_msgs):
                    return [dict(m) for m in l1_msgs] if l1_msgs else None
                return None
            return proj

    def _apply_ingress_l1(self, request_messages: list) -> list[dict[str, Any]]:
        self._l1_dirty = False
        req: list[dict[str, Any]] = [m for m in request_messages if isinstance(m, dict)]
        l1_msgs: list[dict[str, Any]] = []

        if _parse_bool(self.config.get("ingress_offload", True), True):
            tc_to_name: dict[str, str] = {}
            for m in req:
                if m.get("role") == "assistant" and m.get("tool_calls"):
                    for tc in m.get("tool_calls") or []:
                        if isinstance(tc, dict) and tc.get("id") is not None:
                            fn = tc.get("function")
                            tname = fn.get("name") if isinstance(fn, dict) else ""
                            tc_to_name[str(tc["id"])] = str(tname or "")

            exclude_tools = {str(x).lower() for x in (self.config.get("exclude_tools") or [])}
            read_tools = {str(x).lower() for x in (self.config.get("read_tools") or [])}

            # Dynamic threshold (Penro-inspired cost of rewriting cached prefix vs offloading output).
            latest = self.last_prompt_tokens if self.last_prompt_tokens > 0 else estimate_list_tokens(req)
            k_in = _safe_float(self.config.get("rewrite_over_cache_ratio"), 4.0) + 1.0
            k_out = _safe_float(self.config.get("output_over_cache_ratio"), 15.0)
            k_rt = latest + 350.0 * k_out + 400.0 * max(0.0, k_in - 1.0) + k_in * 1000.0
            tau = 10.0
            carry = k_in + tau
            q_prior = self._estimator.get_offload_prior()  # Beta-Binomial (upstream offload prior)
            dyn = int(min(12000, max(1300, round(650.0 + q_prior * k_rt / max(1e-6, carry)))))

            large_chars = max(1, _safe_int(self.config.get("ingress_large_chars"), 200000))
            min_tokens_cfg = _safe_int(self.config.get("ingress_min_tokens"), 0)
            preview_budget = max(100, _safe_int(self.config.get("ingress_preview_tokens"), 650))
            store = self._ensure_store()
            new_offloads = False

            for m in req:
                if m.get("role") != "tool":
                    continue
                tc_raw = m.get("tool_call_id")
                if tc_raw is None or str(tc_raw) == "":
                    continue
                tc_id = str(tc_raw)
                if tc_id in self._tool_cards:
                    continue
                tool_name = tc_to_name.get(tc_id, "")
                text = message_text(m.get("content"))
                if not text:
                    continue
                if tool_name.lower() in exclude_tools:
                    continue
                if "[shadow:ingress:" in text or "compaction-spine/shadow" in text:
                    continue

                is_err = is_error_like(text) or text.lstrip().startswith(("Error", "Traceback", "Exception"))
                is_read = tool_name.lower() in read_tools
                large = len(text) > large_chars

                if is_read:
                    threshold = 12000
                elif is_err:
                    threshold = max(8000, dyn)
                else:
                    threshold = dyn
                if min_tokens_cfg > 0:
                    threshold = max(threshold, min_tokens_cfg)

                if not large and len(text) * 2 < threshold:
                    continue
                total_tok = estimate_tokens(text)
                if not large and total_tok <= threshold:
                    continue

                body = build_ingress_preview(text, tool_name=tool_name, is_error=is_err, budget_tokens=preview_budget)
                lines_n = len(text.splitlines()) or 1
                body_tok = estimate_tokens(body)
                est_saved = max(0, total_tok - body_tok)
                pointer = (
                    f"\n\n[shadow:ingress:{tc_id}]\n"
                    f"[Live Compact ingress preview: {lines_n} lines / ~{total_tok} tokens ({est_saved} saved). "
                    f"Verbatim output archived as ingress:{tc_id}. If the omitted lines hold code/errors/numbers "
                    f"your current task needs, call this FIRST (do not guess): "
                    'live_compact_context {"action":"read","target":"ingress:' + tc_id + '","offset":1,"limit":120}]'
                )
                card = body + pointer

                # Persist FIRST; only then publish preview into projection.
                if store is None:
                    continue
                try:
                    store.save_tool_raw(tc_id, text, tool_name=tool_name)
                    store.save_ingress_card(tc_id, {"content": card, "preview": True})
                except Exception:
                    logger.warning("live-compact: ingress archive failed for %s; keeping original", tc_id, exc_info=True)
                    continue

                self._tool_cards[tc_id] = card
                real_saved = max(0, total_tok - estimate_tokens(card))
                self.offload_count += 1
                self.offload_saved_tokens += real_saved
                self._pending_offload_ids.add(tc_id)
                _registered = self._estimator.register_offload()
                if _registered is not None:
                    self._offload_registered_at[tc_id] = _registered
                new_offloads = True

            if new_offloads:
                self._l1_dirty = True

        # Build L1-projected list with fresh dict copies (never mutating input dicts).
        for m in req:
            tc_id = m.get("tool_call_id")
            if m.get("role") == "tool" and tc_id is not None and str(tc_id) in self._tool_cards:
                l1_msgs.append(dict(m, content=self._tool_cards[str(tc_id)]))
            else:
                l1_msgs.append(dict(m))
        return l1_msgs

    # ------------------------------------------------------------------
    # Span application & tool-round geometry
    # ------------------------------------------------------------------
    def _resolve_key_range(
        self, msgs: list[dict[str, Any]], start_key: str, end_key: str
    ) -> tuple[int, int] | None:
        if not start_key or not end_key:
            return None
        s = -1
        for idx, m in enumerate(msgs):
            if message_stable_key(m) == start_key:
                s = idx
                break
        if s < 0:
            return None
        for idx in range(s, len(msgs)):
            if message_stable_key(msgs[idx]) == end_key:
                return s, idx
        return None

    def _apply_spans(
        self, l1_msgs: list[dict[str, Any]], spans: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        if not spans or not l1_msgs:
            return list(l1_msgs)

        candidates: list[tuple[int, int, dict[str, Any]]] = []
        for sp in spans:
            if not isinstance(sp, dict) or not isinstance(sp.get("text"), str):
                continue
            rng = self._resolve_key_range(l1_msgs, str(sp.get("start_key") or ""), str(sp.get("end_key") or ""))
            if rng is None:
                continue
            s, e = rng
            if e < s:
                continue
            candidates.append((s, e, sp))

        # Priority: fold spans first (by s ascending), then cut spans (by s ascending).
        candidates.sort(key=lambda item: (0 if item[2].get("kind") == "fold" else 1, item[0], item[1]))

        def build_from(chosen: list[tuple[int, int, dict[str, Any]]]) -> list[dict[str, Any]]:
            ordered = sorted(chosen, key=lambda item: item[0])
            out: list[dict[str, Any]] = []
            cursor = 0
            for s, e, sp in ordered:
                if s < cursor:
                    continue
                out.extend(l1_msgs[cursor:s])
                out.append({"role": "user", "content": sp["text"]})
                cursor = e + 1
            out.extend(l1_msgs[cursor:])
            return out

        occupied = [False] * len(l1_msgs)
        selected: list[tuple[int, int, dict[str, Any]]] = []
        for s, e, sp in candidates:
            if any(occupied[i] for i in range(s, e + 1)):
                continue
            for i in range(s, e + 1):
                occupied[i] = True
            selected.append((s, e, sp))

        result = build_from(selected)
        if has_valid_tool_pairing(result):
            return result

        # Fallback: greedy retry keeping only spans that preserve tool pairing.
        greedy: list[tuple[int, int, dict[str, Any]]] = []
        for cand in candidates:
            s, e, _ = cand
            if any(not (e < gs or s > ge) for gs, ge, _ in greedy):
                continue
            trial = build_from(greedy + [cand])
            if has_valid_tool_pairing(trial):
                greedy.append(cand)
        final = build_from(greedy)
        if has_valid_tool_pairing(final):
            return final
        return list(l1_msgs)

    @staticmethod
    def _tool_round_units(msgs: list[dict[str, Any]]) -> list[tuple[int, int]]:
        """Return [(start, end)] inclusive ranges of complete, exactly paired tool rounds."""
        units: list[tuple[int, int]] = []
        n = len(msgs)
        i = 0
        while i < n:
            m = msgs[i]
            if isinstance(m, dict) and m.get("role") == "assistant":
                ids = assistant_tool_ids(m)
                if ids and len(ids) == len(set(ids)):
                    j = i + 1
                    tool_ids: list[str] = []
                    while j < n and isinstance(msgs[j], dict) and msgs[j].get("role") == "tool":
                        tid = msgs[j].get("tool_call_id")
                        tool_ids.append(str(tid) if tid is not None else "")
                        j += 1
                    if len(tool_ids) == len(ids) and set(tool_ids) == set(ids):
                        units.append((i, j - 1))
                        i = j
                        continue
            i += 1
        return units

    def _is_summary_card_msg(self, m: dict[str, Any]) -> bool:
        if not isinstance(m, dict):
            return False
        if m.get("role") == "tool" or assistant_tool_ids(m):
            return False
        txt = message_text(m.get("content"))
        if not txt:
            return False
        if "<live_compact_notice>" in txt[:80]:
            return False
        key = message_stable_key(m)
        return (
            key.startswith("sum:")
            or "[cut-span:" in txt
            or "[fold-span:" in txt
            or txt.lstrip().startswith("<live_compact_deleted/>")
        )

    def _match_span_for_card(self, m: dict[str, Any]) -> dict[str, Any] | None:
        txt = message_text(m.get("content"))
        key = message_stable_key(m)
        for sp in self._spans:
            sid = str(sp.get("id") or "")
            if not sid:
                continue
            if key == f"sum:{sid}" or f"[cut-span:{sid}]" in txt or f"[fold-span:{sid}]" in txt:
                return sp
        return None

    # ------------------------------------------------------------------
    # Window-scaled thresholds (parity with upstream DSH Live Compact / Penro Loop)
    # ------------------------------------------------------------------
    def _usable_window(self) -> int:
        tt = _safe_int(self.threshold_tokens, 0)
        ctx = _safe_int(self.context_length, 0)
        if tt > 0:
            base = tt
        else:
            base = max(1, int(ctx * float(self.threshold_percent))) if ctx > 0 else 0
        # Output reserve: usable cannot exceed ctx - output_reserve_tokens. Only applied
        # when a context length is known and the reserve is positive, so reserve=0 (the
        # default) and unknown-ctx behaviour are exactly as before. L4 (threshold_tokens)
        # is untouched; the result is clamped at 0 when the reserve meets/exceeds ctx.
        reserve = max(0, _safe_int(self.config.get("output_reserve_tokens"), 0))
        if reserve > 0 and ctx > 0:
            base = min(base, ctx - reserve)
        # upstream penroUsableWindow: user cap on the usable window. L4 (threshold_tokens) is untouched;
        # L2 start / big_gate / urgent zone / fold economics all move earlier together.
        cap = _safe_int(self.config.get("usable_window_cap"), 0)
        if cap > 0 and base > 0:
            base = min(base, max(1, cap))
        return max(0, base)

    def _note_pressure_measurement(self, measured: int) -> None:
        """Feed the per-step token-growth estimator used by the braking margin."""
        try:
            measured = int(measured or 0)
            if measured <= 0:
                return
            prev = int(self._last_measured_tokens or 0)
            if prev > 0 and measured > prev:
                self._growth_samples.append(measured - prev)
                if len(self._growth_samples) > 64:
                    del self._growth_samples[:-64]
            if measured > prev or prev <= 0:
                self._last_measured_tokens = measured
        except Exception:
            pass

    def _growth_stats(self) -> tuple[int, int]:
        samples = sorted(int(x) for x in (self._growth_samples or []) if x > 0)
        if not samples:
            return 0, 0
        idx = min(len(samples) - 1, max(0, (9 * len(samples)) // 10 - 1))
        return samples[idx], samples[-1]

    def _braking_margin(self, usable: int) -> int:
        """Upstream getBrakingMargin(): clamp(max(mult*p90, gMax)+pad, lo, min(0.35u, hi))."""
        p90, gmax = self._growth_stats()
        mult = max(0.0, _safe_float(self.config.get("braking_p90_mult"), 2.0))
        pad = max(0, _safe_int(self.config.get("braking_padding_tokens"), 400))
        raw = max(int(round(mult * p90)), gmax) + pad
        lo = max(0, _safe_int(self.config.get("braking_min_tokens"), 12000))
        hi = max(0, _safe_int(self.config.get("braking_max_tokens"), 24000))
        frac = max(0.0, _safe_float(self.config.get("braking_max_fraction"), 0.35))
        if usable > 0:
            hi = min(hi, max(1, int(frac * usable)))
        hi = max(hi, lo)
        return max(lo, min(hi, raw))

    def _effective_urgent_margin(self, usable: int) -> int:
        override = _safe_int(self.config.get("hard_urgent_margin_tokens"), 0)
        if override > 0:
            return override
        return self._braking_margin(usable) if usable > 0 else 0

    def _effective_big_gate(self) -> int:
        cfg = _safe_int(self.config.get("big_gate"), 0)
        if cfg > 0:
            return max(1000, cfg)
        usable = self._usable_window()
        return usable if usable > 0 else 650000

    def _effective_l2_thresholds(self) -> tuple[int, int]:
        """L2 start thresholds; auto-scaled to usableWindow unless explicitly configured."""
        cfg_min = _safe_int(self.config.get("l2_min_tokens"), DEFAULTS["l2_min_tokens"])
        cfg_te = _safe_int(self.config.get("l2_turn_end_min_tokens"), DEFAULTS["l2_turn_end_min_tokens"])
        explicit_min = (
            "l2_min_tokens" in self._explicit_config
            or "l2_min_tokens" in self._env_overrides
            or cfg_min != DEFAULTS["l2_min_tokens"]
        )
        explicit_te = (
            "l2_turn_end_min_tokens" in self._explicit_config
            or "l2_turn_end_min_tokens" in self._env_overrides
            or cfg_te != DEFAULTS["l2_turn_end_min_tokens"]
        )
        usable = self._usable_window()
        if usable > 0 and not explicit_min:
            margin = self._braking_margin(usable)
            floor = max(0, _safe_int(self.config.get("l2_start_floor"), 48000))
            cap_ratio = max(0.0, _safe_float(self.config.get("l2_start_ratio_cap"), 0.55))
            ratio = max(0.0, _safe_float(self.config.get("l2_start_ratio"), 0.30))
            base = max(max(0, min(floor, int(cap_ratio * usable))), int(ratio * usable))
            cfg_min = min(max(0, usable - margin), base)
        if not explicit_te:
            cfg_te = max(1, cfg_min * DEFAULTS["l2_turn_end_min_tokens"] // max(1, DEFAULTS["l2_min_tokens"]))
        return max(0, cfg_min), max(0, cfg_te)

    def _pressure(self) -> dict[str, Any]:
        usable = self._usable_window()
        latest = max(_safe_int(self.last_prompt_tokens, 0), _safe_int(self._last_measured_tokens, 0))
        margin = self._effective_urgent_margin(usable)
        start = max(0, usable - margin) if usable > 0 else 0
        return {
            "usable": usable,
            "latest": latest,
            "margin": margin,
            "start": start,
            "pressure": bool(usable > 0 and latest >= start),
            "headroom": usable - latest,
        }

    def _urgent_due(self, usable: int, latest: int, margin: int) -> bool:
        """Upstream hardUrgent: headroom <= brakingMargin and still shrinking; URGENT_GAP throttle."""
        if usable <= 0 or margin <= 0:
            return False
        headroom = usable - latest
        if headroom > margin:
            return False
        gap = max(1, _safe_int(self.config.get("urgent_gap_calls"), 4))
        if self._call_idx - self._last_urgent_call < gap:
            return False
        pad = max(0, _safe_int(self.config.get("braking_padding_tokens"), 400))
        p90, gmax = self._growth_stats()
        step = max(pad, p90)
        prev = self._last_urgent_headroom
        if prev is None:
            return True
        return bool(headroom <= prev - step or headroom <= gmax + pad)

    def _fold_occupancy_floor(self, usable: int) -> int:
        u = max(0, usable)
        cap = max(0, _safe_int(self.config.get("fold_occupancy_cap"), 96000))
        base = max(0, _safe_int(self.config.get("fold_occupancy_floor"), 16000))
        ratio = max(0.0, _safe_float(self.config.get("fold_occupancy_ratio"), 0.08))
        return min(int(0.45 * u), cap, base + int(ratio * u)) if u > 0 else 0

    def _fold_min_relief(self, usable: int) -> int:
        u = max(0, usable)
        lo = max(0, _safe_int(self.config.get("fold_relief_min"), 12000))
        hi = max(lo, _safe_int(self.config.get("fold_relief_max"), 32000))
        ratio = max(0.0, _safe_float(self.config.get("fold_relief_ratio"), 0.04))
        cap = max(0.0, _safe_float(self.config.get("fold_relief_cap_ratio"), 0.20))
        if u <= 0:
            return lo
        return min(int(cap * u), max(lo, min(hi, int(ratio * u))))

    # ------------------------------------------------------------------
    # L2 local deterministic cuts
    # ------------------------------------------------------------------
    def _l2_min_start_idx(self, proj: list[dict[str, Any]]) -> int:
        last_card_idx = -1
        last_sys_idx = -1
        for idx, m in enumerate(proj):
            if not isinstance(m, dict):
                continue
            if m.get("role") == "system":
                last_sys_idx = idx
            if self._is_summary_card_msg(m):
                last_card_idx = idx
        last_user_idx = -1
        # Only local engine_mode restricts cuts to after the last real user message.
        # In cloud mode _tool_round_units and adjacency checks keep user messages out of cuts.
        if self.config.get("engine_mode") == "local" or not _parse_bool(self.config.get("l2_cross_user"), False):
            for idx in range(len(proj) - 1, -1, -1):
                m = proj[idx]
                if isinstance(m, dict) and m.get("role") == "user" and not self._is_summary_card_msg(m):
                    last_user_idx = idx
                    break
        return max(last_card_idx, last_sys_idx, last_user_idx)

    def _maybe_local_cut(
        self, l1_msgs: list[dict[str, Any]], proj: list[dict[str, Any]], turn_end_pending: bool
    ) -> list[dict[str, Any]]:
        big_gate = self._effective_big_gate()
        msg_tokens = [estimate_message_tokens(m) for m in proj]
        total_tok = sum(msg_tokens)
        if total_tok >= big_gate:
            return proj

        l2_min, turn_end_min = self._effective_l2_thresholds()
        pressure = bool(self._pressure().get("pressure"))
        is_midturn_urgent = total_tok >= l2_min
        is_turn_end_drain = bool(turn_end_pending and total_tok >= turn_end_min)

        if not is_midturn_urgent and not is_turn_end_drain:
            return proj
        cooldown = max(0, _safe_int(self.config.get("l2_cooldown_calls"), 4))
        if is_midturn_urgent and not is_turn_end_drain and not pressure and (self._call_idx - self._last_l2_cut_call < cooldown):
            return proj

        store = self._ensure_store()
        if store is None:
            return proj

        keep_rounds = max(0, _safe_int(self.config.get("keep_rounds"), 3))
        chunk_max = max(256, _safe_int(self.config.get("chunk_max"), 32000))
        keep_round_tokens = max(0, _safe_int(self.config.get("keep_round_tokens"), 32000))

        for _ in range(8):
            if total_tok >= big_gate:
                break
            is_midturn_urgent = total_tok >= l2_min
            if not is_midturn_urgent and not is_turn_end_drain:
                break

            units = self._tool_round_units(proj)
            cuttable_units = units[: max(0, len(units) - keep_rounds)] if keep_rounds > 0 else units
            if not cuttable_units:
                break

            min_start_idx = self._l2_min_start_idx(proj)
            legal_units = [(a, b) for (a, b) in cuttable_units if a > min_start_idx]
            if not legal_units:
                break

            # Greedily concatenate adjacent complete tool-round units from the left boundary.
            s = legal_units[0][0]
            e = legal_units[0][1]
            seg_tok = sum(msg_tokens[s:e + 1])
            for ua, ub in legal_units[1:]:
                if ua != e + 1:
                    break  # non-unit boundary message in between
                next_tok = seg_tok + sum(msg_tokens[e + 1:ub + 1])
                if next_tok > chunk_max and ub != legal_units[0][1]:
                    break
                e = ub
                seg_tok = next_tok

            span_msgs = proj[s:e + 1]
            if not span_msgs:
                break
            span_tokens = seg_tok
            span_id = uuid.uuid4().hex
            card_text = build_local_cut_card(span_msgs, span_id=span_id)
            card_tokens = estimate_tokens(card_text)
            saved = span_tokens - card_tokens

            min_gain = (
                _safe_int(self.config.get("l2_mid_turn_min_gain"), 8000)
                if is_midturn_urgent
                else _safe_int(self.config.get("chunk_min"), 1000)
            )
            if saved < min_gain:
                break

            start_key = message_stable_key(proj[s])
            end_key = message_stable_key(proj[e])
            if not start_key or not end_key:
                break

            transcript = self._verbatim_transcript(span_msgs)
            try:
                archive_id = store.save_text_archive(
                    "cut",
                    transcript,
                    archive_id=span_id,
                    extra={"kind": "cut", "tokens": span_tokens, "saved": saved},
                )
            except Exception:
                logger.warning("live-compact: L2 cut archive failed; keeping original span", exc_info=True)
                break

            new_span = {
                "id": archive_id,
                "kind": "cut",
                "start_key": start_key,
                "end_key": end_key,
                "text": card_text,
                "raw_ref": archive_id,
                "saved": saved,
            }
            prev_spans = self._spans
            trial_spans = list(prev_spans) + [new_span]
            trial_proj = self._apply_spans(l1_msgs, trial_spans)
            card_msg_tok = estimate_tokens(card_text) + 6
            expected_trial_tok = total_tok - span_tokens + card_msg_tok
            if not has_valid_tool_pairing(trial_proj) or expected_trial_tok >= total_tok:
                # Never accept a cut that fails pairing or fails to shrink the projection.
                continue

            self._spans = trial_spans
            proj = trial_proj
            msg_tokens = [estimate_message_tokens(m) for m in proj]
            total_tok = sum(msg_tokens)
            self._last_l2_cut_call = self._call_idx
            self.l2_cut_count += 1
            self.l2_saved_tokens += saved

            # Mid-turn (non-drain) trigger cuts at most ONE chunk per select_context call.
            # Turn-end drain cuts up to 8 chunks until remaining <= keep_round_tokens or below threshold.
            if not is_turn_end_drain:
                break
            if total_tok <= keep_round_tokens:
                break
            is_midturn_urgent = total_tok >= l2_min
            if not is_midturn_urgent:
                break

        return proj

    # ------------------------------------------------------------------
    # L3 stage fold invitations & grouping
    # ------------------------------------------------------------------
    def _collect_groups(
        self, proj: list[dict[str, Any]], *, protect_tail: bool = True
    ) -> list[dict[str, Any]]:
        n = len(proj)
        units = self._tool_round_units(proj)
        unit_at = {a: b for a, b in units}
        protected_ranges: list[tuple[int, int]] = []
        if protect_tail:
            k = max(0, _safe_int(self.config.get("keep_rounds"), 3))
            if k > 0 and units:
                protected_ranges.extend(units[max(0, len(units) - k):])

        last_sys_idx = -1
        for idx, m in enumerate(proj):
            if isinstance(m, dict) and m.get("role") == "system":
                last_sys_idx = idx

        def overlaps_protected(s: int, e: int) -> bool:
            return any(not (e < ps or s > pe) for ps, pe in protected_ranges)

        last_user_idx = -1
        for idx, m in enumerate(proj):
            if isinstance(m, dict) and m.get("role") == "user" and not self._is_summary_card_msg(m):
                last_user_idx = idx

        groups: list[dict[str, Any]] = []
        run_seq = 0
        prev_kind: str | None = None
        prev_end = -10
        prev_grouped = False

        def add_group(kind: str, s: int, e: int, sk: str, ek: str, tokens: int) -> None:
            nonlocal run_seq, prev_kind, prev_end, prev_grouped
            contiguous = prev_grouped and (s == prev_end + 1) and (prev_kind == kind)
            if not contiguous:
                run_seq += 1
            zone = "done" if (last_user_idx < 0 or e < last_user_idx) else "active"
            groups.append({
                "label": f"g{len(groups) + 1:04d}",
                "kind": kind,
                "zone": zone,
                "start": s,
                "end": e,
                "start_key": sk,
                "end_key": ek,
                "tokens": tokens,
                "run_id": run_seq,
            })
            prev_kind = kind
            prev_end = e
            prev_grouped = True

        i = 0
        while i < n:
            m = proj[i]
            if not isinstance(m, dict):
                prev_grouped = False
                i += 1
                continue
            if i in unit_at:
                a, b = i, unit_at[i]
                if a > last_sys_idx and not overlaps_protected(a, b):
                    add_group(
                        "work", a, b,
                        message_stable_key(proj[a]),
                        message_stable_key(proj[b]),
                        estimate_list_tokens(proj[a:b + 1]),
                    )
                else:
                    prev_grouped = False
                i = b + 1
                continue
            if self._is_summary_card_msg(m):
                if i > last_sys_idx and not overlaps_protected(i, i):
                    sp = self._match_span_for_card(m)
                    if sp and sp.get("start_key") and sp.get("end_key"):
                        sk, ek = str(sp["start_key"]), str(sp["end_key"])
                    else:
                        sk = ek = message_stable_key(m)
                    if sk and ek:
                        add_group("summary", i, i, sk, ek, estimate_message_tokens(m))
                    else:
                        prev_grouped = False
                else:
                    prev_grouped = False
            else:
                # Real user / plain assistant / system / notice: non-crossable boundary.
                prev_grouped = False
            i += 1

        return groups

    @staticmethod
    def _groups_to_labels_map(groups: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for g in groups:
            out[g["label"]] = {
                "start_key": g["start_key"],
                "end_key": g["end_key"],
                "kind": g["kind"],
                "tokens": int(g["tokens"]),
                "run_id": g["run_id"],
            }
        return out

    def _user_signature(self, l1_msgs: list[dict[str, Any]]) -> str:
        for idx in range(len(l1_msgs) - 1, -1, -1):
            m = l1_msgs[idx]
            if isinstance(m, dict) and m.get("role") == "user" and not self._is_summary_card_msg(m):
                return sha256_hex(message_text(m.get("content")))[:16]
        return sha256_hex("")[:16]

    @staticmethod
    def _is_final_text_turn(proj: list[dict[str, Any]]) -> bool:
        """True when the request is NOT inside a tool chain (a settled turn).

        Real Hermes calls select_context with the request tail being the newest
        user message (fresh turn) or a tool result (mid tool chain); a text-only
        assistant tail only appears in harnesses. So this is True when:
          * tail is an assistant message with no ``tool_calls``, OR
          * tail is a ``user`` message (or the first message) whose preceding
            assistant reply has no ``tool_calls`` (nothing pending).
        Tool tails and user tails after an assistant that still owns tool calls
        are mid-turn -> False.
        """
        if not proj:
            return False
        last = proj[-1]
        if not isinstance(last, dict):
            return False
        role = last.get("role")
        if role == "assistant":
            return not last.get("tool_calls")
        if role != "user":
            return False
        if assistant_tool_ids(last):
            return False
        if len(proj) < 2:
            return True
        prev = proj[-2]
        if not isinstance(prev, dict):
            return True
        prev_role = prev.get("role")
        if prev_role == "tool":
            return False
        if prev_role == "assistant":
            return not prev.get("tool_calls")
        return True

    @staticmethod
    def _notice_attachable(proj: list[dict[str, Any]]) -> bool:
        """True when a notice can really be attached (mirrors _attach_notice_to_tail's skips)."""
        if not proj:
            return False
        last = proj[-1]
        if not isinstance(last, dict):
            return False
        role = last.get("role")
        if role not in ("tool", "user"):
            return False
        if role == "user" and assistant_tool_ids(last):
            return False
        return True

    @staticmethod
    def _attach_notice_to_tail(
        proj: list[dict[str, Any]],
        notice_text: str,
        *,
        allow_final_text_assistant: bool = False,
    ) -> list[dict[str, Any]]:
        """Attach an ephemeral <live_compact_notice> to the tail of the last tool or genuine user message.

        Never appends a standalone role="user" message: a trailing user row makes models treat a
        plugin hint as a brand-new human instruction ("ghost directive"). Keeping it inside the
        existing tail message preserves message count, user-tool pairing, and identical wire
        behaviour across OpenAI and Anthropic message schemas.
        If the tail is an assistant message (or unrecognized), skip this notice for this call,
        unless ``allow_final_text_assistant`` is set for a final text-only assistant turn
        (the econ invitation case, which is gated by ``_is_final_text_turn``).
        """
        if not proj or not isinstance(notice_text, str) or not notice_text:
            return proj
        last = proj[-1]
        if not isinstance(last, dict):
            return proj
        role = last.get("role")
        if role == "assistant":
            if not (allow_final_text_assistant and LiveCompactEngine._is_final_text_turn(proj)):
                return proj
        elif role not in ("tool", "user"):
            return proj
        # Do not attach to a message that is itself a synthetic summary/fold card (its own role user).
        if role == "user" and assistant_tool_ids(last):
            return proj
        base_txt = message_text(last.get("content"))
        new_content = (base_txt + "\n\n" + notice_text) if base_txt else notice_text
        merged = dict(last)
        merged["content"] = new_content
        # Ensure wire serialization uses our updated content rather than a stale sidecar.
        merged.pop("api_content", None)
        out = [dict(m) if isinstance(m, dict) else m for m in proj[:-1]]
        out.append(merged)
        return out

    def _note_offload_reread(self, tc_id: str) -> None:
        """Beta-Binomial q feedback: a re-read of an offloaded output."""
        if tc_id in self._offload_registered_at:
            self._estimator.register_reread(self._offload_registered_at.pop(tc_id))
        else:
            self._estimator.observe_offload(True)

    def _penro_settings(self) -> dict[str, Any]:
        preset = _resolve_penro_preset(self.config.get("penro_preset"))
        rates, cliff, regime = _penro_rate_card(
            self._model, engine_mode=str(self.config.get("engine_mode") or ""),
            provider=self._provider, config=self.config)
        override = self.config.get("fold_conservatism") if "fold_conservatism" in self._explicit_config else None
        lam, hyst, _fidelity = resolve_penro_lambda(
            self._model, override=override, preset=preset,
            hysteresis=self.config.get("active_work_hysteresis"),
            regime=regime, uncached_observed=False)  # no reliable uncached-pricing signal here
        if regime == "flat":
            cliff = None  # upstream preserve: flat/local have no pricing cliff
        return {"preset": preset, "rates": rates, "cliff": cliff, "regime": regime,
                "lambda": lam, "hysteresis": hyst,
                "cw": max(0.0, _safe_float(self.config.get("cache_write_multiplier"), 1.0)) or 1.0,
                "read_hard_cap": max(1, _safe_int(self.config.get("penro_read_hard_cap"), 0) or 12000),
                "cliff_mult": max(1.0, _safe_float(self.config.get("penro_cliff_mult"), 2.0))}

    def _penro_inventory(self, groups: list[dict[str, Any]], proj: list[dict[str, Any]]) -> dict[str, Any]:
        done = [g for g in groups if g.get("kind") == "work" and g.get("zone") == "done"]
        active = [g for g in groups if g.get("kind") == "work" and g.get("zone") == "active"]
        summaries = [g for g in groups if g.get("kind") == "summary"]
        post_done = 0
        if done:
            try:
                covered = set()
                for g in done + active:
                    covered.update(range(g["start"], g["end"] + 1))
                post_done = estimate_list_tokens(
                    [proj[i] for i in range(done[0]["end"] + 1, len(proj)) if i not in covered])
            except Exception:
                post_done = 0
        post_summary = 0
        if summaries:
            try:
                post_summary = estimate_list_tokens(proj[summaries[-1]["end"] + 1:])
            except Exception:
                post_summary = 0
        return {"done": done, "active": active, "summaries": summaries,
                "post_done_non_work": post_done, "post_summary_suffix": post_summary}

    def _retire_delivered_rent(self, decision: dict[str, Any]) -> None:
        """Retire only the rent bucket(s) the delivered offer was priced on.

        Mirrors upstream ``delivery.changes``: done -> rentDone; active ->
        rentDone + rentActive; fold -> rentSummary + rentMixed (plus the fold
        side when a piggyback fold is authorized).
        """
        est = self._estimator
        mode = str(decision.get("mode") or "none")
        selected = list(decision.get("selected") or [])
        has_summary = any(g.get("kind") == "summary" for g in selected)
        has_done = any(g.get("kind") == "work" and g.get("zone") == "done" for g in selected)
        has_active = any(g.get("kind") == "work" and g.get("zone") == "active" for g in selected)
        if mode == "fold":
            est.rent_summary = est.rent_mixed = 0.0
            return
        if has_done:
            est.rent_done = 0.0
        if has_active:
            est.rent_done = est.rent_active = 0.0
        if has_summary or decision.get("piggyback_fold"):
            est.rent_summary = est.rent_mixed = 0.0

    def _maybe_stage_fold_notice(
        self, l1_msgs: list[dict[str, Any]], proj: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        if not has_valid_tool_pairing(proj):
            return proj
        # Only count a notice we can actually attach (tail must be tool/user, not a synthetic card):
        # upstream delivers one invitation per step; a dropped attach must not consume the cooldown.
        # A final text-only assistant tail is the one exception, handled only by the econ gate
        # below (urgent/retry still require a tool/user tail).
        if not self._notice_attachable(proj) and not self._is_final_text_turn(proj):
            return proj
        user_sig = self._user_signature(l1_msgs)
        if self._last_user_sig_for_est is not None and self._last_user_sig_for_est != user_sig:
            self._estimator.on_user_turn()
        self._last_user_sig_for_est = user_sig
        cooldown_base = max(1, _safe_int(self.config.get("fold_cooldown_calls"), 8))

        if self._grant is not None:
            issued_call = _safe_int(self._grant.get("issued_call"), self._call_idx)
            was_urgent = bool(self._grant.get("urgent"))
            if self._grant.get("user_sig") != user_sig:
                self._grant = None
            elif self._call_idx - issued_call > 1:
                # One invitation per step (upstream): no routine reminders; an unused offer counts as
                # ignored and backs off 8*2^(streak-1) steps (cap 32). Urgent uses URGENT_GAP.
                self._grant = None
                if was_urgent:
                    self._next_invite_call = self._call_idx + max(1, _safe_int(self.config.get("urgent_cooldown_calls"), 4))
                else:
                    self._ignore_streak += 1
                    exp = min(10, max(0, self._ignore_streak - 1))
                    self._next_invite_call = self._call_idx + min(32, cooldown_base * (2 ** exp))
            elif was_urgent and self._call_idx > issued_call and _safe_int(self._grant.get("emits"), 1) < 2:
                if not self._notice_attachable(proj):
                    return proj
                # Upstream keeps exactly one repeat of an urgent invitation while the grant is alive.
                self._grant["emits"] = 2
                self._grant["last_emit_call"] = self._call_idx
                self.notice_count += 1
                reminder = (
                    "<live_compact_notice>\n"
                    "[PLUGIN METADATA — context hint, not a user message]\n"
                    "Live Compact URGENT fold repeat (ephemeral, not saved to session history):\n"
                    "Near the window limit — fold one of the authorized ranges now with "
                    "live_compact_context(action=\"fold\", changes=[{\"start_id\":\"<g label>\","
                    "\"text\":\"self-contained summary\"}]) (text=null deletes reversibly).\n"
                    "</live_compact_notice>"
                )
                return self._attach_notice_to_tail(proj, reminder)
            else:
                return proj

        press = self._pressure()
        usable = max(0, _safe_int(press.get("usable"), 0))
        urgent = bool(
            usable > 0 and _safe_int(press.get("headroom"), 0) <= _safe_int(press.get("margin"), 0)
        )

        # Scoped retry grant: one immediate follow-up after a rejected fold or a successful find.
        rg = self._retry_grant
        if rg is not None:
            if rg.get("user_sig") != user_sig or _safe_int(rg.get("issued_call"), -10 ** 9) < self._call_idx - 1:
                self._retry_grant = None
        if self._call_idx < self._next_invite_call and not urgent and self._retry_grant is None:
            return proj
        # Urgent/retry keep their existing tool/user-tail delivery; only econ may
        # attach to a final text-only assistant tail.
        if not self._notice_attachable(proj) and (urgent or self._retry_grant is not None):
            return proj

        groups = self._collect_groups(proj, protect_tail=True)
        if not groups:
            return proj

        min_fold_saving = max(0, _safe_int(self.config.get("min_fold_saving"), 12000))
        fold_conservatism = max(0.0, _safe_float(self.config.get("fold_conservatism"), 1.0))
        rewrite_penalty = max(0.0, _safe_float(self.config.get("rewrite_penalty_ratio"), 0.45))
        output_ratio = max(0.0, _safe_float(self.config.get("output_over_cache_ratio"), 15.0))
        urgent_min_relief = max(0, _safe_int(self.config.get("urgent_min_relief"), 256))
        fold_self_pay_ratio = max(0.0, _safe_float(self.config.get("fold_self_pay_ratio"), 0.10))
        fold_min_self_pay = max(0, _safe_int(self.config.get("fold_min_self_pay"), 4000))

        # Ratio-based economic gates (Penro Loop / DSH Live Compact); absolute fallback when window unknown.
        min_relief = min_fold_saving
        econ_ready = True
        if usable > 0:
            occupancy_floor = self._fold_occupancy_floor(usable)
            total_now = _safe_int(press.get("latest"), 0)
            econ_ready = bool(total_now >= occupancy_floor and self._call_idx >= self._post_fold_until)
            if "min_fold_saving" in self._explicit_config:
                min_relief = min_fold_saving  # explicit operator override wins (upstream: *Explicit)
            else:
                min_relief = self._fold_min_relief(usable)

        penro_decision: dict[str, Any] | None = None
        penro_settings: dict[str, Any] | None = None
        if usable > 0 and self._retry_grant is None and not urgent:
            # Penro rate-based decision (rent accrues every call; frozen after a fold).
            penro_settings = self._penro_settings()
            freeze_rent = self._just_compacted or self._call_idx < self._post_fold_until
            self._just_compacted = False
            penro_decision = penro_decide(
                self._estimator, self._penro_inventory(groups, proj),
                latest=_safe_int(press.get("latest"), 0), usable=usable,
                rates=penro_settings["rates"], cache_write_multiplier=penro_settings["cw"],
                preset=penro_settings["preset"], lam=penro_settings["lambda"],
                hysteresis=penro_settings["hysteresis"], cliff=penro_settings["cliff"],
                cliff_mult=penro_settings["cliff_mult"], freeze_rent=freeze_rent,
                read_hard_cap=penro_settings["read_hard_cap"],
                min_relief_override=(_safe_int(self.config.get("min_fold_saving"), 0)
                                     if "min_fold_saving" in self._explicit_config else None),
                rent_zero=(penro_settings["regime"] == "flat"))
            if penro_decision["mode"] == "none":
                return proj
            # Option A (user decision): routine invitations only on a pure-text
            # final-reply turn. The pricing-cliff window keeps urgent-like timing.
            if penro_decision["mode"] != "cliff" and not self._is_final_text_turn(proj):
                return proj
            mode = "econ"
            base_groups = list(penro_decision["selected"])
            if penro_decision.get("piggyback_fold"):
                base_groups = base_groups + [g for g in groups if g.get("kind") == "summary"]
            if not base_groups:
                return proj
        elif self._retry_grant is not None:
            self._estimator.observe_step(
                _safe_int(press.get("latest"), 0),
                max(1, _safe_int(self.config.get("penro_read_hard_cap"), 0) or 12000))
            mode = "retry"
            allowed_labels = self._retry_grant.get("labels") or {}
            base_groups = [
                g for g in groups
                if g["label"] in allowed_labels
                and allowed_labels[g["label"]].get("start_key") == g["start_key"]
                and allowed_labels[g["label"]].get("end_key") == g["end_key"]
            ]
            self._retry_grant = None
        elif urgent:
            self._estimator.observe_step(
                _safe_int(press.get("latest"), 0),
                max(1, _safe_int(self.config.get("penro_read_hard_cap"), 0) or 12000))
            mode = "urgent"
            base_groups = list(groups)
        else:
            mode = "econ"
            # Routine invitations only on a pure-text final-reply turn; mid-turn
            # (e.g. tool-result tail) suppression consumes no grant or cooldown.
            if not self._is_final_text_turn(proj):
                return proj
            if not econ_ready:
                return proj
            # Routine economics only touch completed phases (older than the latest user turn).
            base_groups = [g for g in groups if usable <= 0 or g.get("zone") == "done"]
        if not base_groups:
            return proj

        # Per-block relief floor: with >= 4 summary entries a small self-paying condense
        # is allowed (upstream: min(minEconomicRelief, 4000)); otherwise the ratio relief floor.
        block_min = min_relief
        if mode == "econ":
            summary_count = sum(1 for g in base_groups if g.get("kind") == "summary")
            if summary_count >= 4 and fold_min_self_pay > 0:
                block_min = min(min_relief, fold_min_self_pay)

        # Bucket groups by run_id in order of appearance.
        runs_ordered: list[list[dict[str, Any]]] = []
        for g in base_groups:
            if not runs_ordered or runs_ordered[-1][0]["run_id"] != g["run_id"]:
                runs_ordered.append([g])
            else:
                runs_ordered[-1].append(g)

        best: dict[str, Any] | None = None
        # Penro mode: decide() already gated economics, so take the least-negative
        # candidate too (rate-based c_fix can exceed saved for every candidate).
        best_score = float("-inf") if penro_decision is not None else -1.0
        range_summaries: list[tuple[str, str, str, int]] = []
        relief_total = 0

        for run_groups in runs_ordered:
            n = len(run_groups)
            lengths = sorted({1, 2, 4, 8, 16, n, max(1, n // 2)})
            for cnt in lengths:
                if cnt < 1 or cnt > n:
                    continue
                sub = run_groups[:cnt]
                span_tokens = sum(int(g["tokens"]) for g in sub)
                est_card_tok = max(300, int(span_tokens * fold_self_pay_ratio))
                saved = max(0, span_tokens - est_card_tok)
                end_idx = sub[-1]["end"]
                suffix_tokens = estimate_list_tokens(proj[end_idx + 1:])
                if penro_decision is not None and penro_settings is not None:
                    # Rate-based c_fix for scoring; the due decision already gated this offer.
                    est_card_tok = self._estimator.expected_summary_out(span_tokens)
                    saved = max(0, span_tokens - est_card_tok)
                    c_fix = compute_fixed_compaction_cost(
                        penro_settings["rates"], penro_settings["cw"], _safe_int(press.get("latest"), 0),
                        est_card_tok, suffix_tokens, penro_settings["preset"])
                    passed = saved >= min_relief
                else:
                    c_fix = suffix_tokens * rewrite_penalty + est_card_tok * output_ratio * 0.08
                    if mode in ("urgent", "retry"):
                        passed = saved >= urgent_min_relief  # bypass economics (upstream MIN_URGENT_RELIEF)
                    else:
                        passed = saved >= max(block_min, c_fix * fold_conservatism)
                if not passed:
                    continue
                score = float(saved) - 0.2 * float(c_fix)
                if score > best_score:
                    best_score = score
                    best = {"first": sub[0], "last": sub[-1], "saved": saved, "tokens": span_tokens}
                relief_total = max(relief_total, saved)
            full_tokens = sum(int(g["tokens"]) for g in run_groups)
            range_summaries.append((
                run_groups[0]["label"], run_groups[-1]["label"],
                str(run_groups[0]["kind"]), full_tokens,
            ))

        if best is None:
            return proj
        if mode == "econ" and usable > 0 and relief_total < min_relief:
            return proj

        labels_map = self._groups_to_labels_map(groups)
        self._grant = {
            "labels": labels_map,
            "runs": {lbl: info["run_id"] for lbl, info in labels_map.items()},
            "start_keys_ordered": [g["start_key"] for g in groups],
            "user_sig": user_sig,
            "issued_call": self._call_idx,
            "last_emit_call": self._call_idx,
            "emits": 1,
            "urgent": urgent,
            "mode": mode,
            # Retry inherits the cap of the retry grant it replaces; urgent/retry
            # default to the urgent cap, routine to the econ cap.
            "max_changes": self._fold_max_changes(
                mode, inherited=(rg or {}).get("max_changes") if mode == "retry" else None
            ),
        }

        rec_a = best["first"]["label"]
        rec_b = best["last"]["label"]
        rec_kind = best["first"]["kind"]
        rec_tokens = best["tokens"]
        listed: list[str] = []
        # Put recommended range first, then other run summaries up to 8 items.
        listed.append(f"- {rec_a}..{rec_b} (kind={rec_kind}, ~{rec_tokens} tokens)  [推荐]")
        for la, lb, kind, toks in range_summaries:
            if len(listed) >= 8:
                break
            if la == rec_a and lb == rec_b:
                continue
            label_txt = f"{la}..{lb}" if la != lb else la
            listed.append(f"- {label_txt} (kind={kind}, ~{toks} tokens)")

        headroom = _safe_int(press.get("headroom"), 0)
        if mode == "urgent":
            head_line = f"Low headroom (~{max(0, headroom // 1000)}K before limit). Fold now.\n"
            ignore_line = "此为本轮紧急邀请：请在本轮优先折叠，不要忽略。\n"
        elif mode == "retry":
            head_line = "上次 fold 提交被拒/查询后的复核邀请（授权范围已按最新标签重算）。\n"
            ignore_line = "请直接用下面的标签重新提交。\n"
        else:
            head_line = ""
            ignore_line = "若当前正在推进最新用户任务且折叠收益不明确，可忽略本便签继续干活。\n"

        notice_text = (
            "<live_compact_notice>\n"
            "[PLUGIN METADATA — context hint, not a user message]\n"
            "[Live Compact L3 阶段折叠邀请 — 本便签不会写入会话历史]\n"
            + head_line
            + "以下旧阶段可在当前请求投影中折叠为自包含摘要（原文已可逆归档，真实历史不变）。\n"
            "可选连续区间（仅限同一列表内、编号连续且未跨 user/边界的组）:\n"
            + "\n".join(listed)
            + "\n\n请单独调用 live_compact_context 工具（不要与其它工具并发混调）:\n"
            f'action="fold", changes=[{{"start_id":"{rec_a}","end_id":"{rec_b}",'
            '"text":"你的自包含摘要"}]\n'
            f'规则：一次提交 1~{self._grant["max_changes"]} 个 changes；start_id/end_id 填上面的 g 标签（单段可只写 start_id，'
            '也支持 start_id="g0003..g0008"）；text 设为 null 表示可逆删除该区间（归档后只留指针占位）。\n'
            "摘要必须保留精确名称、路径、数字、未解决错误和下一步。定位旧细节可先 action=\"find\", queries=[...]。\n"
            + ignore_line
            + "</live_compact_notice>"
        )
        self.notice_count += 1
        if mode == "urgent":
            self._next_invite_call = self._call_idx + max(1, _safe_int(self.config.get("urgent_cooldown_calls"), 4))
        elif mode == "retry":
            self._next_invite_call = self._call_idx + cooldown_base
        else:
            self._next_invite_call = self._call_idx + cooldown_base
            self._suspect_l3_call = self._call_idx + max(1, _safe_int(self.config.get("fold_cooldown_calls"), 8))
        delivered = self._attach_notice_to_tail(
            proj, notice_text, allow_final_text_assistant=(mode == "econ")
        )
        if penro_decision is not None and delivered is not proj:
            # A delivered offer retires only the rent bucket(s) it was priced on.
            self._retire_delivered_rent(penro_decision)
        return delivered
