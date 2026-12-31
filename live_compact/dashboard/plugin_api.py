"""Hermes Dashboard backend API for the Live Compact context engine.

Mounted by Hermes Web Server at ``/api/plugins/live_compact/`` from
``dashboard/manifest.json``. Communicates with the running engine process via
files in ``<shadow_root>/<safe_session_id>/``:

- Engine  -> Panel: ``panel-status.json`` (throttled snapshot)
- Panel   -> Engine: ``panel-overrides.json`` (hot-reloaded by mtime)

Design rules:
- Pure business functions (``_get_status_payload``, ``_apply_control``, ...) are
  separated from thin FastAPI handlers so they can be unit-tested without FastAPI.
- Never crash with HTTP 500: operational failures return ``{"ok": False, "error": ...}``
  (or 400/404 ``HTTPException`` for bad parameters / missing archives).
"""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Optional FastAPI / PyYAML imports (degrade gracefully in offline test hosts)
# ---------------------------------------------------------------------------
try:  # pragma: no cover - exercised in real Hermes Dashboard
    from fastapi import APIRouter, Body, HTTPException, Query  # type: ignore
    HAS_FASTAPI = True
except Exception:  # pragma: no cover - exercised in offline unit tests
    HAS_FASTAPI = False

    class HTTPException(Exception):  # type: ignore[no-redef]
        """Fallback stand-in matching fastapi.HTTPException attributes."""

        def __init__(self, status_code: int, detail: Any = None, headers: Any = None) -> None:
            super().__init__(str(detail))
            self.status_code = int(status_code)
            self.detail = detail
            self.headers = headers

    class APIRouter:  # type: ignore[no-redef]
        """Minimal decorator-compatible router when FastAPI is not installed."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.routes: list[dict[str, Any]] = []

        def _register(self, method: str, path: str, **opts: Any):
            def decorator(fn):
                self.routes.append({"method": method, "path": path, "endpoint": fn, **opts})
                return fn

            return decorator

        def get(self, path: str, **opts: Any):
            return self._register("GET", path, **opts)

        def post(self, path: str, **opts: Any):
            return self._register("POST", path, **opts)

        def put(self, path: str, **opts: Any):
            return self._register("PUT", path, **opts)

        def delete(self, path: str, **opts: Any):
            return self._register("DELETE", path, **opts)

    def Body(default: Any = None, *args: Any, **kwargs: Any) -> Any:  # type: ignore[misc]
        return default

    def Query(default: Any = None, *args: Any, **kwargs: Any) -> Any:  # type: ignore[misc]
        return default

try:
    import yaml  # type: ignore
    HAS_YAML = True
except Exception:
    yaml = None  # type: ignore[assignment]
    HAS_YAML = False

# ---------------------------------------------------------------------------
# Locate engine package (<plugin_root> = parent of dashboard/) and import siblings
# hermetically from exact file paths (never accidentally import a foreign "engine").
# ---------------------------------------------------------------------------
_PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(_PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_ROOT))


def _exec_sibling_module(alias: str, filename: str, extra_modules: dict[str, Any] | None = None):
    spec = importlib.util.spec_from_file_location(alias, str(_PLUGIN_ROOT / filename))
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot create import spec for {filename}")
    mod = importlib.util.module_from_spec(spec)
    saved: dict[str, Any] = {}
    injected = dict(extra_modules or {})
    try:
        for key, val in injected.items():
            if key in sys.modules:
                saved[key] = sys.modules[key]
            sys.modules[key] = val
        spec.loader.exec_module(mod)
        return mod
    finally:
        for key in injected:
            if key in saved:
                sys.modules[key] = saved[key]
            else:
                sys.modules.pop(key, None)


_archive_mod = _exec_sibling_module("_lc_panel_archive", "archive.py")
ArchiveStore = _archive_mod.ArchiveStore
paginate_text = _archive_mod.paginate_text
parse_target_selector = _archive_mod.parse_target_selector
safe_segment = _archive_mod.safe_segment

_cards_mod = _exec_sibling_module("_lc_panel_cards", "cards.py")
_estimate_tokens = _cards_mod.estimate_tokens

try:
    _engine_mod = _exec_sibling_module(
        "_lc_panel_engine",
        "engine.py",
        extra_modules={"archive": _archive_mod, "cards": _cards_mod},
    )
    DEFAULTS: dict[str, Any] = copy.deepcopy(_engine_mod.DEFAULTS)
except Exception:
    # Last-resort static mirror so the panel can still render settings if engine import fails.
    DEFAULTS = {
        "enabled": True,
        "engine_mode": 'cloud',
        "ingress_offload": True,
        "ingress_preview_tokens": 650,
        "ingress_large_chars": 200000,
        "ingress_min_tokens": 0,
        "read_tools": ['read', 'read_file', 'view', 'fs_read'],
        "exclude_tools": ['live_compact_context', 'edit', 'write', 'todo_write'],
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
        "usable_window_cap": 0,
        "stage_fold": True,
        "fold_conservatism": 1.0,
        "penro_preset": "latest",
        "active_work_hysteresis": 2.0,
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
        "l2_start_ratio": 0.3,
        "l2_start_ratio_cap": 0.55,
        "l2_start_floor": 48000,
        "fold_occupancy_floor": 16000,
        "fold_occupancy_ratio": 0.08,
        "fold_occupancy_cap": 96000,
        "fold_relief_ratio": 0.04,
        "fold_relief_cap_ratio": 0.2,
        "fold_relief_min": 12000,
        "fold_relief_max": 32000,
        "fold_self_pay_ratio": 0.1,
        "fold_min_self_pay": 4000,
        "fold_retry": True,
        "urgent_cooldown_calls": 4,
        "post_fold_gap_calls": 8,
        "fold_max_chars": 32000,
        "threshold_percent": 0.8,
        "threshold_tokens": 0,
        "context_length_default": 200000,
        "shadow_dir": '',
        "shadow_max_mb": 256,
        "restore_raw_for_official": True,
        "output_reserve_tokens": 0,
        "max_changes_econ": 4,
        "max_changes_urgent": 8,
        "billing_mode": 'metered',
        "local_power_kw": 0.6,
        "local_kwh_price_usd": 0.085,
        "local_depreciation_usd_per_hour": 0.56,
        "local_prefill_tok_s": 2000,
        "local_decode_tok_s": 80,
        "cache_read_speed_ratio": 10.0,
        "cache_write_multiplier": 1.0,
        "penro_preset": 'latest',
        "active_work_hysteresis": 2.0,
        "price_overrides": {},
    }

router = APIRouter()

# ---------------------------------------------------------------------------
# Constants & low-level helpers
# ---------------------------------------------------------------------------
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
_ALLOWED_PREFIXES = ("cut", "fold", "official")
_SUPPORTED_ACTIONS = {
    "freeze", "unfreeze", "disable", "enable", "force_fold_invite", "reset_overrides",
    "clear_cards", "reset_counters",
}
_NO_SESSION_MSG = "会话尚未产生归档目录，请先发送一条消息后再试"
_BOOL_TRUE = {"1", "true", "yes", "on", "y", "t", "是", "开启"}
_BOOL_FALSE = {"0", "false", "no", "off", "n", "f", "否", "关闭"}


def _coerce_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    s = str(value).strip().lower()
    if s in _BOOL_TRUE:
        return True
    if s in _BOOL_FALSE:
        return False
    return default


def _coerce_value(key: str, value: Any, defaults: dict[str, Any] | None = None) -> Any:
    """Strictly coerce ``value`` to the type of ``defaults[key]``."""
    defaults = DEFAULTS if defaults is None else defaults
    proto = defaults[key]
    if isinstance(proto, bool):
        return _coerce_bool(value, proto)
    if isinstance(proto, int):
        try:
            if isinstance(value, str):
                return int(float(value.strip()))
            if isinstance(value, bool):
                return int(value)
            return int(value)
        except (TypeError, ValueError):
            return proto
    if isinstance(proto, float):
        try:
            return float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return proto
    if isinstance(proto, list):
        if isinstance(value, (list, tuple, set)):
            return [str(x).strip() for x in value if str(x).strip()]
        if isinstance(value, str):
            parts = value.replace("\n", ",").split(",")
            return [p.strip() for p in parts if p.strip()]
        return copy.deepcopy(proto)
    if isinstance(proto, dict):
        if isinstance(value, dict):
            return copy.deepcopy(value)
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                pass
        return copy.deepcopy(proto)
    # str (or unknown scalar)
    if value is None:
        return ""
    return str(value)


def _filter_settings(raw: Any) -> tuple[dict[str, Any], list[str]]:
    """Keep only ``DEFAULTS`` keys and coerce values. Returns (cleaned, ignored_keys)."""
    if not isinstance(raw, dict):
        return {}, []
    cleaned: dict[str, Any] = {}
    ignored: list[str] = []
    for k, v in raw.items():
        if k in DEFAULTS and v is not None:
            cleaned[k] = _coerce_value(k, v)
        elif k not in ("session_id", "persist", "enable_in_plugins", "settings", "action"):
            ignored.append(str(k))
    return cleaned, ignored


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _read_json(path: Path) -> Any:
    try:
        raw = path.read_bytes()
        if not raw.strip():
            return None
        return json.loads(raw.decode("utf-8-sig", errors="replace"))
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Minimal fallback YAML reader/writer (used only when PyYAML is unavailable)
# ---------------------------------------------------------------------------
def _strip_yaml_comment(line: str) -> str:
    in_s = in_d = False
    for i, ch in enumerate(line):
        if ch == "'" and not in_d:
            in_s = not in_s
        elif ch == '"' and not in_s and (i == 0 or line[i - 1] != "\\"):
            in_d = not in_d
        elif ch == "#" and not in_s and not in_d and (i == 0 or line[i - 1] in " \t"):
            return line[:i].rstrip()
    return line.rstrip()


def _parse_yaml_scalar(token: str) -> Any:
    s = token.strip()
    if not s:
        return None
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        return s[1:-1]
    low = s.lower()
    if low in ("null", "~"):
        return None
    if low == "true":
        return True
    if low == "false":
        return False
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [_parse_yaml_scalar(part) for part in inner.split(",")]
    if s.startswith("{") and s.endswith("}"):
        try:
            return json.loads(s)
        except Exception:
            out: dict[str, Any] = {}
            for part in s[1:-1].split(","):
                if ":" in part:
                    k, v = part.split(":", 1)
                    out[k.strip().strip("'\"")] = _parse_yaml_scalar(v)
            return out
    try:
        if re.fullmatch(r"[-+]?\d+", s):
            return int(s)
        if re.fullmatch(r"[-+]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?", s) and "." in s or "e" in low:
            return float(s)
    except ValueError:
        pass
    return s


def _minimal_yaml_load(text: str) -> dict[str, Any]:
    """Small block-mapping + list parser for standard Hermes config.yaml files."""
    raw_lines = text.replace("\r\n", "\n").split("\n")
    items: list[tuple[int, str]] = []
    for raw in raw_lines:
        if not raw.strip() or raw.lstrip().startswith("#") or raw.strip() == "---":
            continue
        clean = _strip_yaml_comment(raw)
        if not clean.strip():
            continue
        indent = len(clean) - len(clean.lstrip(" "))
        items.append((indent, clean.strip()))

    root: dict[str, Any] = {}

    def parse_block(idx: int, indent: int, container: Any) -> int:
        while idx < len(items):
            ind, content = items[idx]
            if ind < indent:
                break
            if ind > indent:
                # Unexpected deeper line without parent key — skip defensively.
                idx += 1
                continue
            if content.startswith("- ") or content == "-":
                if not isinstance(container, list):
                    break
                val_token = content[2:].strip() if content.startswith("- ") else ""
                if not val_token:
                    # Nested block under list item (rare in Hermes config lists)
                    if idx + 1 < len(items) and items[idx + 1][0] > ind:
                        nxt_ind = items[idx + 1][0]
                        child: Any = [] if items[idx + 1][1].startswith("- ") else {}
                        idx = parse_block(idx + 1, nxt_ind, child)
                        container.append(child)
                        continue
                    container.append(None)
                    idx += 1
                    continue
                if ":" in val_token and not val_token.startswith(("'", '"', "{", "[")):
                    k_part, v_part = val_token.split(":", 1)
                    entry: dict[str, Any] = {k_part.strip(): _parse_yaml_scalar(v_part)}
                    idx += 1
                    if idx < len(items) and items[idx][0] > ind:
                        extra: dict[str, Any] = {}
                        idx = parse_block(idx, items[idx][0], extra)
                        entry.update(extra)
                    container.append(entry)
                    continue
                container.append(_parse_yaml_scalar(val_token))
                idx += 1
                continue

            if not isinstance(container, dict) or ":" not in content:
                break
            key_part, rest = content.split(":", 1)
            key = key_part.strip().strip("'\"")
            rest_s = rest.strip()
            if rest_s:
                container[key] = _parse_yaml_scalar(rest_s)
                idx += 1
            else:
                if idx + 1 < len(items) and items[idx + 1][0] > ind:
                    child_is_list = items[idx + 1][1].startswith("- ") or items[idx + 1][1] == "-"
                    child = [] if child_is_list else {}
                    container[key] = child
                    idx = parse_block(idx + 1, items[idx + 1][0], child)
                else:
                    container[key] = None
                    idx += 1
        return idx

    parse_block(0, items[0][0] if items else 0, root)
    return root


def _yaml_dump_scalar(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    s = str(value)
    if (
        s == ""
        or s != s.strip()
        or any(c in s for c in (":", "#", "'", '"', "\n", "{", "}", "[", "]", ",", "&", "*", "!", "|", ">", "%", "@", "`"))
        or s.lower() in ("true", "false", "null", "yes", "no", "on", "off", "~")
    ):
        return json.dumps(s, ensure_ascii=False)
    return s


def _yaml_dump_lines(obj: Any, indent: int = 0) -> list[str]:
    pad = " " * indent
    out: list[str] = []
    if isinstance(obj, dict):
        if not obj:
            return [f"{pad}{{}}"]
        for k, v in obj.items():
            ks = _yaml_dump_scalar(str(k))
            if isinstance(v, dict):
                if v:
                    out.append(f"{pad}{ks}:")
                    out.extend(_yaml_dump_lines(v, indent + 2))
                else:
                    out.append(f"{pad}{ks}: {{}}")
            elif isinstance(v, list):
                if v:
                    out.append(f"{pad}{ks}:")
                    for item in v:
                        if isinstance(item, (dict, list)):
                            sub = _yaml_dump_lines(item, indent + 4)
                            if sub:
                                first = sub[0].lstrip()
                                out.append(f"{pad}  - {first}")
                                out.extend(sub[1:])
                            else:
                                out.append(f"{pad}  - {{}}")
                        else:
                            out.append(f"{pad}  - {_yaml_dump_scalar(item)}")
                else:
                    out.append(f"{pad}{ks}: []")
            else:
                out.append(f"{pad}{ks}: {_yaml_dump_scalar(v)}")
    elif isinstance(obj, list):
        for item in obj:
            out.append(f"{pad}- {_yaml_dump_scalar(item)}")
    else:
        out.append(f"{pad}{_yaml_dump_scalar(obj)}")
    return out


def _minimal_yaml_dump(obj: Any) -> str:
    return "\n".join(_yaml_dump_lines(obj, 0)) + "\n"


# ---------------------------------------------------------------------------
# Hermes config & archive root resolution
# ---------------------------------------------------------------------------
def _hermes_home() -> Path:
    env_home = str(os.environ.get("HERMES_HOME") or "").strip()
    if env_home:
        return Path(env_home).expanduser()
    try:
        from hermes_constants import get_hermes_home  # type: ignore
        return Path(get_hermes_home()).expanduser()
    except Exception:
        return Path.home() / ".hermes"


def _load_hermes_config_with_meta() -> tuple[dict[str, Any], str]:
    """Return ``(config_dict, source)`` where source is hermes_cli|yaml|fallback|empty."""
    try:
        from hermes_cli.config import load_config  # type: ignore
        cfg = load_config()
        if isinstance(cfg, dict):
            return copy.deepcopy(cfg), "hermes_cli"
    except Exception:
        pass

    cfg_path = _hermes_home() / "config.yaml"
    if cfg_path.is_file():
        try:
            text = cfg_path.read_text(encoding="utf-8-sig")
            if HAS_YAML and yaml is not None:
                parsed = yaml.safe_load(text)
                if isinstance(parsed, dict):
                    return parsed, "yaml"
            else:
                parsed = _minimal_yaml_load(text)
                if isinstance(parsed, dict):
                    return parsed, "fallback_yaml"
        except Exception:
            pass
    return {}, "empty"


def _load_hermes_config() -> dict[str, Any]:
    return _load_hermes_config_with_meta()[0]


def _save_hermes_config(cfg: dict[str, Any], *, backup: bool = True) -> tuple[str, str]:
    """Persist config via ``hermes_cli.config.save_config`` or atomic YAML with backup.

    Returns ``(method, backup_path_str_or_empty)``.
    """
    hermes_home = _hermes_home()
    cfg_path = hermes_home / "config.yaml"
    backup_path = ""
    if backup and cfg_path.is_file():
        stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{uuid.uuid4().hex[:4]}"
        bak = cfg_path.parent / f"config.yaml.bak-live-compact-{stamp}"
        try:
            bak.write_bytes(cfg_path.read_bytes())
            backup_path = str(bak)
        except OSError:
            backup_path = ""

    try:
        from hermes_cli.config import save_config  # type: ignore
        if callable(save_config):
            try:
                save_config(cfg)
                return "hermes_cli", backup_path
            except Exception:
                pass
    except Exception:
        pass

    hermes_home.mkdir(parents=True, exist_ok=True)
    if HAS_YAML and yaml is not None:
        text = yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False, default_flow_style=False)
    else:
        text = _minimal_yaml_dump(cfg)
    tmp = cfg_path.parent / f".config.yaml.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, cfg_path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    return ("yaml" if HAS_YAML else "fallback_yaml"), backup_path


def _extract_lc_config(cfg: dict[str, Any]) -> dict[str, Any]:
    ctx = cfg.get("context")
    if isinstance(ctx, dict) and isinstance(ctx.get("live_compact"), dict):
        return dict(ctx["live_compact"])
    if isinstance(cfg.get("live_compact"), dict):
        return dict(cfg["live_compact"])
    return {}


def _resolve_archive_root(cfg: dict[str, Any] | None = None, profile: str = "") -> Path:
    """Priority: LC_SHADOW_DIR/LC_SHADOW_ROOT env -> shadow_dir in config -> $HERMES_HOME/compaction-spine/shadow.

    ``profile`` (when non-empty) only applies if the matching config provides it; session
    archive lookup falls back to root scan when needed.
    """
    env_dir = str(os.environ.get("LC_SHADOW_DIR") or os.environ.get("LC_SHADOW_ROOT") or "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    if cfg is None:
        cfg = _load_hermes_config()
    lc_cfg = _extract_lc_config(cfg)
    shadow = str(lc_cfg.get("shadow_dir") or lc_cfg.get("shadow_root") or "").strip()
    if shadow:
        return Path(shadow).expanduser()
    # Also honor explicit LC_* shadow_dir passed in overrides if panel runs standalone:
    return _hermes_home() / "compaction-spine" / "shadow"


def _plugins_info(cfg: dict[str, Any]) -> tuple[bool, bool]:
    plugins = cfg.get("plugins")
    if not isinstance(plugins, dict):
        return False, False
    enabled = plugins.get("enabled")
    disabled = plugins.get("disabled")
    en_list = [str(x) for x in enabled] if isinstance(enabled, list) else []
    dis_list = [str(x) for x in disabled] if isinstance(disabled, list) else []
    en = any(name in en_list for name in ("live_compact", "live-compact"))
    dis = any(name in dis_list for name in ("live_compact", "live-compact"))
    return en, dis


# ---------------------------------------------------------------------------
# Session directory discovery & override store helpers
# ---------------------------------------------------------------------------
def _session_dir_for(archive_root: Path, session_id: str, *, create: bool = False) -> Path:
    seg = safe_segment(session_id, "") if session_id else ""
    if not seg:
        raise HTTPException(status_code=400, detail="无效的 session_id")
    sdir = archive_root / seg
    # Defense in depth: never escape archive_root
    try:
        resolved_root = archive_root.resolve()
        resolved_dir = sdir.resolve()
        if resolved_dir.parent != resolved_root:
            raise HTTPException(status_code=400, detail="非法的 session_id 路径")
    except HTTPException:
        raise
    except Exception:
        pass
    if create:
        sdir.mkdir(parents=True, exist_ok=True)
    return sdir


def _as_count(value: Any) -> int:
    """Best-effort non-negative int for counter fields (``None``/bad types -> 0)."""
    try:
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, str) and not value.strip():
            return 0
        return max(0, int(float(value)))  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return 0


# Names that mark a shadow directory as a one-off / delegated run rather than
# the user's main (real) session: sub-agent / child / delegate probes, tmp
# scratch dirs, background workers. Such dirs are only ever *demoted* in
# auto-discovery (never hard-dropped), so a lone ephemeral dir still resolves.
_EPHEMERAL_NAME_RE = re.compile(
    r"(?:sub-?agent|delegate|delegated|one-?shot|ephemeral|scratch)"
    r"|(?:^|[-_])(?:child|tmp|temp|probe|background|worker)(?:$|[-_])",
    re.IGNORECASE,
)


def _looks_ephemeral_session(name: Any) -> bool:
    return bool(name) and bool(_EPHEMERAL_NAME_RE.search(str(name)))


def _state_counters(state_data: Any) -> dict[str, Any]:
    if isinstance(state_data, dict) and isinstance(state_data.get("counters"), dict):
        return state_data["counters"]
    return {}


def _candidate_is_substantive(
    ps_data: Any,
    state_data: Any,
    *,
    has_archives: bool,
) -> bool:
    """True when a candidate shows real engine activity, not a bare one-off write.

    A substantive candidate has saved archives, non-empty spans/tool-cards,
    any positive counter in ``state.json``, or any positive activity field
    (tokens / cuts / folds / notices / compression / spans) in
    ``panel-status.json``. A dir with only an empty panel-status / empty
    state / overrides file is thin and should not hijack auto-discovery.
    """
    if has_archives:
        return True
    if isinstance(state_data, dict) and state_data:
        if isinstance(state_data.get("spans"), list) and state_data["spans"]:
            return True
        if isinstance(state_data.get("tool_cards"), dict) and state_data["tool_cards"]:
            return True
        if any(_as_count(v) > 0 for v in _state_counters(state_data).values()):
            return True
        # Non-engine custom state content (not just empty engine scaffolding).
        if set(state_data) - {"version", "spans", "tool_cards", "counters"}:
            return True
    if isinstance(ps_data, dict) and ps_data:
        for field in (
            "l1_offloads", "l1_saved_tokens", "l2_cuts", "l2_saved_tokens",
            "l3_folds", "l3_saved_tokens", "notices_sent", "compression_count",
            "last_prompt_tokens", "last_completion_tokens", "last_total_tokens",
            "active_spans",
        ):
            if _as_count(ps_data.get(field)) > 0:
                return True
        if isinstance(ps_data.get("spans_preview"), list) and ps_data["spans_preview"]:
            return True
    return False


def _find_recent_session(archive_root: Path, *, include_overrides_only: bool = False) -> tuple[str, Path | None]:
    """Scan ``archive_root`` for the most recently active *real* session directory.

    Returns ``(session_id, session_dir)`` — ``("", None)`` if none found.

    Ranking (best first):
    1. Non-ephemeral directories before one-off/delegated ones (names such as
       ``subagent-*`` / ``child-*`` / ``tmp-*`` / ``probe-*``), so a just-run
       temporary or sub-agent session cannot hijack a no-``session_id`` lookup.
    2. Substantive directories (real activity in ``state.json`` /
       ``panel-status.json`` / saved archives) before thin bare-marker dirs.
    3. Recency, taken from ``panel-status.json``'s internal ``timestamp`` when
       present (immune to a later file touch / ``mtime`` bump on a stale
       snapshot), otherwise from the newest marker file's ``mtime``.

    Ephemeral / thin candidates are demoted, not excluded: if they are the
    only candidates they are still returned.
    """
    try:
        if not archive_root.is_dir():
            return "", None
        children = list(archive_root.iterdir())
    except OSError:
        return "", None

    best_key = ""
    best_dir: Path | None = None
    best_rank: tuple[int, int, float] | None = None
    for child in children:
        try:
            if not child.is_dir() or child.name.startswith("."):
                continue
        except OSError:
            continue
        ps = child / "panel-status.json"
        st = child / "state.json"
        ov = child / "panel-overrides.json"
        has_ps = ps.is_file()
        has_st = st.is_file()
        has_marker = has_ps or has_st or (include_overrides_only and ov.is_file())
        has_arch = False
        if not has_marker:
            # Also recognize directories containing saved span archives (e.g. from tests or older engines)
            try:
                has_arch = any(child.glob("cut-*.json")) or any(child.glob("fold-*.json")) or any(child.glob("official-*.json"))
            except OSError:
                has_arch = False
            if not has_arch:
                continue
        ps_data = _read_json(ps) if has_ps else None
        state_data = _read_json(st) if has_st else None

        # Recency: internal panel-status timestamp wins over file mtimes.
        recency: float | None = None
        if isinstance(ps_data, dict) and isinstance(ps_data.get("timestamp"), (int, float)) and not isinstance(ps_data.get("timestamp"), bool):
            recency = float(ps_data["timestamp"])
        if recency is None:
            recency = 0.0
            for fpath in (ps, st, ov if include_overrides_only else None):
                if fpath is not None:
                    try:
                        if fpath.is_file():
                            recency = max(recency, fpath.stat().st_mtime)
                    except OSError:
                        pass
            if recency <= 0:
                try:
                    recency = max(recency, child.stat().st_mtime)
                except OSError:
                    recency = 0.0

        ps_sid = str(ps_data.get("session_id") or "") if isinstance(ps_data, dict) else ""
        ephemeral = _looks_ephemeral_session(child.name) or _looks_ephemeral_session(ps_sid)
        substantive = _candidate_is_substantive(ps_data, state_data, has_archives=has_arch)
        rank = (0 if ephemeral else 1, 1 if substantive else 0, recency)
        if best_rank is None or rank > best_rank:
            best_rank = rank
            best_key = child.name
            best_dir = child
    return best_key, best_dir


def _resolve_session_target(
    archive_root: Path,
    session_id: str = "",
    *,
    require_existing_dir: bool = False,
    allow_recent_overrides_only: bool = False,
) -> tuple[str, Path | None, str]:
    """Resolve ``(active_session_id, session_dir_or_None, note)``."""
    sid = str(session_id or "").strip()
    if sid:
        sdir = _session_dir_for(archive_root, sid, create=False)
        exists = sdir.is_dir()
        note = "" if exists else "该会话目录尚不存在"
        return sdir.name, (sdir if exists else None), note

    rec_id, rec_dir = _find_recent_session(
        archive_root, include_overrides_only=allow_recent_overrides_only
    )
    if rec_id and rec_dir is not None:
        return rec_id, rec_dir, ""
    return "", None, "未找到最近活跃会话（尚无 panel-status.json 或 state.json）"


def _read_overrides_file(sdir: Path) -> dict[str, Any] | None:
    data = _read_json(sdir / "panel-overrides.json")
    return data if isinstance(data, dict) else None


def _default_overrides_doc() -> dict[str, Any]:
    return {
        "updated_at": time.time(),
        "overrides": {},
        "freeze": False,
        "force_fold_invite_at": None,
    }


def _load_overrides_for_update(sdir: Path) -> dict[str, Any]:
    doc = _read_overrides_file(sdir) or {}
    out = _default_overrides_doc()
    out.update(doc)
    if not isinstance(out.get("overrides"), dict):
        out["overrides"] = {}
    else:
        # Only retain keys engine understands
        out["overrides"] = {
            k: _coerce_value(k, v)
            for k, v in out["overrides"].items()
            if k in DEFAULTS
        }
    out["freeze"] = bool(out.get("freeze", False))
    out["updated_at"] = time.time()
    return out


def _write_overrides_file(sdir: Path, doc: dict[str, Any]) -> dict[str, Any]:
    doc["updated_at"] = time.time()
    _atomic_write_json(sdir / "panel-overrides.json", doc)
    return doc


# ---------------------------------------------------------------------------
# Pure business logic: status / control / config / archives / read
# ---------------------------------------------------------------------------
def _get_status_payload(session_id: str = "", profile: str = "") -> dict[str, Any]:
    try:
        cfg = _load_hermes_config()
        ctx = cfg.get("context") if isinstance(cfg.get("context"), dict) else {}
        config_engine = ctx.get("engine") if isinstance(ctx, dict) else None
        managed = str(config_engine or "") == "live_compact"
        archive_root = _resolve_archive_root(cfg, profile=profile)
        lc_cfg = _extract_lc_config(cfg)
        en_plugins, dis_plugins = _plugins_info(cfg)

        active_sid, sdir, resolve_note = _resolve_session_target(archive_root, session_id)
        session_fallback = False
        requested_sid = str(session_id or "").strip()
        # If caller passed a Hermes runtime/focused session id whose archive folder does not
        # exist, fall back to the most recently active engine session instead of an empty panel.
        if requested_sid and (sdir is None or not sdir.is_dir()):
            rec_id, rec_dir = _find_recent_session(archive_root, include_overrides_only=True)
            if rec_id and rec_dir is not None and rec_dir.is_dir():
                active_sid, sdir = rec_id, rec_dir
                session_fallback = True
                resolve_note = (
                    f"传入的 session_id={requested_sid!r} 无对应归档目录，"
                    f"已自动回退到最近活跃会话 {rec_id!r}"
                )
        # Fallback: if explicit session_id had no panel-status/state, still read its dir if it exists
        status_doc: dict[str, Any] | None = None
        overrides_doc: dict[str, Any] | None = None
        effective_dir: Path | None = sdir
        if sdir is not None:
            raw_status = _read_json(sdir / "panel-status.json")
            if isinstance(raw_status, dict):
                status_doc = raw_status
                if not active_sid and raw_status.get("session_id"):
                    active_sid = str(raw_status["session_id"])
            overrides_doc = _read_overrides_file(sdir)
        elif session_id and not session_fallback:
            # Session dir might exist without state markers
            try:
                explicit_dir = _session_dir_for(archive_root, session_id)
                if explicit_dir.is_dir():
                    effective_dir = explicit_dir
                    raw_status = _read_json(explicit_dir / "panel-status.json")
                    if isinstance(raw_status, dict):
                        status_doc = raw_status
                    overrides_doc = _read_overrides_file(explicit_dir)
                    active_sid = explicit_dir.name
            except Exception:
                pass

        eff_settings = copy.deepcopy(DEFAULTS)
        for k, v in lc_cfg.items():
            if k in DEFAULTS:
                eff_settings[k] = _coerce_value(k, v)
        if overrides_doc and isinstance(overrides_doc.get("overrides"), dict):
            for k, v in overrides_doc["overrides"].items():
                if k in DEFAULTS:
                    eff_settings[k] = _coerce_value(k, v)

        frozen = bool(overrides_doc.get("freeze")) if overrides_doc else False
        if status_doc is not None and "frozen" in status_doc and not overrides_doc:
            frozen = bool(status_doc.get("frozen"))

        config_only = {
            "engine_name": "live-compact",
            "managed": managed,
            "config_engine": config_engine or "compressor",
            "enabled": bool(eff_settings.get("enabled", True)),
            "frozen": frozen,
            "engine_mode": eff_settings.get("engine_mode", "cloud"),
            "enabled_in_plugins": en_plugins,
            "in_plugins_disabled": dis_plugins,
            "live_compact_config": lc_cfg,
            "effective_config": eff_settings,
            "hint": (
                "引擎尚未写入 panel-status.json。确认 context.engine = 'live_compact'，"
                "且若 Dashboard 路由未挂载需将 'live_compact' 加入 plugins.enabled、"
                "确保不在 plugins.disabled，然后重启 Gateway 并向会话发送一条消息。"
            ),
        }
        stats = None
        if status_doc is not None:
            # Counters are monotonic. ``state.json`` (counters.*) is written on
            # every engine pass, while ``panel-status.json`` is throttled, so a
            # panel snapshot can lag behind state.json — take the larger value
            # per counter instead of trusting the (possibly stale) snapshot.
            state_counters: dict[str, Any] = {}
            if effective_dir is not None:
                state_counters = _state_counters(_read_json(effective_dir / "state.json"))

            def _merged(ps_field: str, state_field: str) -> int:
                return max(_as_count(status_doc.get(ps_field)), _as_count(state_counters.get(state_field)))

            stats = {
                "l1": {
                    "offloads": _merged("l1_offloads", "offload_count"),
                    "saved_tokens": _merged("l1_saved_tokens", "offload_saved_tokens"),
                },
                "l2": {
                    "cuts": _merged("l2_cuts", "l2_cut_count"),
                    "saved_tokens": _merged("l2_saved_tokens", "l2_saved_tokens"),
                },
                "l3": {
                    "folds": _merged("l3_folds", "l3_fold_count"),
                    "saved_tokens": _merged("l3_saved_tokens", "l3_saved_tokens"),
                    "notices_sent": _merged("notices_sent", "notice_count"),
                },
                "l4": {
                    "compression_count": _merged("compression_count", "compression_count"),
                },
            }
            # Keep the embedded status snapshot consistent with stats.l4 (the
            # desktop panel reads status.compression_count first).
            if stats["l4"]["compression_count"] > _as_count(status_doc.get("compression_count")):
                status_doc = {**status_doc, "compression_count": stats["l4"]["compression_count"]}

        payload: dict[str, Any] = {
            "ok": True,
            "mounted": True,
            "managed": managed,
            "config_engine": config_engine or "compressor",
            "archive_root": str(archive_root),
            "active_session": active_sid or (str(status_doc.get("session_id")) if status_doc and status_doc.get("session_id") else ""),
            "session_id": active_sid,
            "status": status_doc,
            "overrides": overrides_doc,
            "enabled_in_plugins": en_plugins,
            "in_plugins_disabled": dis_plugins,
            "live_compact_config": lc_cfg,
            "defaults": copy.deepcopy(DEFAULTS),
            "config_only": None if status_doc is not None else config_only,
            "is_config_only": status_doc is None,
            "note": resolve_note if status_doc is None else "",
            "session_fallback": session_fallback,
        }
        if session_fallback:
            payload["requested_session_id"] = requested_sid
            payload["note"] = resolve_note
        # Expose a canonical session handle for subsequent /control, /config/session, /archives calls
        if status_doc and status_doc.get("session_id") and not session_fallback:
            payload["session_id"] = str(status_doc["session_id"])
        payload["session_key_dir"] = sdir.name if sdir is not None else ""
        # Convenient top-level mirrors for simple UI bindings
        base_view = status_doc if status_doc is not None else config_only
        for field in (
            "enabled", "frozen", "engine_mode", "model", "context_length",
            "threshold_tokens", "usage_percent", "last_prompt_tokens",
        ):
            if field in base_view:
                payload[field] = base_view[field]
        if stats is not None:
            payload["stats"] = stats
        return payload
    except HTTPException:
        raise
    except Exception as exc:
        return {"ok": False, "mounted": True, "error": str(exc), "defaults": copy.deepcopy(DEFAULTS)}


def _apply_control(
    action: str,
    session_id: str = "",
    *,
    persist: bool = False,
) -> dict[str, Any]:
    act = str(action or "").strip().lower()
    if act not in _SUPPORTED_ACTIONS:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的 action: {action!r}；支持 {sorted(_SUPPORTED_ACTIONS)}",
        )

    try:
        cfg = _load_hermes_config()
        archive_root = _resolve_archive_root(cfg)
        sid, sdir, note = _resolve_session_target(
            archive_root,
            session_id,
            allow_recent_overrides_only=True,
        )
        if sdir is None or not sdir.is_dir():
            if str(session_id or "").strip():
                rec_id, rec_dir = _find_recent_session(archive_root, include_overrides_only=True)
                if rec_id and rec_dir is not None and rec_dir.is_dir():
                    # Never write overrides to an arbitrary folder that has no engine state,
                    # and never silently mutate a different session when given a bad runtime id.
                    return {
                        "ok": False,
                        "code": "unknown_session_id",
                        "error": (
                            f"传入的 session_id={session_id!r} 无对应引擎会话目录，已拒绝写入（避免误控其他会话）"
                        ),
                        "requested_session_id": str(session_id),
                        "session_id": rec_id,
                        "active_session": rec_id,
                        "hint": (
                            "请使用 GET /status 返回的 active_session（或 status.session_id）重试；"
                            "不要直接传 Hermes 前端的 focusedSessionId runtime id"
                        ),
                    }
            return {
                "ok": False,
                "code": "no_session_archive",
                "error": _NO_SESSION_MSG,
                "session_id": session_id or sid or "",
                "hint": _NO_SESSION_MSG,
            }

        persisted_flag: bool | None = None
        extra_note = ""

        if act == "reset_overrides":
            doc = _default_overrides_doc()
            _write_overrides_file(sdir, doc)
            return {
                "ok": True,
                "action": act,
                "session_id": sdir.name,
                "overrides": doc,
                "note": "已重置会话级覆盖参数并解除 Freeze",
            }

        doc = _load_overrides_for_update(sdir)
        if act == "freeze":
            doc["freeze"] = True
        elif act == "unfreeze":
            doc["freeze"] = False
        elif act == "disable":
            doc["overrides"]["enabled"] = False
            if persist:
                persisted_flag = _persist_enabled_flag(False)
        elif act == "enable":
            doc["overrides"]["enabled"] = True
            if persist:
                persisted_flag = _persist_enabled_flag(True)
        elif act == "force_fold_invite":
            doc["force_fold_invite_at"] = time.time()
            # Also temporarily ensure stage_fold isn't explicitly turned off by a previous override
            extra_note = "已发出强制折叠邀请时间戳；引擎将在下一次 select_context 且满足经济/窗口条件时发送邀请"
        elif act in ("clear_cards", "reset_counters"):
            doc["clear_state_requested_at"] = time.time()
            extra_note = "已写入 clear_state_requested_at 标记（当前引擎版本会保留计数器，重启会话可完全清零）"

        _write_overrides_file(sdir, doc)
        result: dict[str, Any] = {
            "ok": True,
            "action": act,
            "session_id": sdir.name,
            "overrides": doc,
        }
        if persisted_flag is not None:
            result["persisted"] = persisted_flag
            if not persisted_flag:
                result["warning"] = "会话覆盖已生效，但写入 config.yaml 失败"
        if extra_note:
            result["note"] = extra_note
        return result
    except HTTPException:
        raise
    except Exception as exc:
        return {"ok": False, "error": str(exc), "action": act}


def _persist_enabled_flag(enabled: bool) -> bool:
    try:
        cfg = _load_hermes_config()
        ctx = cfg.get("context")
        if not isinstance(ctx, dict):
            ctx = {}
            cfg["context"] = ctx
        lc_sec = ctx.get("live_compact")
        if not isinstance(lc_sec, dict):
            lc_sec = {}
            ctx["live_compact"] = lc_sec
        lc_sec["enabled"] = bool(enabled)
        _save_hermes_config(cfg, backup=True)
        return True
    except Exception:
        return False


def _get_config_payload(session_id: str = "") -> dict[str, Any]:
    try:
        cfg = _load_hermes_config()
        archive_root = _resolve_archive_root(cfg)
        lc_cfg = _extract_lc_config(cfg)
        en_plugins, dis_plugins = _plugins_info(cfg)
        _, sdir, _ = _resolve_session_target(archive_root, session_id, allow_recent_overrides_only=True)
        overrides_doc = _read_overrides_file(sdir) if sdir is not None else None
        session_overrides = (
            overrides_doc.get("overrides")
            if isinstance(overrides_doc, dict) and isinstance(overrides_doc.get("overrides"), dict)
            else {}
        )
        merged = copy.deepcopy(DEFAULTS)
        for src in (lc_cfg, session_overrides):
            for k, v in src.items():
                if k in DEFAULTS:
                    merged[k] = _coerce_value(k, v)

        return {
            "ok": True,
            "defaults": copy.deepcopy(DEFAULTS),
            "live_compact_config": lc_cfg,
            "config": copy.deepcopy(lc_cfg),
            "settings": merged,
            "session_overrides": dict(session_overrides),
            "overrides": overrides_doc,
            "freeze": bool(overrides_doc.get("freeze")) if isinstance(overrides_doc, dict) else False,
            "session_id": sdir.name if sdir is not None else "",
            "enabled_in_plugins": en_plugins,
            "in_plugins_disabled": dis_plugins,
            "config_engine": (cfg.get("context") or {}).get("engine") if isinstance(cfg.get("context"), dict) else None,
            "config_path": str(_hermes_home() / "config.yaml"),
            "archive_root": str(archive_root),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc), "defaults": copy.deepcopy(DEFAULTS)}


def _extract_settings_and_flags(body: dict[str, Any]) -> tuple[dict[str, Any], Any]:
    enable_in_plugins = body.get("enable_in_plugins", None) if isinstance(body, dict) else None
    if isinstance(body, dict) and isinstance(body.get("settings"), dict):
        raw = dict(body["settings"])
    else:
        raw = {
            k: v
            for k, v in (body or {}).items()
            if k not in ("session_id", "persist", "enable_in_plugins", "action")
        }
    cleaned, _ = _filter_settings(raw)
    return cleaned, enable_in_plugins


def _save_persistent_config(body: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Body 必须是 JSON 对象")
    try:
        settings, enable_in_plugins = _extract_settings_and_flags(body)
        cfg = _load_hermes_config()
        ctx = cfg.get("context")
        if not isinstance(ctx, dict):
            ctx = {}
            cfg["context"] = ctx
        lc_sec = ctx.get("live_compact")
        if not isinstance(lc_sec, dict):
            lc_sec = {}
            ctx["live_compact"] = lc_sec
        for k, v in settings.items():
            lc_sec[k] = v

        plugins_changed = False
        if enable_in_plugins is not None:
            want = _coerce_bool(enable_in_plugins, True)
            plugins = cfg.get("plugins")
            if not isinstance(plugins, dict):
                plugins = {}
                cfg["plugins"] = plugins
            en_list = plugins.get("enabled")
            en_list = list(en_list) if isinstance(en_list, list) else []
            dis_list = plugins.get("disabled")
            dis_list = list(dis_list) if isinstance(dis_list, list) else []

            def _has_any(lst: list[Any]) -> bool:
                return any(str(x) in ("live_compact", "live-compact") for x in lst)

            if want:
                if "live_compact" not in en_list:
                    en_list.append("live_compact")
                dis_list = [x for x in dis_list if str(x) not in ("live_compact", "live-compact")]
            else:
                en_list = [x for x in en_list if str(x) != "live_compact"]
            plugins["enabled"] = en_list
            plugins["disabled"] = dis_list
            plugins_changed = True
            _ = _has_any  # keep helper local clarity

        _save_hermes_config(cfg, backup=True)
        en_plugins, dis_plugins = _plugins_info(cfg)
        note = "已写入 config.yaml（context.live_compact）；部分阈值会在引擎重载配置后或新会话生效"
        if plugins_changed:
            note += "；plugins.enabled/disabled 变更与 context.engine 变更需重启 Hermes Dashboard / Gateway 后完全生效"
        return {
            "ok": True,
            "saved": settings,
            "live_compact_config": dict(lc_sec),
            "enabled_in_plugins": en_plugins,
            "in_plugins_disabled": dis_plugins,
            "note": note,
        }
    except HTTPException:
        raise
    except Exception as exc:
        return {"ok": False, "error": str(exc), "saved": {}}


def _save_session_overrides(
    session_id: str = "",
    settings: dict[str, Any] | None = None,
    *,
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    try:
        raw_settings = settings
        if raw_settings is None and isinstance(body, dict):
            sid_from_body = str(body.get("session_id") or "").strip()
            if sid_from_body and not session_id:
                session_id = sid_from_body
            raw_settings, _ = _extract_settings_and_flags(body)
        cleaned, ignored = _filter_settings(raw_settings or {})
        # shadow_dir is global-level; warn if changed at session scope (engine supports it in config but store already bound)
        if "shadow_dir" in cleaned:
            ignored_note = "注意：会话已绑定的 ArchiveStore 不会因 shadow_dir 覆盖而迁移目录"
        else:
            ignored_note = ""

        cfg = _load_hermes_config()
        archive_root = _resolve_archive_root(cfg)
        sid, sdir, _ = _resolve_session_target(
            archive_root, session_id, allow_recent_overrides_only=True
        )
        if sdir is None or not sdir.is_dir():
            if str(session_id or "").strip():
                rec_id, rec_dir = _find_recent_session(archive_root, include_overrides_only=True)
                if rec_id and rec_dir is not None and rec_dir.is_dir():
                    return {
                        "ok": False,
                        "code": "unknown_session_id",
                        "error": (
                            f"传入的 session_id={session_id!r} 无对应引擎会话目录，已拒绝写入（避免误控其他会话）"
                        ),
                        "requested_session_id": str(session_id),
                        "session_id": rec_id,
                        "active_session": rec_id,
                        "hint": "请使用 GET /status 返回的 active_session（或 status.session_id）重试",
                    }
            return {
                "ok": False,
                "code": "no_session_archive",
                "error": _NO_SESSION_MSG,
                "session_id": session_id or "",
            }

        doc = _load_overrides_for_update(sdir)
        doc["overrides"].update(cleaned)
        _write_overrides_file(sdir, doc)
        out: dict[str, Any] = {
            "ok": True,
            "session_id": sdir.name,
            "applied": cleaned,
            "ignored_keys": ignored,
            "overrides": doc,
        }
        if ignored_note:
            out["note"] = ignored_note
        return out
    except HTTPException:
        raise
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _archives_payload(session_id: str = "", limit: int = 40) -> dict[str, Any]:
    try:
        lim = max(1, min(500, int(limit or 40)))
    except (TypeError, ValueError):
        lim = 40
    try:
        cfg = _load_hermes_config()
        archive_root = _resolve_archive_root(cfg)
        active_sid, sdir, _ = _resolve_session_target(archive_root, session_id)
        items: list[dict[str, Any]] = []
        spans_preview: list[dict[str, Any]] = []

        if sdir is not None and sdir.is_dir():
            ps = _read_json(sdir / "panel-status.json")
            if isinstance(ps, dict) and isinstance(ps.get("spans_preview"), list):
                spans_preview = [x for x in ps["spans_preview"] if isinstance(x, dict)]

            store = ArchiveStore(archive_root, sdir.name)
            # find_archives returns newest-first per prefix; merge and re-sort globally
            seen: set[tuple[str, str]] = set()
            for prefix in _ALLOWED_PREFIXES:
                try:
                    metas = store.find_archives(prefix, lim)
                except Exception:
                    metas = []
                for meta in metas:
                    if not isinstance(meta, dict):
                        continue
                    aid = str(meta.get("id") or "")
                    if not aid or (prefix, aid) in seen:
                        continue
                    seen.add((prefix, aid))
                    size = meta.get("bytes")
                    try:
                        size_i = int(size)
                    except (TypeError, ValueError):
                        size_i = 0
                    created = meta.get("createdAt")
                    if not isinstance(created, (int, float)):
                        # Fallback to meta file mtime
                        try:
                            created = (sdir / f"{prefix}-{aid}.json").stat().st_mtime
                        except OSError:
                            created = 0.0
                    created_f = float(created or 0.0)
                    first_line = str(meta.get("first_line") or meta.get("summary") or "")
                    tokens_est = int(size_i / 3) if size_i > 0 else 0
                    # Light preview without reading whole archive
                    if not first_line:
                        txt_path = sdir / f"{prefix}-{aid}.txt"
                        try:
                            with open(txt_path, "r", encoding="utf-8", errors="replace") as fh:
                                header = fh.readline()
                                line1 = fh.readline().strip()
                                if line1:
                                    first_line = line1[:120]
                                _ = header
                        except OSError:
                            pass
                    entry = {
                        "id": aid,
                        "prefix": prefix,
                        "kind": prefix,
                        "target": f"{prefix}:{aid}",
                        "bytes": size_i,
                        "size": size_i,
                        "size_bytes": size_i,
                        "createdAt": created_f,
                        "created_at": created_f,
                        "mtime": created_f,
                        "tokens_est": tokens_est,
                        "tokens": tokens_est,
                        "first_line": first_line,
                        "preview": first_line,
                        "summary": first_line,
                    }
                    items.append(entry)

            items.sort(key=lambda it: (float(it.get("createdAt") or 0.0), str(it.get("id"))), reverse=True)
            items = items[:lim]

        return {
            "ok": True,
            "session_id": active_sid or (sdir.name if sdir is not None else ""),
            "active_session": active_sid or (sdir.name if sdir is not None else ""),
            "count": len(items),
            "limit": lim,
            "items": items,
            "archives": items,
            "entries": items,
            "spans_preview": spans_preview,
        }
    except HTTPException:
        raise
    except Exception as exc:
        return {"ok": False, "error": str(exc), "items": [], "archives": [], "entries": []}


def _validate_read_target(raw_target: Any) -> tuple[str, str, str, int | None, int | None]:
    """Validate target strictly -> ``(base_target, prefix, item_id, line_a, line_b)``."""
    target = str(raw_target or "").strip()
    if not target:
        raise HTTPException(status_code=400, detail="target 不能为空")
    if len(target) > 300:
        raise HTTPException(status_code=400, detail="target 过长")
    if ".." in target or "/" in target or "\\" in target or "\x00" in target:
        raise HTTPException(status_code=400, detail="target 包含非法路径字符")

    base_target, line_a, line_b = parse_target_selector(target)
    # Reject malformed trailing selectors like '#foo' or '#Labc'
    if "#" in base_target:
        raise HTTPException(status_code=400, detail="target 锚点格式无效，仅支持 #L10-L20")

    if ":" not in base_target:
        raise HTTPException(
            status_code=400,
            detail="target 格式无效，应为 cut:<id> / fold:<id> / official:<id> / ingress:<tool_call_id>",
        )
    prefix, item_id = base_target.split(":", 1)
    if prefix not in (*_ALLOWED_PREFIXES, "ingress"):
        raise HTTPException(status_code=400, detail=f"不支持的归档类型: {prefix!r}")
    if not item_id or not _ID_RE.fullmatch(item_id):
        raise HTTPException(status_code=400, detail=f"非法的归档 ID: {item_id!r}")
    return base_target, prefix, item_id, line_a, line_b


def _read_archive_payload(
    target: str,
    offset: int = 1,
    limit: int = 120,
    query: str = "",
    session_id: str = "",
    column: int = 0,
) -> dict[str, Any]:
    base_target, prefix, item_id, line_a, line_b = _validate_read_target(target)
    try:
        off = max(1, int(offset or 1))
    except (TypeError, ValueError):
        off = 1
    try:
        lim = max(1, min(500, int(limit or 120)))
    except (TypeError, ValueError):
        lim = 120
    try:
        col = max(0, int(column or 0))
    except (TypeError, ValueError):
        col = 0

    cfg = _load_hermes_config()
    archive_root = _resolve_archive_root(cfg)
    active_sid, sdir, _ = _resolve_session_target(archive_root, session_id)

    # Build candidate session dirs: explicit/resolved session first; if not explicit and not found,
    # also allow searching sibling sessions ONLY when session_id was omitted and file is unambiguous.
    candidate_dirs: list[Path] = []
    if sdir is not None and sdir.is_dir():
        candidate_dirs.append(sdir)
    if not str(session_id or "").strip() and archive_root.is_dir():
        # Auto-discovery fallback: search all known session dirs (newest first) for this archive
        rec_id, rec_dir = _find_recent_session(archive_root)
        extras: list[tuple[float, Path]] = []
        try:
            for child in archive_root.iterdir():
                if child.is_dir() and not child.name.startswith(".") and (rec_dir is None or child != rec_dir):
                    try:
                        extras.append((child.stat().st_mtime, child))
                    except OSError:
                        continue
        except OSError:
            pass
        extras.sort(key=lambda x: x[0], reverse=True)
        for _, p in extras[:50]:
            if p not in candidate_dirs:
                candidate_dirs.append(p)

    text: str | None = None
    used_dir: Path | None = None
    source_note = ""

    for cand_sdir in candidate_dirs:
        store = ArchiveStore(archive_root, cand_sdir.name)
        if prefix in _ALLOWED_PREFIXES:
            t = store.read_text_archive(prefix, item_id)
            if t is not None:
                text = t
                used_dir = cand_sdir
                break
        else:
            # ingress:<tool_call_id>
            t = store.read_tool_raw(item_id)
            if t is not None:
                text = t
                used_dir = cand_sdir
                source_note = "L1 原始工具输出（raw archive，SHA-256 校验通过）"
                break
            # Fallback: ingress card preview if raw file was evicted
            card = store.load_ingress_card(item_id)
            if isinstance(card, dict):
                content = card.get("content")
                if isinstance(content, str) and content:
                    text = content
                    used_dir = cand_sdir
                    source_note = "原始 raw 文件不可用，回显 ingress 卡片中的 content 预览"
                    break
            # Also accept explicit raw-<digest> metadata lookup if tool_call_id wasn't a direct match
            raw_json = cand_sdir / f"raw-{item_id[:24]}.json"
            if raw_json.is_file() and item_id.startswith("raw-"):
                meta = _read_json(raw_json)
                if isinstance(meta, dict) and meta.get("toolCallId"):
                    t2 = store.read_tool_raw(str(meta["toolCallId"]))
                    if t2 is not None:
                        text = t2
                        used_dir = cand_sdir
                        source_note = "L1 原始工具输出"
                        break

    if text is None:
        raise HTTPException(
            status_code=404,
            detail=f"归档不存在或已被清理: {base_target} (session={session_id or active_sid or 'auto'})",
        )

    page = paginate_text(
        text,
        offset=off,
        limit=lim,
        query=(query or "") or None,
        line_a=line_a,
        line_b=line_b,
        column=col,
    )
    lines = page.get("lines") or []
    text_blob = "\n".join(str(x.get("text", "")) for x in lines)
    next_off = page.get("nextOffset")
    next_col = page.get("nextColumn")
    used_sid = used_dir.name if used_dir is not None else active_sid

    result = dict(page)
    result.update({
        "ok": True,
        "target": target,
        "base_target": base_target,
        "session_id": used_sid,
        "total_lines": page.get("totalLines", 0),
        "next_offset": next_off,
        "text": text_blob,
        "content": text_blob,
        "count": len(lines),
        "truncated": bool(next_off is not None or next_col is not None),
    })
    if next_col is not None:
        result["nextColumn"] = next_col
    if source_note:
        result["source_note"] = source_note
    return result


# ---------------------------------------------------------------------------
# FastAPI route handlers (thin wrappers)
# ---------------------------------------------------------------------------
@router.get("/status")
def get_status_route(
    session_id: str = Query(default="", description="会话 ID，留空自动选择最近活跃会话"),
    profile: str = Query(default="", description="可选 Hermes profile"),
) -> dict[str, Any]:
    try:
        return _get_status_payload(session_id=session_id or "", profile=profile or "")
    except HTTPException:
        raise
    except Exception as exc:
        return {"ok": False, "mounted": True, "error": str(exc)}


@router.post("/control")
def post_control_route(
    body: dict[str, Any] = Body(default=None),
    persist: bool = Query(default=False),
) -> dict[str, Any]:
    if body is None:
        body = {}
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Body 必须是 JSON 对象")
    action = str(body.get("action") or "").strip()
    if not action:
        raise HTTPException(status_code=400, detail="缺少 action 参数")
    session_id = str(body.get("session_id") or "")
    want_persist = bool(persist) or _coerce_bool(body.get("persist"), False)
    return _apply_control(action, session_id=session_id, persist=want_persist)


@router.get("/config")
def get_config_route(session_id: str = Query(default="")) -> dict[str, Any]:
    try:
        return _get_config_payload(session_id=session_id or "")
    except HTTPException:
        raise
    except Exception as exc:
        return {"ok": False, "error": str(exc), "defaults": copy.deepcopy(DEFAULTS)}


@router.post("/config")
def post_config_route(body: dict[str, Any] = Body(default=None)) -> dict[str, Any]:
    return _save_persistent_config(body or {})


@router.post("/config/session")
def post_config_session_route(
    body: dict[str, Any] = Body(default=None),
    session_id: str = Query(default=""),
) -> dict[str, Any]:
    if body is None:
        body = {}
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Body 必须是 JSON 对象")
    return _save_session_overrides(
        session_id=session_id or str(body.get("session_id") or ""),
        body=body,
    )


@router.get("/archives")
def get_archives_route(
    session_id: str = Query(default=""),
    limit: int = Query(default=40),
) -> dict[str, Any]:
    return _archives_payload(session_id=session_id or "", limit=limit)


@router.get("/read")
def get_read_route(
    target: str = Query(...),
    offset: int = Query(default=1),
    limit: int = Query(default=120),
    query: str = Query(default=""),
    session_id: str = Query(default=""),
    column: int = Query(default=0),
) -> dict[str, Any]:
    try:
        return _read_archive_payload(
            target=target,
            offset=offset,
            limit=limit,
            query=query or "",
            session_id=session_id or "",
            column=column,
        )
    except HTTPException:
        raise
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


__all__ = [
    "router",
    "DEFAULTS",
    "HAS_FASTAPI",
    "HTTPException",
    "_get_status_payload",
    "_apply_control",
    "_get_config_payload",
    "_save_persistent_config",
    "_save_session_overrides",
    "_archives_payload",
    "_read_archive_payload",
]
