"""Price / rate cards for Live Compact L3 economics (NEXT.md §3 P1-2).

Pure stdlib, no I/O. All rates are USD per 1M tokens, ordered
``[input, cache_read, output]``.

Catalog is a static snapshot (upstream DSH-live-compact 1.4.1
``penro-rates.js`` MODEL_CATALOG, snapshot 2026-12-30). Local models have
no published price, so they are priced from *time cost*: electricity plus
depreciation, converted through measured prefill/decode throughput.

``resolve_rate_card`` returns ``(rates, regime)`` where regime is one of
``"metered"`` (published price / fallback), ``"local"`` (time-cost card)
or ``"flat"`` (flat-rate / coding-plan reference card).
"""

from __future__ import annotations

import ipaddress
import json
from typing import Any
from urllib.parse import urlparse

__all__ = [
    "PRICE_CATALOG",
    "UNLISTED_CLOUD_RATES",
    "LOCAL_COMPUTE_RATES",
    "LOCAL_PROVIDERS",
    "local_rate_card",
    "resolve_rate_card",
    "catalog_rates",
    "pricing_cliff_tokens",
    "is_local_endpoint",
]

# USD per 1M tokens [input, cache_read, output]. Entries may carry an
# optional "pricing_cliff_tokens" (context length above which the vendor
# charges a different tier).
PRICE_CATALOG: dict[str, dict[str, Any]] = {
    "deepseek-flash": {"rates": [0.15, 0.003, 0.6]},
    "deepseek-v4-flash": {"rates": [0.15, 0.003, 0.6]},
    "deepseek-v4.1-flash": {"rates": [0.15, 0.003, 0.6]},
    "deepseek-v4-pro": {"rates": [0.66, 0.022, 1.98]},
    "gpt-6.3-astra": {"rates": [8, 0.4, 40]},
    "gpt-5.4": {"rates": [2.5, 0.25, 15], "pricing_cliff_tokens": 272000},
}

# Fallback for metered models with no catalog entry.
UNLISTED_CLOUD_RATES: list[float] = [1, 0.05, 5]

# Reference card for flat-rate / coding-plan billing. Marginal token price
# is nominally zero under a flat plan; this constant is kept only as the
# upstream reference shape (we do NOT stop L2/L3 folding for it).
LOCAL_COMPUTE_RATES: list[float] = [10, 1, 25]

# Providers that unambiguously serve locally-run models. Matching is
# case-insensitive; any provider name containing "local" also counts.
LOCAL_PROVIDERS: frozenset[str] = frozenset(
    {
        "local",
        "ollama",
        "vllm",
        "llama-cpp",
        "llamacpp",
        "llama_cpp",
        "lmstudio",
        "lm-studio",
        "localai",
        "text-generation-webui",
        "koboldcpp",
        "tabbyapi",
    }
)

# Defaults mirroring the matching keys in live_compact/engine.py DEFAULTS.
_LOCAL_DEFAULTS: dict[str, float] = {
    "local_power_kw": 0.6,
    "local_kwh_price_usd": 0.085,
    "local_depreciation_usd_per_hour": 0.56,
    "local_prefill_tok_s": 2000,
    "local_decode_tok_s": 80,
    "cache_read_speed_ratio": 10.0,
}

_LAN_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network(".".join(("192", "168", "0", "0")) + "/16"),
)


def _as_float(value: Any, name: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a number, got {value!r}") from exc


def local_rate_card(
    power_kw: float,
    kwh_price_usd: float,
    depreciation_usd_per_hour: float,
    prefill_tok_s: float,
    decode_tok_s: float,
    cache_read_speed_ratio: float = 10.0,
) -> list[float]:
    """Time-cost rate card for a locally-run model, USD per 1M tokens.

    ``c = (power_kw * kwh_price_usd + depreciation_usd_per_hour) / 3600``
    (USD per second of GPU time), then::

        r_in  = c * 1e6 / prefill_tok_s
        r_cr  = c * 1e6 / (cache_read_speed_ratio * prefill_tok_s)
        r_out = c * 1e6 / decode_tok_s

    Golden (NEXT.md §3): C_h = $0.6141/h, prefill 2000 tok/s, decode
    80 tok/s -> ``[0.0853, 0.00853, 2.13]``.
    """
    power = _as_float(power_kw, "power_kw")
    kwh_price = _as_float(kwh_price_usd, "kwh_price_usd")
    depreciation = _as_float(depreciation_usd_per_hour, "depreciation_usd_per_hour")
    prefill = _as_float(prefill_tok_s, "prefill_tok_s")
    decode = _as_float(decode_tok_s, "decode_tok_s")
    ratio = _as_float(cache_read_speed_ratio, "cache_read_speed_ratio")
    if power < 0 or kwh_price < 0 or depreciation < 0:
        raise ValueError("power_kw, kwh_price_usd and depreciation_usd_per_hour must be >= 0")
    if prefill <= 0 or decode <= 0:
        raise ValueError("prefill_tok_s and decode_tok_s must be > 0")
    if ratio <= 0:
        raise ValueError("cache_read_speed_ratio must be > 0")
    c = (power * kwh_price + depreciation) / 3600.0
    return [
        c * 1e6 / prefill,
        c * 1e6 / (ratio * prefill),
        c * 1e6 / decode,
    ]


def _catalog_entry(model: Any) -> dict[str, Any] | None:
    if not isinstance(model, str) or not model:
        return None
    entry = PRICE_CATALOG.get(model)
    if entry is not None:
        return entry
    return PRICE_CATALOG.get(model.lower())


def catalog_rates(model: Any) -> list[float] | None:
    """Catalog ``[input, cache_read, output]`` for *model*, or None."""
    entry = _catalog_entry(model)
    if entry is None:
        return None
    return list(entry["rates"])


def pricing_cliff_tokens(model: Any) -> int | None:
    """``pricing_cliff_tokens`` for *model* from the catalog, or None."""
    entry = _catalog_entry(model)
    if entry is None:
        return None
    cliff = entry.get("pricing_cliff_tokens")
    return int(cliff) if cliff is not None else None


def _coerce_rates(value: Any) -> list[float] | None:
    """Normalize a rates spec (sequence of 3, or dict) to a float list."""
    if isinstance(value, dict):
        if "rates" in value:
            value = value["rates"]
        elif all(k in value for k in ("input", "cache_read", "output")):
            value = [value["input"], value["cache_read"], value["output"]]
        else:
            return None
    if isinstance(value, (list, tuple)) and len(value) == 3:
        try:
            return [float(value[0]), float(value[1]), float(value[2])]
        except (TypeError, ValueError):
            return None
    return None


def _parse_overrides(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _host_is_local(host: str) -> bool:
    host = host.strip().lower().rstrip(".")
    if not host:
        return False
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if ip.is_loopback:
        return True
    return any(ip in net for net in _LAN_NETWORKS)


def is_local_endpoint(config: dict[str, Any] | None) -> bool:
    """True when *config*'s provider/base_url point at a local server."""
    if not isinstance(config, dict):
        return False
    provider = str(config.get("provider") or "").strip().lower()
    if provider and (provider in LOCAL_PROVIDERS or "local" in provider):
        return True
    base_url = str(config.get("base_url") or config.get("baseUrl") or "").strip()
    if not base_url:
        return False
    parsed = urlparse(base_url if "://" in base_url else f"//{base_url}")
    return bool(parsed.hostname) and _host_is_local(parsed.hostname)


def _classify_auto(model: Any, config: dict[str, Any] | None) -> str:
    if isinstance(model, str) and "local" in model.lower():
        return "local"
    if is_local_endpoint(config):
        return "local"
    return "metered"


def _local_card_from_config(config: dict[str, Any] | None) -> list[float]:
    cfg = config if isinstance(config, dict) else {}

    def _get(key: str) -> float:
        return _as_float(cfg.get(key, _LOCAL_DEFAULTS[key]), key)

    return local_rate_card(
        power_kw=_get("local_power_kw"),
        kwh_price_usd=_get("local_kwh_price_usd"),
        depreciation_usd_per_hour=_get("local_depreciation_usd_per_hour"),
        prefill_tok_s=_get("local_prefill_tok_s"),
        decode_tok_s=_get("local_decode_tok_s"),
        cache_read_speed_ratio=_get("cache_read_speed_ratio"),
    )


def resolve_rate_card(
    model: Any = None,
    billing_mode: Any = None,
    config: dict[str, Any] | None = None,
    explicit_rates: Any = None,
) -> tuple[list[float], str]:
    """Resolve ``(rates, regime)`` for *model* under *billing_mode*.

    Modes: ``metered`` (default; catalog, then ``price_overrides`` in
    *config*, then :data:`UNLISTED_CLOUD_RATES`), ``local`` (time-cost
    card from config), ``flat`` (:data:`LOCAL_COMPUTE_RATES`), and
    ``auto`` (local when the model name contains ``local``, the provider
    is a known local provider, or the base_url host is loopback/LAN;
    otherwise metered). Unknown/empty modes fall back to ``metered``;
    when *billing_mode* is None, ``config["billing_mode"]`` is consulted.

    *explicit_rates* (3-number sequence or rates dict) overrides the
    catalog/override/local-computed card but never ``flat``.
    """
    cfg = config if isinstance(config, dict) else {}
    if billing_mode is None:
        billing_mode = cfg.get("billing_mode")
    mode = str(billing_mode or "metered").strip().lower() or "metered"
    if mode not in ("metered", "local", "flat", "auto"):
        mode = "metered"

    if mode == "flat":
        return list(LOCAL_COMPUTE_RATES), "flat"

    regime = _classify_auto(model, cfg) if mode == "auto" else mode

    explicit = _coerce_rates(explicit_rates)
    if explicit is not None:
        return explicit, regime

    if regime == "local":
        return _local_card_from_config(cfg), "local"

    overrides = _parse_overrides(cfg.get("price_overrides"))
    if isinstance(model, str) and model:
        for key in (model, model.lower()):
            if key in overrides:
                coerced = _coerce_rates(overrides[key])
                if coerced is not None:
                    return coerced, "metered"
    rates = catalog_rates(model)
    if rates is not None:
        return rates, "metered"
    return list(UNLISTED_CLOUD_RATES), "metered"
