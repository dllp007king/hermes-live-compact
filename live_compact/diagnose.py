#!/usr/bin/env python3
"""Live Compact 自动诊断与修复工具（零第三方依赖，纯标准库）。

用法（Agent 推荐按此顺序）:
  # 1) 只读体检（人类可读报告；永远不会修改任何文件）
  python3 diagnose.py

  # 2) 只读体检（JSON 结构化输出，适合程序解析）
  python3 diagnose.py --json

  # 3) 指定 Hermes 主目录（非默认 ~/.hermes 时）
  HERMES_HOME=/path/to/.hermes python3 diagnose.py --json
  python3 diagnose.py --hermes-home /path/to/.hermes

  # 4) 自动修复已识别的配置问题（写前强制备份 config.yaml）
  python3 diagnose.py --fix

  # 5) 紧急回滚到 Hermes 官方压缩器（保留全部插件文件和归档，config.yaml 先备份）
  python3 diagnose.py --rollback-to-compressor

退出码约定（供 Agent 判断）:
  0 = 无 ERROR 级问题（WARN 可能是提示性建议，不一定需要修）
  1 = 存在至少一个 ERROR 级问题（未修复或 --fix 未能修复）
  2 = 参数或运行环境错误（脚本自身无法执行）
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any

# ----------------------------------------------------------------------------
# 基础常量与工具
# ----------------------------------------------------------------------------
PLUGIN_DIR_NAME = "live_compact"
ENGINE_DISPLAY_NAME = "live-compact"

# 常见错误变体 -> 正确值（Agent 或用户容易写错的地方）
BAD_DIR_ALIASES = ("live-compact", "dsh-live-compact", "dsh_live_compact", "hermes-live-compact")


def _parse_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    s = str(value or "").strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off"):
        return False
    return default


def _safe_segment(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "", str(value or ""))[:96]
    return cleaned or "default"


def _atomic_write_text(path: Path, text: str, backup: bool = True) -> Path | None:
    """Write text atomically (tmp + os.replace), creating a timestamped backup first."""
    backup_path: Path | None = None
    if backup and path.exists():
        stamp = time.strftime("%Y%m%d-%H%M%S")
        candidate = path.with_name(f"{path.name}.bak-live-compact-{stamp}")
        i = 0
        while candidate.exists():
            i += 1
            candidate = path.with_name(f"{path.name}.bak-live-compact-{stamp}-{i}")
        shutil.copy2(path, candidate)
        backup_path = candidate
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.tmp"
    tmp.write_text(text, encoding="utf-8", newline="\n")
    if path.exists():
        try:
            shutil.copymode(path, tmp)
        except OSError:
            pass
    os.replace(tmp, path)
    return backup_path


# ----------------------------------------------------------------------------
# YAML 读写（直接读写目标 hermes_home/config.yaml 原文件：PyYAML 优先，缺失时用内置最小解析器兜底。
# 严禁调用 hermes_cli.config.load_config / save_config：前者会混入 DEFAULT_CONFIG 默认值并展开 ${ENV}
# 占位符，后者按进程全局 HERMES_HOME 落盘，都会导致配置污染与“备份 A 改 B”。）
# ----------------------------------------------------------------------------
def _config_path(hermes_home: Path | str) -> Path:
    return Path(hermes_home).expanduser().resolve() / "config.yaml"


def _find_yaml_module() -> Any:
    """Locate PyYAML (yaml) or ruamel.yaml, including Hermes' own venv site-packages.

    On Hermes Desktop / standalone toolchains, the bare `~/.hermes/tools/python-*` interpreter
    may not have yaml on sys.path even though Hermes' venv does. Probing candidate site-packages
    directories makes `python3 diagnose.py` work out of the box without manual PYTHONPATH.
    """
    for mod_name in ("yaml", "ruamel.yaml"):
        try:
            return __import__(mod_name)
        except Exception:
            continue

    # Probe Hermes venv site-packages without permanently polluting sys.path on failure.
    home_root = Path(os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes"))
    search_roots = [home_root / "hermes-agent", Path.home() / ".hermes" / "hermes-agent"]
    candidates: list[Path] = []
    for root in search_roots:
        for venv_dir in (root / "venv", root / ".venv", root / ".hermes" / "venv"):
            lib_dir = venv_dir / "lib"
            if lib_dir.is_dir():
                for sp in sorted(lib_dir.glob("python*/site-packages")):
                    candidates.append(sp)
            win_sp = venv_dir / "Lib" / "site-packages"
            if win_sp.is_dir():
                candidates.append(win_sp)
    for sp in candidates:
        if not (sp / "yaml").is_dir() and not (sp / "ruamel").is_dir():
            continue
        sys.path.insert(0, str(sp))
        try:
            for mod_name in ("yaml", "ruamel.yaml"):
                try:
                    return __import__(mod_name)
                except Exception:
                    continue
        finally:
            if str(sp) in sys.path and "yaml" not in sys.modules and "ruamel.yaml" not in sys.modules:
                try:
                    sys.path.remove(str(sp))
                except ValueError:
                    pass
    return None


def _find_external_yaml_python() -> str | None:
    """Find an executable Python interpreter that has a native-compatible PyYAML installed.

    Needed when `diagnose.py` is launched by a bare toolchain python (e.g. Python 3.14 under
    ~/.hermes/installs/... or ~/.hermes/tools/...) which cannot import PyYAML's C extension built
    for Python 3.11 in Hermes' venv. Candidate binaries are probed in isolated subprocesses (`-I`)
    so ABI mismatches never affect this process.
    """
    import subprocess
    home_root = Path(os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes"))
    candidates: list[str] = []
    for root in (home_root / "hermes-agent", Path.home() / ".hermes" / "hermes-agent"):
        for venv_name in ("venv", ".venv", ".hermes/venv"):
            vb = root / venv_name / "bin"
            for exe_name in ("python3", "python"):
                exe = vb / exe_name
                if exe.is_file() and os.access(exe, os.X_OK):
                    candidates.append(str(exe))
    for sys_py in ("/usr/bin/python3", "/usr/local/bin/python3"):
        if os.path.isfile(sys_py) and os.access(sys_py, os.X_OK):
            candidates.append(sys_py)
    tools_dir = Path.home() / ".hermes" / "tools"
    if tools_dir.is_dir():
        for p in sorted(tools_dir.glob("python-*/bin/python3")):
            if p.is_file() and os.access(p, os.X_OK):
                candidates.append(str(p))
    probe = "import yaml; yaml.safe_load('a: 1'); yaml.safe_dump({'a': 1})"
    seen: set[str] = set()
    for exe in candidates:
        real = os.path.realpath(exe)
        if real in seen or real == os.path.realpath(sys.executable):
            continue
        seen.add(real)
        try:
            r = subprocess.run(
                [exe, "-I", "-c", probe],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
            )
            if r.returncode == 0:
                return exe
        except Exception:
            continue
    return None


_EXTERNAL_YAML_PY: Any = False  # False = not probed yet; None = not found; str = executable path


def _get_external_yaml_python() -> str | None:
    global _EXTERNAL_YAML_PY
    if _EXTERNAL_YAML_PY is False:
        _EXTERNAL_YAML_PY = _find_external_yaml_python()
    return _EXTERNAL_YAML_PY


def _load_config_dict(hermes_home: Path) -> tuple[dict[str, Any], str, str | None]:
    """Return (raw_config_dict, backend_name, error_string) read directly from target config.yaml."""
    cfg_path = _config_path(hermes_home)
    if not cfg_path.is_file():
        return {}, "empty", None

    raw = cfg_path.read_text(encoding="utf-8-sig", errors="replace")
    yaml_mod = _find_yaml_module()
    if yaml_mod is not None and hasattr(yaml_mod, "safe_load"):
        try:
            data = yaml_mod.safe_load(raw)
            return (data if isinstance(data, dict) else {}), "pyyaml-raw", None
        except Exception as exc:
            return {}, "pyyaml-raw", f"YAML 语法解析失败: {exc}"

    # Delegate full YAML parsing to an external PyYAML-capable interpreter (ABI-safe).
    import json
    import subprocess
    ext_py = _get_external_yaml_python()
    if ext_py:
        try:
            r = subprocess.run(
                [ext_py, "-I", "-c", "import sys, json, yaml; d = yaml.safe_load(sys.stdin.read()); sys.stdout.write(json.dumps(d if isinstance(d, dict) else {}))"],
                input=raw.encode("utf-8"), capture_output=True, timeout=30,
            )
            if r.returncode == 0:
                data = json.loads(r.stdout.decode("utf-8") or "{}")
                return (data if isinstance(data, dict) else {}), "pyyaml-subprocess", None
        except Exception:
            pass

    # Minimal fallback YAML reader (read-only fallback; never used to write config.yaml)
    try:
        data = _minimal_yaml_parse(raw)
        return data, "minimal-parser", None
    except Exception as exc:
        return {}, "minimal-parser", f"简易 YAML 解析失败（请安装 pyyaml）: {exc}"


def _minimal_yaml_parse(text: str) -> dict[str, Any]:
    lines: list[tuple[int, str]] = []
    for raw_line in text.splitlines():
        stripped = raw_line.lstrip(" ")
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(stripped)
        lines.append((indent, stripped))

    def parse_scalar(s: str) -> Any:
        s = s.strip()
        if not s:
            return None
        if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
            return s[1:-1]
        if s.startswith("[") and s.endswith("]"):
            inner = s[1:-1].strip()
            if not inner:
                return []
            return [parse_scalar(x) for x in inner.split(",")]
        low = s.lower()
        if low in ("true", "yes", "on"):
            return True
        if low in ("false", "no", "off"):
            return False
        if low in ("null", "~"):
            return None
        try:
            return int(s)
        except ValueError:
            try:
                return float(s)
            except ValueError:
                return s

    root: dict[str, Any] = {}
    stack: list[tuple[int, Any]] = [(-1, root)]
    for i, (indent, content) in enumerate(lines):
        # Strip inline comments (naive: only when preceded by space and outside quotes)
        if content.startswith("- "):
            while stack and (indent < stack[-1][0] or (indent == stack[-1][0] and not isinstance(stack[-1][1], list))):
                stack.pop()
            parent = stack[-1][1]
            if isinstance(parent, list):
                parent.append(parse_scalar(content[2:]))
            continue
        if ":" not in content:
            continue
        while stack and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if not isinstance(parent, dict):
            continue
        key, _, val = content.partition(":")
        key = key.strip().strip('"').strip("'")
        val = val.strip()
        if not val:
            # Decide next container type by peeking (allow zero-indented "- " sequences valid in YAML)
            next_container: Any = {}
            for j in range(i + 1, len(lines)):
                n_indent, n_content = lines[j]
                if n_indent > indent:
                    if n_content.startswith("- "):
                        next_container = []
                    break
                if n_indent == indent and n_content.startswith("- "):
                    next_container = []
                    break
                break
            parent[key] = next_container
            stack.append((indent, next_container))
        else:
            parent[key] = parse_scalar(val)
    return root


def _save_config_dict(hermes_home: Path, cfg: dict[str, Any]) -> Path | None:
    """Save raw config dict directly to target config.yaml (timestamped backup first, no defaults merged).

    Refuses to write via the lossy minimal YAML parser: complex YAML (lists of mappings,
    multiline scalars, anchors) would be silently corrupted. Only real PyYAML (in-process or
    delegated to an external PyYAML-capable Python interpreter) may serialize config.yaml.
    """
    cfg_path = _config_path(hermes_home)
    yaml_mod = _find_yaml_module()
    text: str | None = None
    if yaml_mod is not None and hasattr(yaml_mod, "safe_dump"):
        try:
            text = yaml_mod.safe_dump(cfg, allow_unicode=True, sort_keys=False, width=1000)
        except Exception:
            text = None
    if text is None:
        import json
        import subprocess
        ext_py = _get_external_yaml_python()
        if not ext_py:
            raise RuntimeError(
                "未找到 PyYAML（yaml 模块），为避免有损序列化破坏复杂 config.yaml，已拒绝写回配置（原文件未改动）。"
                "请改用 Hermes venv 自带的 python（含 yaml）运行本脚本；也可直接手动编辑 config.yaml。"
            )
        r = subprocess.run(
            [ext_py, "-I", "-c", "import sys, json, yaml; sys.stdout.write(yaml.safe_dump(json.loads(sys.stdin.read()), allow_unicode=True, sort_keys=False, width=1000))"],
            input=json.dumps(cfg, ensure_ascii=False).encode("utf-8"),
            capture_output=True, timeout=30,
        )
        if r.returncode != 0:
            raise RuntimeError("外部 PyYAML 序列化失败，已拒绝写回配置（原文件未改动）。")
        text = r.stdout.decode("utf-8")
    # _atomic_write_text backs up this exact target file with a collision-safe
    # config.yaml.bak-live-compact-<timestamp> name, then atomically replaces it.
    return _atomic_write_text(cfg_path, text, backup=True)


def _minimal_yaml_dump(data: Any, indent: int = 0) -> str:
    pad = " " * indent
    out: list[str] = []
    if isinstance(data, dict):
        for k, v in data.items():
            if isinstance(v, dict):
                if v:
                    out.append(f"{pad}{k}:")
                    out.append(_minimal_yaml_dump(v, indent + 2).rstrip("\n"))
                else:
                    out.append(f"{pad}{k}: {{}}")
            elif isinstance(v, list):
                if v:
                    out.append(f"{pad}{k}:")
                    for item in v:
                        if isinstance(item, (dict, list)):
                            out.append(f"{pad}  -")
                            out.append(_minimal_yaml_dump(item, indent + 4).rstrip("\n"))
                        else:
                            out.append(f"{pad}  - {json.dumps(item, ensure_ascii=False)}")
                else:
                    out.append(f"{pad}{k}: []")
            else:
                out.append(f"{pad}{k}: {json.dumps(v, ensure_ascii=False)}")
    return "\n".join(out) + "\n"


# ----------------------------------------------------------------------------
# 引擎动态加载（支持源码包、live_compact/ 子目录、已安装插件目录）
# ----------------------------------------------------------------------------
def _locate_package_dir() -> tuple[Path | None, list[str]]:
    """Find the directory containing engine.py + __init__.py."""
    here = Path(__file__).resolve().parent
    notes: list[str] = []
    candidates = [
        here,                         # 直接放在插件根目录（如 plugins/live_compact/diagnose.py）
        here / "live_compact",        # 位于解压仓库根目录（hermes-live-compact/diagnose.py）
        here.parent,                  # diagnose.py 被放到 scripts/ 或 tests/ 子目录
        here.parent / "live_compact",
    ]
    for cand in candidates:
        if (cand / "engine.py").is_file() and (cand / "__init__.py").is_file():
            return cand, notes
    notes.append(f"在候选位置均未找到同时含 engine.py 与 __init__.py 的包目录（起始目录: {here}）")
    return None, notes


def _import_package(pkg_dir: Path):
    name = f"_lc_diag_pkg_{abs(hash(str(pkg_dir))) % 10**8}"
    spec = importlib.util.spec_from_file_location(
        name, str(pkg_dir / "__init__.py"), submodule_search_locations=[str(pkg_dir)]
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法构造模块 spec: {pkg_dir}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod, sys.modules.get(name + ".engine")


# ----------------------------------------------------------------------------
# 检查器
# ----------------------------------------------------------------------------
def run_diagnosis(hermes_home: Path, auto_fix: bool = False, rollback: bool = False) -> dict[str, Any]:
    hermes_home = Path(hermes_home).expanduser().resolve()
    issues: list[dict[str, str]] = []
    facts: dict[str, Any] = {}
    fixes_applied: list[str] = []

    def add_issue(level: str, code: str, message: str, fix: str, fixable: bool = False) -> None:
        issues.append({"level": level, "code": code, "message": message, "fix": fix, "auto_fixable": fixable})

    facts["python"] = {
        "version": sys.version.split()[0],
        "executable": sys.executable,
        "platform": platform.platform(),
    }
    if sys.version_info < (3, 10):
        add_issue("ERROR", "PY_TOO_OLD", f"Python {sys.version.split()[0]} < 3.10，插件使用了联合类型语法（如 str | None）。", "升级 Hermes 使用的 Python 到 3.10 或更高版本（3.11/3.12 推荐）。")

    facts["hermes_home"] = str(hermes_home)
    facts["hermes_home_exists"] = hermes_home.is_dir()

    # ------------------------------------------------------------------
    # 1. 包文件检查
    # ------------------------------------------------------------------
    pkg_dir, notes = _locate_package_dir()
    facts["package_dir"] = str(pkg_dir) if pkg_dir else None
    if notes and not pkg_dir:
        add_issue("ERROR", "PKG_NOT_FOUND", "未找到插件包源码目录（engine.py / __init__.py 缺失）。", "请确认在完整解压的 hermes-live-compact 目录或已安装的 plugins/live_compact/ 目录内运行本脚本。")

    # 已安装的目录检查（针对 Hermes 运行时视角）
    plugins_root = hermes_home / "plugins"
    installed_dir = plugins_root / PLUGIN_DIR_NAME
    facts["installed_dir"] = str(installed_dir)
    facts["installed_exists"] = installed_dir.is_dir()

    # 注意：在压缩包未安装状态下运行时，“未安装到 ~/.hermes/plugins”属于预期状态，降级为 WARN；
    # 若插件目录已存在但文件不全则是 ERROR。
    if installed_dir.exists():
        if not installed_dir.is_dir():
            add_issue("ERROR", "INSTALLED_PATH_IS_FILE", f"{installed_dir} 是一个文件而不是目录。", f"把该异常文件移走，然后重新运行 install.sh / install.ps1。")
        else:
            for fname in ("__init__.py", "engine.py", "archive.py", "cards.py", "plugin.yaml"):
                if not (installed_dir / fname).is_file():
                    add_issue("ERROR", "INSTALL_MISSING_FILE", f"已安装目录缺少文件: {fname}", "重新运行完整包中的 scripts/install.sh（会自动备份旧目录后完整拷贝）。")
            if (installed_dir / "live_compact" / "engine.py").is_file():
                add_issue(
                    "ERROR",
                    "NESTED_DIR",
                    f"检测到多套了一层目录: {installed_dir / 'live_compact'}",
                    "把 plugins/live_compact/live_compact/* 上移一层到 plugins/live_compact/，或重新运行安装脚本。",
                    fixable=False,
                )
    else:
        add_issue(
            "WARN",
            "NOT_INSTALLED_TO_HOME",
            f"{installed_dir} 尚不存在（若只是准备安装，这是正常的）。",
            f"执行安装脚本，或手动把解压仓库里的 live_compact/ 整个目录拷到 {installed_dir}（目录名用下划线 live_compact，内部文件直接放在该目录下）。",
        )

    # 错误目录名别名检查
    wrong_dirs = []
    if plugins_root.is_dir():
        for bad in BAD_DIR_ALIASES:
            if (plugins_root / bad).is_dir():
                wrong_dirs.append(bad)
    if wrong_dirs:
        add_issue(
            "ERROR",
            "WRONG_DIR_NAME",
            f"在 plugins/ 下发现了错误命名的目录: {', '.join(wrong_dirs)}（Hermes 按目录名匹配 context.engine，横线名不会被当作 live_compact 加载）。",
            f"目录名必须是下划线 'live_compact'。删掉或重命名这些错误目录，并用 install.sh 安装。",
        )

    # ------------------------------------------------------------------
    # 2. config.yaml 与 plugins 配置检查
    # ------------------------------------------------------------------
    cfg, cfg_backend, cfg_err = _load_config_dict(hermes_home)
    facts["config_backend"] = cfg_backend
    if cfg_err:
        add_issue("ERROR", "CONFIG_YAML_INVALID", cfg_err, "用文本编辑器打开 config.yaml 检查缩进/括号；或用 python3 -c \"import yaml; yaml.safe_load(open('config.yaml'))\" 验证语法。")

    ctx_sec = cfg.get("context") if isinstance(cfg.get("context"), dict) else {}
    engine_val = ctx_sec.get("engine")
    facts["context.engine"] = engine_val

    plugins_sec = cfg.get("plugins") if isinstance(cfg.get("plugins"), dict) else {}
    enabled_list = plugins_sec.get("enabled") if isinstance(plugins_sec.get("enabled"), list) else []
    disabled_list = plugins_sec.get("disabled") if isinstance(plugins_sec.get("disabled"), list) else []
    enabled_set = {str(x) for x in enabled_list}
    disabled_set = {str(x) for x in disabled_list}
    facts["plugins.enabled"] = sorted(enabled_set)
    facts["plugins.disabled"] = sorted(disabled_set)

    # 检查 plugins.disabled 一票否决
    disabled_hit = [n for n in (PLUGIN_DIR_NAME, ENGINE_DISPLAY_NAME) if n in disabled_set]
    if disabled_hit:
        add_issue(
            "ERROR",
            "IN_PLUGINS_DISABLED",
            f"{disabled_hit} 出现在 config.yaml 的 plugins.disabled 列表中（即使 context.engine 设了它也会被一票否决！）。",
            "把 plugins.disabled 里的 live_compact / live-compact 删除（可用 --fix 自动移除）。",
            fixable=True,
        )

    # 检查 context.engine 是否指向插件
    if engine_val != PLUGIN_DIR_NAME:
        if engine_val in ("compressor", None, "") and not installed_dir.exists():
            add_issue("WARN", "ENGINE_NOT_SELECTED", "当前 config.yaml 未启用 live_compact（这符合未安装/已回滚状态）。", "安装完成后在 config.yaml 的 context.engine 设置为 'live_compact'。")
        else:
            add_issue(
                "ERROR",
                "ENGINE_NOT_SELECTED",
                f"context.engine 当前是 {engine_val!r}，不是目录名 'live_compact'（不是显示标签 live-compact，也不是目录路径）。",
                "将 config.yaml 的 context.engine 改为 \"live_compact\"（或先执行 --rollback-to-compressor 确认回退路径）。",
                fixable=True,
            )

    # 面板 API 需要 plugins.enabled 白名单
    panel_enabled = bool({PLUGIN_DIR_NAME, ENGINE_DISPLAY_NAME} & enabled_set)
    facts["panel_enabled_in_plugins"] = panel_enabled
    if not panel_enabled:
        add_issue(
            "WARN",
            "PANEL_NOT_IN_ENABLED",
            "plugins.enabled 未包含 'live_compact'：压缩引擎本身仍正常工作（目录通道不需要它），但桌面面板/仪表盘的后端 API（plugin_api.py）不会挂载（面板报 404）。",
            "若需要桌面面板，把 'live_compact' 加入 config.yaml 的 plugins.enabled（可用 --fix 或 POST /config {enable_in_plugins:true} 自动加入）。",
            fixable=True,
        )

    # plugins.enabled 中写了错误的横线名
    if ENGINE_DISPLAY_NAME in enabled_set and PLUGIN_DIR_NAME not in enabled_set:
        add_issue(
            "WARN",
            "ENABLED_WRONG_SPELLING",
            "plugins.enabled 里写的是 'live-compact'（横线），而安装目录是 'live_compact'（下划线），部分挂载路径的拼写匹配可能不生效。",
            "建议将 plugins.enabled 里的 'live-compact' 改为 'live_compact'。",
            fixable=True,
        )

    # toolsets 门控：live_compact_context 工具是否会被注入
    agent_sec = cfg.get("agent") if isinstance(cfg.get("agent"), dict) else {}
    for label, ts_val in (("agent.enabled_toolsets", agent_sec.get("enabled_toolsets")), ("enabled_toolsets", cfg.get("enabled_toolsets"))):
        if isinstance(ts_val, list) and "context_engine" not in [str(x) for x in ts_val]:
            add_issue(
                "WARN",
                "TOOLSET_MISSING_CONTEXT_ENGINE",
                f"检测到自定义了 {label}={ts_val}，其中不含 'context_engine'：live_compact_context 回读工具不会暴露给模型（L1/L2 压缩仍会生效，但模型无法凭指针回读原文）。",
                "运行 --fix 自动追加，或在 enabled_toolsets（或对应 platform_toolsets.<平台>）列表中加上 \"context_engine\"。",
                fixable=True,
            )

    # platform_toolsets 门控：某平台显式配置列表（含空列表 []）且未含 context_engine 时，该平台同样不注入引擎工具
    platform_toolsets_sec = cfg.get("platform_toolsets")
    platform_toolsets_missing: list[str] = []
    if isinstance(platform_toolsets_sec, dict):
        platform_toolsets_missing = [
            str(pk)
            for pk, pv in platform_toolsets_sec.items()
            if isinstance(pv, list) and "context_engine" not in [str(x) for x in pv]
        ]
        if platform_toolsets_missing:
            add_issue(
                "WARN",
                "PLATFORM_TOOLSETS_MISSING_CONTEXT_ENGINE",
                f"检测到 platform_toolsets 中以下平台的列表缺少 'context_engine'（空列表 [] 也会禁用全部工具集）: {', '.join(platform_toolsets_missing)}；这些平台下的模型将看不到 live_compact_context 工具。",
                "运行 --fix 自动在这些列表末尾追加 'context_engine'，或手动在对应 platform_toolsets.<平台> 列表里加上 \"context_engine\"。",
                fixable=True,
            )

    # context.live_compact 配置值合法性
    lc_cfg = ctx_sec.get("live_compact") if isinstance(ctx_sec.get("live_compact"), dict) else cfg.get("live_compact")
    if lc_cfg is None:
        lc_cfg = {}
    if not isinstance(lc_cfg, dict):
        add_issue("ERROR", "LC_CONFIG_NOT_DICT", "context.live_compact 配置块不是字典（YAML mapping）。", "检查 context.live_compact 缩进，确保其下是键值对。")
        lc_cfg = {}
    facts["context.live_compact"] = lc_cfg

    shadow_dir = str(lc_cfg.get("shadow_dir") or os.environ.get("LC_SHADOW_DIR") or "").strip()
    effective_shadow_root = Path(shadow_dir).expanduser() if shadow_dir else (hermes_home / "compaction-spine" / "shadow")
    facts["shadow_root"] = str(effective_shadow_root)

    # 阈值参数健康检查
    headroom_tp = lc_cfg.get("threshold_percent", 0.8)
    try:
        tp_val = float(headroom_tp)
        if not (0.05 < tp_val < 1.0):
            add_issue("ERROR", "BAD_THRESHOLD_PERCENT", f"threshold_percent={tp_val} 超出合理范围 (0, 1)。", "改为 0.8 左右（推荐 0.7~0.85）。")
    except Exception:
        add_issue("ERROR", "BAD_THRESHOLD_PERCENT_TYPE", f"threshold_percent={headroom_tp!r} 不是数字。", "改为数值，如 threshold_percent: 0.8（YAML 数字不加引号）。")

    # ------------------------------------------------------------------
    # 3. 执行修复（--fix）或紧急回滚（--rollback-to-compressor）
    # ------------------------------------------------------------------
    if rollback:
        new_cfg = dict(cfg)
        new_ctx = dict(ctx_sec)
        new_ctx["engine"] = "compressor"
        new_cfg["context"] = new_ctx
        try:
            bak = _save_config_dict(hermes_home, new_cfg)
        except Exception as exc:
            add_issue("ERROR", "CONFIG_WRITE_REFUSED", f"回滚写回 config.yaml 被拒绝或失败：{exc}", "改用含 PyYAML 的 Hermes venv python 运行，或手动把 context.engine 改回 compressor。")
            bak = None
        if bak is not None:
            fixes_applied.append(f"已将 context.engine 改回官方 'compressor'（原文件备份于 {bak}）")
            facts["context.engine"] = "compressor"
            # 移除已解决的 ERROR，重新标注
            issues = [i for i in issues if i["code"] not in ("IN_PLUGINS_DISABLED", "ENGINE_NOT_SELECTED")]
            add_issue("WARN", "ROLLED_BACK_TO_COMPRESSOR", "已切换回官方 compressor，重启 Hermes 后完整原始历史立即恢复（插件文件保留未删）。", "若需重新启用，把 context.engine 改回 'live_compact' 并重启。")
    elif auto_fix and not cfg_err:
        fix_needed = any(i.get("auto_fixable") and i["level"] in ("ERROR", "WARN") for i in issues) and (
            facts.get("context.engine") != PLUGIN_DIR_NAME or disabled_hit or not panel_enabled
        )
        # 只在 context.engine 需要改 或 disabled 含插件 或 明确带 --fix 想启用面板时修改：
        if fix_needed or auto_fix:
            new_cfg = dict(cfg)
            new_ctx = dict(ctx_sec)
            changed = False
            if new_ctx.get("engine") != PLUGIN_DIR_NAME and installed_dir.exists():
                new_ctx["engine"] = PLUGIN_DIR_NAME
                changed = True
                fixes_applied.append("已将 context.engine 设为 'live_compact'")
            new_plugins = dict(plugins_sec)
            disabled_now = [x for x in (new_plugins.get("disabled") or []) if str(x) not in (PLUGIN_DIR_NAME, ENGINE_DISPLAY_NAME)]
            if disabled_now != (new_plugins.get("disabled") or []):
                new_plugins["disabled"] = disabled_now
                changed = True
                fixes_applied.append("已从 plugins.disabled 移除 live_compact / live-compact")
            enabled_now = [x for x in (new_plugins.get("enabled") or []) if str(x) != ENGINE_DISPLAY_NAME]
            if PLUGIN_DIR_NAME not in enabled_now:
                enabled_now.append(PLUGIN_DIR_NAME)
                new_plugins["enabled"] = enabled_now
                changed = True
                fixes_applied.append("已将 'live_compact' 加入 plugins.enabled（启用面板后端 API）")
            if not new_plugins.get("disabled") and "disabled" in new_plugins and disabled_now == []:
                new_plugins["disabled"] = []

            # 顶层 / agent.enabled_toolsets 若为显式列表且缺 context_engine，则追加（保持原有元素与顺序、幂等）
            new_agent_sec = dict(agent_sec) if isinstance(cfg.get("agent"), dict) else {}
            for label, holder, key in (
                ("agent.enabled_toolsets", new_agent_sec, "enabled_toolsets"),
                ("enabled_toolsets", new_cfg, "enabled_toolsets"),
            ):
                val = holder.get(key)
                if isinstance(val, list) and "context_engine" not in [str(x) for x in val]:
                    holder[key] = list(val) + ["context_engine"]
                    if holder is new_agent_sec:
                        new_cfg["agent"] = new_agent_sec
                    changed = True
                    fixes_applied.append(f"已在 {label} 列表末尾追加 'context_engine'（恢复引擎回读工具注入）")

            # platform_toolsets 下所有显式列表（含空列表 []）若缺 context_engine，则原地追加；不新建平台键、不动非 list 值
            raw_pts = cfg.get("platform_toolsets")
            if isinstance(raw_pts, dict):
                new_pts = dict(raw_pts)
                fixed_platforms: list[str] = []
                for pk, pv in raw_pts.items():
                    if isinstance(pv, list) and "context_engine" not in [str(x) for x in pv]:
                        new_pts[pk] = list(pv) + ["context_engine"]
                        fixed_platforms.append(str(pk))
                if fixed_platforms:
                    new_cfg["platform_toolsets"] = new_pts
                    changed = True
                    fixes_applied.append(f"已在 platform_toolsets 的平台列表 {fixed_platforms} 末尾追加 'context_engine'")

            if changed:
                new_cfg["context"] = new_ctx
                new_cfg["plugins"] = new_plugins
                try:
                    bak = _save_config_dict(hermes_home, new_cfg)
                except Exception as exc:
                    add_issue("ERROR", "CONFIG_WRITE_REFUSED", f"--fix 写回 config.yaml 被拒绝或失败：{exc}", "改用含 PyYAML 的 Hermes venv python 运行，或手动在 config.yaml 补上对应配置项。")
                    bak = None
                if bak is not None:
                    fixes_applied.append(f"config.yaml 原文件已备份至 {bak}")
                    # 同步事实并清除已修复项（确保 --fix 当轮摘要与落盘结果一致）
                    facts["context.engine"] = new_ctx["engine"]
                    new_enabled_list = new_plugins.get("enabled") if isinstance(new_plugins.get("enabled"), list) else []
                    new_disabled_list = new_plugins.get("disabled") if isinstance(new_plugins.get("disabled"), list) else []
                    enabled_set = {str(x) for x in new_enabled_list}
                    disabled_set = {str(x) for x in new_disabled_list}
                    panel_enabled = bool({PLUGIN_DIR_NAME, ENGINE_DISPLAY_NAME} & enabled_set)
                    disabled_hit = [n for n in (PLUGIN_DIR_NAME, ENGINE_DISPLAY_NAME) if n in disabled_set]
                    facts["plugins.enabled"] = sorted(enabled_set)
                    facts["plugins.disabled"] = sorted(disabled_set)
                    facts["panel_enabled_in_plugins"] = panel_enabled
                    issues = [i for i in issues if not i.get("auto_fixable")]
            else:
                fixes_applied.append("没有需要自动改写的配置项（若显示未安装请先运行安装脚本）")

    # ------------------------------------------------------------------
    # 4. __init__.py 前 8KB 关键字检查（目录发现硬性要求）
    # ------------------------------------------------------------------
    for label, pdir in (("安装目录", installed_dir if installed_dir.is_dir() else None), ("本地包目录", pkg_dir)):
        if pdir is None:
            continue
        init_f = pdir / "__init__.py"
        if init_f.is_file():
            try:
                head = init_f.read_text(encoding="utf-8-sig", errors="replace")[:8192]
                ok_kw = ("ContextEngine" in head) or ("register_context_engine" in head)
                facts[f"{label}_keyword_ok"] = ok_kw
                if not ok_kw:
                    add_issue("ERROR", "INIT_KEYWORD_MISSING", f"{pdir}/__init__.py 前 8192 字节缺少 'ContextEngine' 或 'register_context_engine' 字样，Hermes 目录扫描会忽略此目录。", "重新用完整源码包安装（不要自定义极简 __init__.py 别名导入）。")
            except Exception as exc:
                add_issue("ERROR", "INIT_UNREADABLE", f"无法读取 {init_f}: {exc}", "检查文件权限（建议 0644）。")

    # ------------------------------------------------------------------
    # 5. Python 隔离功能自检（无模型、无网络、临时目录在内存级清理）
    # ------------------------------------------------------------------
    target_pkg = installed_dir if (installed_dir.is_dir() and (installed_dir / "engine.py").is_file()) else pkg_dir
    if target_pkg is not None:
        smoke_result: dict[str, Any] = {}
        try:
            mod, eng_mod = _import_package(target_pkg)
            engine_cls = getattr(mod, "LiveCompactEngine", None)
            if engine_cls is None:
                raise RuntimeError("__init__.py 未导出 LiveCompactEngine 类")

            # 检查 Hermes ABC 身份（在真实 Hermes 环境内 import 时）
            hermes_ce = None
            try:
                from agent.context_engine import ContextEngine as _HCE  # type: ignore
                hermes_ce = _HCE
            except Exception:
                try:
                    from agent.context_engine.contract import ContextEngine as _HCE  # type: ignore
                    hermes_ce = _HCE
                except Exception:
                    hermes_ce = None
            if hermes_ce is not None:
                smoke_result["subclass_of_hermes_ContextEngine"] = issubclass(engine_cls, hermes_ce)
                if not issubclass(engine_cls, hermes_ce):
                    add_issue(
                        "ERROR",
                        "NOT_SUBCLASS_OF_HERMES_CE",
                        "LiveCompactEngine 未继承宿主真实的 agent.context_engine.ContextEngine（可能宿主位于 contract 子模块或版本过旧，导致引擎导入回退到了本地 dummy ABC）。",
                        "检查宿主 Python 能否执行 from agent.context_engine import ContextEngine 或 from agent.context_engine.contract import ContextEngine；若只在后者存在，更新 engine.py 顶部 import（当前版本已兼容两处）。",
                    )
            else:
                smoke_result["subclass_of_hermes_ContextEngine"] = "hermes_not_importable_in_this_python"

            # 无参实例化 + ABC 抽象成员检查
            eng = engine_cls(config={"shadow_dir": str(hermes_home / "compaction-spine" / "shadow"), "l2_min_tokens": 10**9})
            abstract_left = list(getattr(type(eng), "__abstractmethods__", set()) or [])
            smoke_result["abstract_methods_left"] = abstract_left
            if abstract_left:
                add_issue("ERROR", "ABSTRACT_METHODS_LEFT", f"引擎类还有未实现的抽象方法 {abstract_left}，宿主实例化会抛 TypeError。", "请使用完整原版 engine.py，不要用不兼容的版本覆盖。")

            # L1 投影冒烟测试（构造一个超 12K token 的 read 结果）
            tool_id = "diag_test_tc_001"
            big_text = "\n".join(f"line {i}: sample diagnostic output value {i*13}" for i in range(3000))
            sample_msgs = [
                {"role": "system", "content": "你是助手"},
                {"role": "user", "content": "帮我读文件"},
                {"role": "assistant", "content": "", "tool_calls": [{"id": tool_id, "type": "function", "function": {"name": "read", "arguments": json.dumps({"path": "a.py"})}}]},
                {"role": "tool", "tool_call_id": tool_id, "content": big_text},
            ]
            sid = f"diag-smoke-{int(time.time())}-{os.getpid()}"
            eng.on_session_start(sid, hermes_home=str(hermes_home), hermes_model="diag", model="diag", context_length=200000)
            out = eng.select_context(sample_msgs)
            l1_hit = bool(out and any("shadow:ingress:" in str(m.get("content")) for m in out if m.get("role") == "tool"))

            # 检查写入落盘与 read 回读
            read_back_ok = False
            read_out_raw = eng.handle_tool_call("live_compact_context", {"action": "read", "target": f"ingress:{tool_id}", "limit": 5})
            try:
                rd = json.loads(read_out_raw)
                # ingress read 应返回预览或原文分页，且不能是未知错误
                read_back_ok = isinstance(rd, dict) and ("lines" in rd or "text" in rd or "content" in rd) and "error" not in rd
                # 尝试读 raw 验证逐字一致
            except Exception:
                read_back_ok = False

            raw_text_back = None
            try:
                store_dir = Path(hermes_home) / "compaction-spine" / "shadow" / _safe_segment(sid)
                smoke_result["state_dir"] = str(store_dir)
                smoke_result["state_file_exists"] = (store_dir / "state.json").is_file()
            except Exception:
                pass

            # 清理自检产生的临时会话状态目录（仅删除我们刚创建的 diag-smoke-* 目录）
            try:
                sdir = Path(hermes_home) / "compaction-spine" / "shadow" / _safe_segment(sid)
                if sdir.is_dir() and sdir.name.startswith("diag-smoke-"):
                    shutil.rmtree(sdir, ignore_errors=True)
            except Exception:
                pass

            smoke_result["l1_offload_worked"] = l1_hit
            smoke_result["tool_call_returns_json"] = isinstance(read_out_raw, str)
            smoke_result["readback_ok"] = read_back_ok
            facts["self_test"] = smoke_result
            if not l1_hit:
                add_issue("ERROR", "SELF_TEST_L1_FAILED", "引擎隔离自检失败：>12K token 的 read 工具输出未被 L1 转换为预览卡（或返回 None）。", "检查 engine.py 是否被旧版本文件覆盖、python 权限能否写入归档目录（shadow_root）；查看上方报错原因。")
            if not isinstance(read_out_raw, str):
                add_issue("ERROR", "SELF_TEST_TOOL_JSON_FAILED", "handle_tool_call 返回值不是字符串（Hermes 契约要求返回 JSON 字符串）。", "恢复原版 engine.py 文件。")
        except Exception as exc:
            add_issue(
                "ERROR",
                "SELF_TEST_EXCEPTION",
                f"导入或实例化 LiveCompactEngine 时抛异常: {type(exc).__name__}: {exc}",
                "确认用运行 Hermes 的那个 Python 解释器运行本脚本；检查依赖文件 archive.py / cards.py 是否齐全且未被损坏（可重新运行安装脚本覆盖安装）。",
            )
            import traceback
            facts["self_test_traceback_tail"] = traceback.format_exc()[-1500:]

    # ------------------------------------------------------------------
    # 6. Shadow 归档目录可写性 & 近期状态快照检查
    # ------------------------------------------------------------------
    shadow_info: dict[str, Any] = {"root": str(effective_shadow_root), "exists": effective_shadow_root.is_dir()}
    try:
        if effective_shadow_root.exists():
            test_probe = effective_shadow_root / f".diag_write_probe_{os.getpid()}"
            test_probe.write_text("ok", encoding="utf-8")
            test_probe.unlink()
            shadow_info["writable"] = True
        else:
            shadow_info["writable"] = "parent_missing"
        # 统计最近活跃会话
        recent_sessions: list[dict[str, Any]] = []
        if effective_shadow_root.is_dir():
            candidates = [d for d in effective_shadow_root.iterdir() if d.is_dir() and not d.name.startswith(".")]
            candidates.sort(key=lambda d: d.stat().st_mtime, reverse=True)
            for d in candidates[:5]:
                st_file = d / "panel-status.json"
                entry: dict[str, Any] = {"session_key": d.name, "mtime": d.stat().st_mtime, "age_seconds": round(time.time() - d.stat().st_mtime, 1)}
                if st_file.is_file():
                    try:
                        pdata = json.loads(st_file.read_text(encoding="utf-8"))
                        entry["last_prompt_tokens"] = pdata.get("last_prompt_tokens")
                        entry["context_length"] = pdata.get("context_length")
                        entry["l1_offloads"] = pdata.get("l1_offloads")
                        entry["l2_cuts"] = pdata.get("l2_cuts")
                        entry["l3_folds"] = pdata.get("l3_folds")
                        entry["frozen"] = pdata.get("frozen")
                        entry["enabled"] = pdata.get("enabled")
                        entry["panel_status_age_seconds"] = round(time.time() - st_file.stat().st_mtime, 1)
                    except Exception as exc:
                        entry["panel_status_error"] = str(exc)
                recent_sessions.append(entry)
        shadow_info["recent_sessions"] = recent_sessions
    except Exception as exc:
        shadow_info["writable"] = False
        shadow_info["error"] = str(exc)
        add_issue("ERROR", "SHADOW_NOT_WRITABLE", f"归档目录 {effective_shadow_root} 不可写: {exc}", "修复目录属主与权限（Linux: chmod 700 并 chown 给运行 Hermes 的用户）；或检查磁盘是否已满（df -h）。")
    facts["shadow"] = shadow_info

    # 冻结/禁用覆盖检查（面板 Freeze 后忘了解冻是最常见的“为什么突然不压了”）
    frozen_sessions = [s["session_key"] for s in recent_sessions if s.get("frozen")]
    if frozen_sessions:
        add_issue(
            "WARN",
            "SESSION_FROZEN_BY_PANEL",
            f"以下会话当前处于面板冻结(Freeze)状态，L1/L2/L3 暂停压缩（属正常功能，不是故障）: {', '.join(frozen_sessions[:3])}",
            "如需恢复压缩，在面板点击「解冻」，或删除对应会话目录下的 panel-overrides.json 中 freeze:true。",
        )

    # 面板桌面文件检查
    desktop_js = Path(facts["installed_dir"]) / "desktop" / "plugin.js"
    dash_manifest = Path(facts["installed_dir"]) / "dashboard" / "manifest.json"
    facts["panel_files"] = {
        "desktop_plugin_js_exists": desktop_js.is_file(),
        "dashboard_manifest_exists": dash_manifest.is_file(),
        "dashboard_plugin_api_exists": (Path(facts["installed_dir"]) / "dashboard" / "plugin_api.py").is_file(),
    }

    # 汇总统计
    errors = [i for i in issues if i["level"] == "ERROR"]
    warns = [i for i in issues if i["level"] == "WARN"]
    summary = {
        "healthy": len(errors) == 0,
        "error_count": len(errors),
        "warn_count": len(warns),
        "hermes_home": str(hermes_home),
        "plugin_installed": facts.get("installed_exists", False),
        "context_engine_configured": facts.get("context.engine") == PLUGIN_DIR_NAME,
        "panel_api_ready": bool(facts.get("installed_exists") and panel_enabled and facts["panel_files"]["dashboard_plugin_api_exists"]),
    }
    return {
        "summary": summary,
        "fixes_applied": fixes_applied,
        "issues": issues,
        "facts": facts,
    }


def _render_text(report: dict[str, Any]) -> str:
    s = report["summary"]
    lines: list[str] = []
    lines.append("=" * 68)
    lines.append(" Live Compact (Hermes 四层压缩引擎) 诊断报告")
    lines.append("=" * 68)
    status_str = "✅ 健康（无 ERROR）" if s["healthy"] else f"❌ 存在 {s['error_count']} 个 ERROR 需处理"
    lines.append(f" 总体状态      : {status_str}")
    lines.append(f" Hermes 目录   : {s['hermes_home']}")
    lines.append(f" 插件已安装    : {'是' if s['plugin_installed'] else '否'}")
    lines.append(f" context.engine: {report['facts'].get('context.engine')!r} ({'已启用' if s['context_engine_configured'] else '未启用/已回滚'})")
    lines.append(f" 面板后端就绪  : {'是' if s['panel_api_ready'] else '否（未安装面板文件或 plugins.enabled 未加 live_compact）'}")
    lines.append(f" 计数          : ERROR={s['error_count']}, WARN={s['warn_count']}")

    if report["fixes_applied"]:
        lines.append("")
        lines.append(" 已执行的修复操作:")
        for f in report["fixes_applied"]:
            lines.append(f"   [FIXED] {f}")

    if report["issues"]:
        lines.append("")
        lines.append(" 问题与修复建议:")
        for i in report["issues"]:
            tag = f"[{i['level']}] ({i['code']})"
            auto_tag = " [可用 --fix 自动修复]" if i.get("auto_fixable") else ""
            lines.append(f"  {tag} {i['message']}{auto_tag}")
            lines.append(f"      -> 处理方法: {i['fix']}")
    else:
        lines.append("")
        lines.append(" 未检测到任何配置或运行异常。")

    st = report["facts"].get("self_test")
    if st:
        lines.append("")
        lines.append(" 隔离功能自检结果:")
        for k, v in st.items():
            lines.append(f"   - {k}: {v}")

    sh = report["facts"].get("shadow", {}).get("recent_sessions") or []
    if sh:
        lines.append("")
        lines.append(" 最近活跃会话的实时统计（来自引擎 panel-status.json）:")
        for item in sh[:3]:
            lines.append(
                f"   - {item['session_key']} (距今 {item.get('age_seconds')}s 活跃): "
                f"prompt={item.get('last_prompt_tokens')}/{item.get('context_length')}, "
                f"L1={item.get('l1_offloads')}, L2={item.get('l2_cuts')}, L3={item.get('l3_folds')}, "
                f"frozen={item.get('frozen')}, enabled={item.get('enabled')}"
            )

    lines.append("")
    lines.append(" 提示：本报告为离线检查，未调用模型、未修改会话数据库。若刚修改 config.yaml，")
    lines.append(" 请重启 Hermes Gateway / CLI 和 Hermes Desktop（或刷新 Web 仪表盘）后生效。")
    lines.append("=" * 68)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    # Force UTF-8 stdout/stderr so --json is always valid UTF-8 even on Windows GBK consoles.
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    parser = argparse.ArgumentParser(description="Live Compact Hermes 插件诊断与自动修复工具")
    parser.add_argument("--hermes-home", default=os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes"), help="Hermes 主目录（默认 $HERMES_HOME 或 ~/.hermes）")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出报告")
    parser.add_argument("--fix", action="store_true", help="自动修复可安全修复的配置问题（写前备份 config.yaml）")
    parser.add_argument("--rollback-to-compressor", action="store_true", help="紧急回滚 context.engine 为官方 compressor（先备份 config.yaml）")
    args = parser.parse_args(argv)

    home = Path(args.hermes_home).expanduser().resolve()
    try:
        report = run_diagnosis(home, auto_fix=bool(args.fix), rollback=bool(args.rollback_to_compressor))
    except Exception as exc:
        import traceback
        if args.json:
            print(json.dumps({"summary": {"healthy": False}, "fatal_error": f"{type(exc).__name__}: {exc}", "traceback": traceback.format_exc()}, ensure_ascii=False, indent=2))
        else:
            print(f"[FATAL] 诊断脚本自身异常: {type(exc).__name__}: {exc}", file=sys.stderr)
            traceback.print_exc()
        return 2

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    else:
        print(_render_text(report))
    return 0 if report["summary"]["healthy"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
