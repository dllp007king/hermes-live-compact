# Live Compact（Hermes 四层压缩引擎）AI Agent 故障排查与自纠手册

> **本手册的读者是 AI Agent（例如 Hermes Agent 自己）**，不是人类用户。  
> 当用户说「压缩插件没生效 / 面板打不开 / 报错 / 上下文变傻」并把这个包的位置（或安装目录）交给你时，**请严格按照本手册第 1 节的 SOP 顺序执行，不要凭直觉直接改配置文件**。

---

## 0. 先记住这 5 条铁律（避免帮倒忙）

1. **本插件从不写入 Hermes 会话数据库**。所有压缩（L1/L2/L3）都发生在 `select_context()` 的“单次请求投影”上。所以**无论插件出什么错，只要把 `context.engine` 改回 `"compressor"`，用户的原始对话历史 100% 完好无损**。大胆排查，永远有后悔药。
2. **改 `config.yaml` 前必须先做文件备份**（`cp -p "$HERMES_HOME/config.yaml" "$HERMES_HOME/config.yaml.bak-before-fix-$(date +%Y%m%d-%H%M%S)"`），且**只修改目标键，绝不整体覆盖用户的 `config.yaml`**。严禁用 `hermes_cli.config.load_config()` + `save_config()` 做整体覆写（会混入默认键、展开密钥环境变量引用，见 **C15**）；手动脚本改配置也必须直接对目标 `Path(hermes_home) / "config.yaml"` 做 `yaml.safe_load` → 局部改 → `yaml.safe_dump`（先备份）。最省心的做法是用新版包内自带的 `diagnose.py --fix --hermes-home "$HERMES_HOME"`（自动直读直写目标原文件 + 自动备份）。
3. **绝对不要在你自己的回合还没结束时就杀掉/立即重启你正在运行的宿主进程**（例如直接 `systemctl restart hermes-gateway` 或 `taskkill /f /im python.exe` 把你自己所在的 Gateway 杀掉，会导致你这一轮对话以错误中断、用户看不到你的汇报，见 **C16**）。  
   - **systemd Gateway 首选安全方式——排干式 reload**：`systemctl --user reload hermes-gateway`。本机 unit 的 `ExecReload=/bin/kill -USR1 $MAINPID` 会向 Gateway 发 `SIGUSR1`，走**排干重启**：先发完你当前这条回复，Gateway 再自动重启加载新配置，当前回合不中断。这与「运行中禁杀进程」铁律完全一致（SIGUSR1 不是杀进程，是通知其优雅排干后自重启）。
   - **非 systemd 环境兜底**：**先把所有修复做完、验证磁盘配置正确 → 在最终回复里明确告诉用户「需要重启 Hermes 才能生效」并结束当前回合**，再由外部 shell/用户重启；对 gateway 进程发 `SIGUSR1` 前也必须确认当前回合已结束。
   - **桌面面板另算**：桌面「LC」面板 API 跑在 Hermes Desktop 的 `hermes serve` 进程里，reload gateway 对它无效——需要面板生效时必须**重开 Hermes Desktop**。
4. **分清“引擎生效”和“面板生效”是两条独立通道，且跑在两个不同的后端进程里**（这是最常见的认知误区）：
   - **压缩引擎通道**：由 `context.engine: "live_compact"` 触发，按目录名加载，纯引擎层面不强制要求 `plugins.enabled`（但必须不在 `plugins.disabled` 里）；跑在 `hermes-gateway.service`（或 CLI 进程）中。
   - **面板后端 API 通道**（`dashboard/plugin_api.py`）：由 Hermes Web 插件系统挂载，**必须显式写在 `plugins.enabled` 列表里**，否则面板打不开后端数据（404）。在 Hermes Desktop 里，这条 API 跑在 **Desktop 桌面应用的 `hermes serve` 进程**里（前端 `desktop/plugin.js` 也在 Desktop 进程树），**不归 `hermes-gateway.service` 管**——所以只重启/reload gateway 而没重开 Desktop，或者只改了 `plugins.enabled` 没重启 `hermes serve`，面板照样 404（见 C09 / C16）。
   - **统一推荐默认配置**：把 `live_compact` 同时写进 `context.engine` 和 `plugins.enabled`（`plugins.disabled` 不含它），两条通道一起工作、互不矛盾。
5. **Python 源码改动在运行中的进程里不会自动生效**。如果你替用户修改了 `engine.py` / `plugin_api.py` 或更新了插件文件，必须让 Gateway（引擎生效）和 Dashboard/Desktop 的 `hermes serve`（面板 API 生效）重新加载代码。

---

## 1. 第一步：跑自带诊断脚本，拿到精确错误码（30 秒）

本包自带的诊断脚本 `diagnose.py` **只读模式绝不连模型、不改会话历史、不写任何文件**（读取 YAML 需要 `yaml` 模块；`--fix` / `--rollback-to-compressor` 才会在备份后局部修改目标 `config.yaml`）。

先确定你的环境信息：
- `HERMES_HOME`：默认是 `~/.hermes`（Windows 为 `C:\Users\你的用户名\.hermes`），若用户设置了 `HERMES_HOME` 环境变量或在其他 profile 下运行，以实际值为准。**始终显式传 `--hermes-home "$HERMES_HOME"`**，不要依赖默认路径猜。
  - **Python 与 PyYAML**：`diagnose.py` 内置了双层 PyYAML 支持：先由 `_find_yaml_module()` 加载当前解释器或 Hermes venv 中 ABI 匹配的 PyYAML；若当前 shell 的 `python3`（例如 Python 3.14）无法导入 Hermes venv（Python 3.11）的 PyYAML 二进制扩展，脚本会**自动探测带 PyYAML 的外部 Python 解释器并通过子进程委托完成 `yaml.safe_load` / `yaml.safe_dump`**（仍绝不使用有损简易解析器写配置）。**优先直接运行 `python3 "$HERMES_HOME/plugins/live_compact/diagnose.py"`**，不必手动切换解释器或设置 `PYTHONPATH`。只有在整机都找不到任何带 PyYAML 的解释器时，`--fix` 才会安全拒绝写入（不破坏原文件），此时可指定与当前解释器同 Python 版本的 `PYTHONPATH`：
    ```bash
    PYTHONPATH=$(echo "$HOME"/.hermes/hermes-agent/venv/lib/python*/site-packages) \
      python3 "$HERMES_HOME/plugins/live_compact/diagnose.py" --hermes-home "$HERMES_HOME" --json
    ```

### 运行命令

```bash
export HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
# 优先直接用已安装到目标目录里的 diagnose.py（若没有则用解压包根目录的 diagnose.py）
DIAG="$HERMES_HOME/plugins/live_compact/diagnose.py"
[ -f "$DIAG" ] || DIAG="<仓库根目录>/diagnose.py"

# 只读自检（推荐加 --json 便于精确解析）
python3 "$DIAG" --hermes-home "$HERMES_HOME" --json
```

Windows PowerShell（或 pwsh）：

```powershell
$HermesHome = if ($env:HERMES_HOME) { $env:HERMES_HOME } else { "$HOME\.hermes" }
py -3 ".\diagnose.py" --hermes-home "$HermesHome" --json
# 如果 py 不存在，用 python 替代
```

`diagnose.py` 在以下位置之一（优先级从高到低）：
1. `$HERMES_HOME/plugins/live_compact/diagnose.py`（安装后的副本，**随 `install.sh` 一起拷入，最推荐直接用它**）
2. 仓库根目录 `diagnose.py`（例如 `<仓库根目录>/diagnose.py`）
3. `<包解压根目录>/live_compact/diagnose.py`

> 编码提示：脚本已内置强制 `stdout` 为 UTF-8 输出，无论 Windows GBK 终端还是 Linux 终端都可以直接用 UTF-8 解码 `--json` 的 stdout。

### 解读返回的 JSON
- `summary.healthy == true`：没有 ERROR 级问题（可能仍有 WARN 提示，看是否需要处理）。
- `summary.error_count > 0`（或人类可读摘要 `ERROR=0` 之外的非零值）：遍历 `issues` 数组，**针对每个 `code` 去第 3 节找到对应的精确修复步骤**。
- **`platform_toolsets` 相关 WARN 特别注意**：新版 `diagnose.py` 会检查 `platform_toolsets` 下各平台列表是否缺 `context_engine` 并报 WARN（例如 `TOOLSET_MISSING_CONTEXT_ENGINE`）。**看到这类 WARN 不要忽略**（旧版曾漏检导致 `healthy: true` 但模型无工具），直接重跑 `--fix` 即可自动补齐。
- 若需要自动修配置层面的常见问题（`context.engine`、`plugins.enabled`、`plugins.disabled`、`platform_toolsets` 与 `enabled_toolsets` 补 `context_engine`）：

```bash
python3 "$HERMES_HOME/plugins/live_compact/diagnose.py" --hermes-home "$HERMES_HOME" --fix
```

**修复后新版 `--fix` 的保证与行为（与旧版完全不同，务必按此预期）**：
- **直读直写目标原文件**：直接对 `Path(hermes_home) / "config.yaml"` 做 `yaml.safe_load` → 最小局部修改 → `yaml.safe_dump(..., allow_unicode=True, sort_keys=False, width=1000)` 写回。**不再调用 `hermes_cli.config.load_config()` / `save_config()`**，所以不会混入 Hermes 默认键、不会展开 `${...}` 环境变量密钥引用、不会改到 `--hermes-home` 以外的文件（旧版这三类事故见 **C15**）。
- **写前自动备份**：在目标目录下生成 `config.yaml.bak-live-compact-时间戳`。
- **自动修改的范围**：
  1. 设置 `context.engine: "live_compact"`；
  2. 把 `"live_compact"` 加入 `plugins.enabled`，并从 `plugins.disabled` 中移除 `live_compact`；
  3. 给 `platform_toolsets` 下**所有已存在的列表型平台值（含空列表 `[]`）**以及列表型 `enabled_toolsets` 补上 `"context_engine"`。

### 安装后标准生效动作（配合 `--fix` 使用）

完成安装（`bash scripts/install.sh "$HERMES_HOME"`，退出码 0，且确认 `test -f "$HERMES_HOME/plugins/live_compact/__init__.py"` 无多套目录）和 `--fix`、复检 `healthy: true` 后：

```bash
# 1) 让 Gateway 加载新引擎：优先排干 reload，严禁在会话内 systemctl restart（会自杀中断当前回复，见 C16）
systemctl --user reload hermes-gateway
```

```text
2) 让桌面「LC」面板 API 挂载：完全退出并重开 Hermes Desktop（重启其进程树里的 hermes serve）。
   若重开后底部仍无 LC 胶囊，到 Settings ▸ Plugins（或 Capabilities ▸ Plugins）确认 Live Compact 已启用。
```

验收：下一轮模型请求日志出现 `Using context engine: live-compact`（横线是显示标签，`config.yaml` 里写 `live_compact` 下划线是对的）；让 Agent 调用 `live_compact_context` `{"action":"status"}` 返回正常 JSON 即成功。小上下文下 `l2_cuts` 为 0、`read` 小结果不归档是正常阈值行为（见 C07）。

---

## 2. 症状速查表（用户/你观察到的现象 → 根因 → 跳到哪节）

| 现象 | 最可能的根因 | 去看 |
|---|---|---|
| 日志里没有 `Using context engine: live-compact` 或仍是 `compressor` | `context.engine` 写错（写成了横线 `live-compact`、包路径、或者改完没重启） | **C01 / C02** |
| 日志报 `Failed to load context engine 'live_compact'` / 启动后自动回退 `compressor` | 目录多套了一层 `live_compact/live_compact`、文件缺失、Python 语法/依赖报错、被放进了 `plugins.disabled` | **C03 / C04 / C05** |
| 模型说“我没有 `live_compact_context` 这个工具” / 调了报 `Unknown tool` / 自检 healthy 但没工具 | `platform_toolsets` 下某平台显式列表（**含空列表 `[]`**）或 `enabled_toolsets` 列表自定义了但没加 `"context_engine"`（Hermes 只在 toolsets 含 `context_engine` 时注入引擎工具；旧版自检漏查 `platform_toolsets`） | **C06** |
| 插件加载成功，但上下文一直不下降（比如卡在 60K 不动），或 `l2_cuts` 为 0、`read` 小结果不卸载 | 这**不一定是故障**：`read` 类工具默认 <12K token 不归档；L2 小切默认要 `>=48K` 才在轮中启动（轮末门槛默认 2 万）；L3 折叠要看缓存经济学回本；会话可能被面板 Freeze 了 | **C07** |
| 桌面端底部状态栏没有「LC」胶囊 | 桌面插件未 materialize、Desktop 的 `hermes serve` 未重开、被在 Settings / Capabilities ▸ Plugins 里关掉了；或第三方壳不支持 | **C08** |
| 面板/胶囊能看到，但点开报「后端 API 未挂载」、`404`、显示「not in plugins.enabled」；或只重启了 gateway 后依然 404 | `plugins.enabled` 里没加 `"live_compact"`，或**只重启了 gateway 而面板 API 实际跑在 Desktop 的 `hermes serve` 进程里（未重开 Desktop）** | **C09 / C16** |
| 面板上按钮点了没反应，提示「会话尚未产生归档目录」或 `unknown_session_id` | 引擎还没在该会话跑过一次请求（`panel-status.json` 尚未生成），或面板与 Gateway 的 `HERMES_HOME` / `shadow_dir` 不一致 | **C10** |
| 模型 API 报 400（`tool_call` 与 `tool` 消息不配对、role 顺序错误） | 极端边界条件下工具配对被其他插件/hook 破坏 | **C11（立即软回滚）** |
| 面板显示的 token 数与 Hermes 自带状态栏对不上，或显示很大 | 引擎的 `last_prompt_tokens` 是**最近一次模型 API 返回的真实 `usage.prompt_tokens`**（服务端口径），未发生新请求前不会变；刚 `compact` 完需等下一次请求 | **C12** |
| 手动执行 `/compress` 后压缩已完成，但桌面「LC」胶囊的 L4 计数不递增（停在旧值，如 13） | `/compress` 可能跑在一次性临时引擎实例上，计数只留在实例内存，且 `compress()` 未同步刷新面板优先读取的 `panel-status.json` | **C17** |
| L3 邀请一直无成交（`notices_sent` 涨、`l3_folds` 不动），一路滑到 L4 官方压缩 | 新版 L3 经济学判定未到 `due`（`billing_mode` / 价目卡 / `penro_preset`），或邀请只在不在工具链中时（新用户轮/纯文本回合）发出、中间态被跳过；常规档单次上限 4、urgent 8，超限提交也会被拒 | **C19** |
| 模型在没有任何用户输入时“自发行动”、莫名多出一个回合，或把插件的折叠提示当成新任务去执行 | 幽灵请求：旧版本把 `<live_compact_notice>` 作为独立 `role="user"` 消息追加，模型将其当成新的人类指令 | **C18** |
| 磁盘空间暴涨，`~/.hermes/compaction-spine` 很大 | Shadow 归档目录（默认上限 256MB 自动淘汰 `raw-*`/`cut-*`，但 `ingress` 预览卡片和 `fold-*` 保存较久） | **C13** |
| Windows 运行 `install.ps1` 报红字“禁止运行脚本”或乱码报错 | PowerShell 执行策略限制，或用了系统自带 PowerShell 5.1 跑无 BOM 中文脚本 | **C14** |
| `--fix` 或手动改配置后 `config.yaml` 多出几十个默认键（如 73→111）、`${...}` 密钥环境变量占位符变成明文、指定 `--hermes-home` 却改了 `~/.hermes/config.yaml` 或备份错文件 | 旧版 `diagnose.py --fix` 或手动脚本用了 `hermes_cli.config.load_config()` + `save_config()`（读全局合并配置并全量覆写，且默认读写全局 `HERMES_HOME`） | **C15** |
| 让 Agent 自己重启 Gateway 后当前对话突然中断/回复丢失；或重启后对话正常但「LC」面板 404 / 后端 API 不可用 | 会话跑在 `hermes-gateway.service` 里却执行了 `systemctl restart`（自杀式杀掉当前回合）；或面板 API 在 Desktop 的 `hermes serve` 里未重开 / 未加 `plugins.enabled` | **C16** |

---

## 3. 错误码与场景精确修复手册

### C01：`ENGINE_NOT_SELECTED`（`context.engine` 不是 `"live_compact"`）
- **注意**：`context.engine` 填的是**目录名 `live_compact`**（下划线、小写），不是 `engine.name` 的显示标签 `"live-compact"`（横线）。启动日志里打印 `Using context engine: live-compact` 恰恰说明引擎已正确加载，不要把它当成配置值写进 `config.yaml`。
- **首选一键修复**：直接跑新版 `diagnose.py --fix`（直读直写目标文件并自动备份）：
  ```bash
  export HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
  python3 "$HERMES_HOME/plugins/live_compact/diagnose.py" --fix --hermes-home "$HERMES_HOME"
  ```
- **手动 Python 安全修改 YAML（仅在不用 `--fix` 时）**：直接对目标 `Path(hermes_home) / "config.yaml"` 原文件做 `yaml.safe_load` → 局部修改 → `yaml.safe_dump` 写回同一文件（**先 `shutil.copy2` 备份**）：

  ```bash
  export HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
  python3 - <<'PY'
  import os, pathlib, shutil, time
  import yaml

  hermes_home = os.environ.get("HERMES_HOME") or str(pathlib.Path.home() / ".hermes")
  p = pathlib.Path(hermes_home) / "config.yaml"
  backup = p.with_name(f"config.yaml.bak-agent-{time.strftime('%Y%m%d-%H%M%S')}")
  shutil.copy2(p, backup)  # 写前必须先备份

  with p.open("r", encoding="utf-8") as f:
      cfg = yaml.safe_load(f) or {}
  if not isinstance(cfg, dict):
      raise SystemExit(f"配置顶层不是字典，拒绝修改: {p}")

  context_cfg = cfg.get("context")
  if not isinstance(context_cfg, dict):
      context_cfg = {}
      cfg["context"] = context_cfg
  context_cfg["engine"] = "live_compact"  # 只局部修改这一个键

  with p.open("w", encoding="utf-8") as f:
      yaml.safe_dump(cfg, f, allow_unicode=True, sort_keys=False, width=1000)

  with p.open("r", encoding="utf-8") as f:
      check = yaml.safe_load(f) or {}
  print("backup:", backup)
  print("OK, context.engine =", check.get("context", {}).get("engine"), "in", p)
  PY
  ```
  > **⚠️ 严禁用 `from hermes_cli.config import load_config, save_config` 后 `cfg = load_config()` → `save_config(cfg)` 覆写 `config.yaml`**：
  > 1. `load_config()` 会**合并 Hermes 全部默认配置键并展开环境变量引用（`${...}` 密钥占位符变成明文密钥）**，再 `save_config(cfg)` 全量写回会造成**默认键污染（本机实测顶层键从 73 膨胀到 111）与密钥环境变量占位引用丢失**，还把明文密钥落盘进 YAML！
  > 2. `load_config()` / `save_config()` 默认读写**全局 `HERMES_HOME`** 对应的文件，即使你脚本里声明了别的路径，也可能**改错或备份错文件（如指定了别的目录却改了 `~/.hermes/config.yaml`）**。详见 **C15**。
  - 若当前 `python3` 报 `ModuleNotFoundError: No module named 'yaml'`，换 Hermes 自带 Python 或加 `PYTHONPATH`（见第 1 节「Python 解释器」说明），或退而求其次直接对 `config.yaml` 里的 `engine: ...` 那一行做**单行文本替换**（先确认是在 `context:` 块下面），不要用字符串全局替换。
- **验证**：确认备份文件已生成、`context.engine` 为 `"live_compact"`；然后按第 1 节「安装后标准生效动作」安全重载 gateway（`systemctl --user reload hermes-gateway` 排干重启，不要直接 restart）并重开 Hermes Desktop。

---

### C02：`IN_PLUGINS_DISABLED` / 插件被禁用
- **根因**：`plugins.disabled` 列表里含有 `live_compact` 或 `live-compact`。
- **修复**：运行 `python3 "$HERMES_HOME/plugins/live_compact/diagnose.py" --fix --hermes-home "$HERMES_HOME"`（自动从 `disabled` 移除并备份原文件），或手动编辑删掉 `plugins.disabled` 中的对应行。**改完必须安全重载 Gateway**（`systemctl --user reload hermes-gateway` 排干重启，或结束后由外部重启）。

---

### C03：`NESTED_DIR`（多套了一层目录）或 `INSTALL_MISSING_FILE`
- **典型错误结构（错）**：
  ```text
  ~/.hermes/plugins/live_compact/live_compact/engine.py   <-- 多嵌套了一层！
  ```
- **正确结构（对）**：`plugins/live_compact/` 目录下面**直接**就是 `__init__.py`、`engine.py`：
  ```text
  ~/.hermes/plugins/live_compact/
  ├── __init__.py
  ├── engine.py
  ├── archive.py
  ├── cards.py
  ├── plugin.yaml
  ├── diagnose.py
  ├── TROUBLESHOOTING.md
  ├── desktop/plugin.js
  └── dashboard/...
  ```
- **修复（最稳妥，自动备份旧目录）**：在解压仓库根目录（如 `<仓库根目录>`）重新运行安装脚本：
  ```bash
  export HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
  bash scripts/install.sh "$HERMES_HOME"
  echo "exit=$?"
  test -f "$HERMES_HOME/plugins/live_compact/__init__.py" && echo "layout OK"
  ```
  安装脚本会把已存在的目标目录 `mv` 为 `live_compact.bak-时间戳` 再把仓库 `live_compact/` 子目录的内容完整拷入（不多套一层），不修改 `config.yaml`，正常退出码为 `0`。跑完确认 `test -f "$HERMES_HOME/plugins/live_compact/__init__.py"` 通过。

---

### C04：`INIT_KEYWORD_MISSING` 或目录加载器未识别
- **根因**：Hermes 目录扫描器检查 `__init__.py` **前 8192 字节**内是否包含字面字符串 `ContextEngine` 或 `register_context_engine`。如果你自己精简/重写了 `__init__.py` 为 `from .engine import LiveCompactEngine as E`，两个关键字都不含，扫描器会判定“这不是上下文引擎目录”而直接跳过。
- **修复**：恢复官方原版 `__init__.py`（重新跑 `install.sh`），或者确保 `__init__.py` 前 8KB 内保留 `register_context_engine` 字样（原版就是 `ctx.register_context_engine(LiveCompactEngine())`）。

---

### C05：`SELF_TEST_EXCEPTION` / 导入报错 / `NOT_SUBCLASS_OF_HERMES_CE`
- **排查步骤**：
  1. 用**运行 Hermes 的同一个 Python** 执行 `diagnose.py`（不要用系统 python）。
  2. 手动在 Hermes 的 Python 环境中执行导入测试，看真实 traceback：
     ```bash
     cd "${HERMES_HOME:-$HOME/.hermes}/plugins" && python3 -c "import live_compact; e = live_compact.LiveCompactEngine(); print('OK', e.name)"
     ```
  3. 检查是否出现 `SyntaxError`（Python < 3.10 不支持 `str | None` 语法）或 `FileNotFoundError`（`archive.py` 或 `cards.py` 漏拷了）。
  4. 若报 `issubclass` 检查不通过：在 Hermes 的 Python 里跑 `python3 -c "from agent.context_engine import ContextEngine; print(ContextEngine)"` 看看 `ContextEngine` 到底从哪里导出。插件的 `engine.py` 已兼容 `from agent.context_engine import ContextEngine` 失败时回退到 `from agent.context_engine.contract import ContextEngine`；若用户把 `engine.py` 改成了只认第一种 import 的旧写法，恢复原版 `engine.py` 即可。

---

### C06：模型看不到 `live_compact_context` 工具（`TOOLSET_MISSING_CONTEXT_ENGINE`）—— 优先查 `platform_toolsets`！
- **首要检查位置（本机实机最容易漏掉的一点！）**：不要只查 `enabled_toolsets`！很多用户的 `enabled_toolsets` 根本没写（或为 `null`），但 `config.yaml` 里写了 **`platform_toolsets:`**（例如 `cli`、`desktop`、`telegram` 等平台各自配了列表，**甚至是空列表 `[]`**），Hermes 就会按该平台显式列表决定工具集，从而把 `context_engine` 工具集挡在外面。
  - **旧版自检盲区（已在新版修复）**：旧版 `diagnose.py` 只检查 `enabled_toolsets`、漏检 `platform_toolsets`，结果 **`healthy: true`、0 ERROR，但模型就是看不到 `live_compact_context` 工具**！新版 `diagnose.py` 已新增 `platform_toolsets` 缺 `context_engine` 的 WARN 检查，并且 `--fix` 会自动补齐。

**一键自动修复（首选，直接复制执行）**：

```bash
export HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
python3 "$HERMES_HOME/plugins/live_compact/diagnose.py" --fix --hermes-home "$HERMES_HOME"
python3 "$HERMES_HOME/plugins/live_compact/diagnose.py" --hermes-home "$HERMES_HOME"
```

修复后执行 `systemctl --user reload hermes-gateway`（排干重启）或重开 CLI 会话，再让模型调 `live_compact_context` `{"action":"status"}` 验证。

- **根因（源码确认）**：
  1. `agent/agent_init.py:1890-1894`：只有当 `agent.enabled_toolsets` 为 `None`（未限制）或列表中包含字符串 `'context_engine'` 时，Hermes 才注入 `context_compressor.get_tool_schemas()` 的工具（即 `live_compact_context`）。
  2. `hermes_cli/tools_config.py:335-345`：`platform_toolsets` 下某平台只要是**显式列表值（含空列表 `[]`）**，Hermes 就按该平台列表来决定启用哪些工具集；列表里没有 `"context_engine"` 时，`context_engine` 工具集就不会注入到该平台。
- **影响范围（注意区分）**：
  - **不受影响**：L1 入站归档、L2 本地小切、L4 官方大压缩（引擎内部自动做，不需要模型调工具）；所以日志里能看到 `Using context engine: live-compact`、上下文也在压，但模型没有工具可用。
  - **受影响**：模型无法主动调 `live_compact_context(action="read")` 回读归档原文，也没法响应 L3 折叠邀请执行 `fold`（L3 邀请发了也白发）。
- **手动修复写法（不用 `--fix` 时）**：打开目标 `$HERMES_HOME/config.yaml`（**直接编辑该文件文本，或用 `yaml.safe_load`/`yaml.safe_dump` 对该文件局部改并先 `cp -p` 备份，严禁 `load_config()+save_config()`**），**给 `platform_toolsets` 下每个已是列表的值（包括空列表 `[]`）以及顶层（或 `agent` 下若存在）的列表型 `enabled_toolsets` 精准加上 `"context_engine"`，同时保留列表中原有的其他项**：
  ```yaml
  enabled_toolsets:            # 仅当原本是列表时保留并补上 context_engine；若原本不存在/为 null 则不用动
    - context_engine
    # ... 保留你原本的其他工具集

  platform_toolsets:
    cli:                       # 原本是列表就保留原项并加 context_engine
      - context_engine
      # ... 该平台原有的其他工具集
    desktop:
      - context_engine
      # ... 该平台原有的其他工具集
    telegram:                  # 原本即使是空列表 []，只要有列表就要补 context_engine
      - context_engine
      # ... 该平台原有的其他工具集
  ```
- **为什么不优先建议把 `platform_toolsets` 设为 `null` 或 `enabled_toolsets: null`**：把列表改成 `null`（或删除该键）确实也能解除限制，但那会**改变该平台/全局所有工具集的继承与白名单行为**（用户原本精心裁剪的工具权限会被放开），副作用大。**优先推荐上面的精准加法：只在现有列表里加 `"context_engine"` 一项，其他一概不动。**

---

### C07：“插件加载了，但上下文 token 没有降到很低”（最常见误解！）
先让用户明白 Live Compact 的工作哲学是**「省钱、保前缀缓存，而不是无脑把上下文压到最小」**。以下情况**属于正常设计，不是 bug**：
1. **`read` 工具输出在 12,000 token 以内默认保留原文**：
   模型主动读源码/文档是为了推理，12K 以内直接留原文避免频繁回读；只有 `read` 结果 >12K token 才 L1 归档。其它非 read 工具（如 `bash`/`grep`）默认动态阈值约 1,300~12,000 token 就归档。如果你测试时 `read` 了一个 3,000 字符（约 1,000 token）的文件，它**本来就不会被 L1 归档**。
2. **L2 本地小切（`Spine extract.`）有触发门槛**：
   - 默认 `l2_min_tokens: 48000`（轮中需上下文 ≥4.8 万 token 才切，且单次净省需 ≥8,000、保留最近 `keep_rounds: 3` 轮、刀口必须在已有卡片右边单调右移）；
   - 轮末 drain 默认 `l2_turn_end_min_tokens: 20000`（一轮结束后超过 2 万且找到符合条件的干净工具轮才切）。小对话上下文只有几千 token 时，L2 本来就不该切。
3. **L3 阶段折叠（`<live_compact_notice>`）按缓存经济学回本才发**：
   默认门槛不是写死 12000：未显式配置 `min_fold_saving` 时按可用窗口 `usable = threshold_tokens` 缩放，`min_relief = min(0.20*usable, clamp(12000, 32000, 0.04*usable))`（200k 窗 12,000；1M 窗 32,000），且常规档还要过占位门槛 `latest >= min(0.45*usable, 96000, 16000+0.08*usable)`，并有 `fold_cooldown_calls: 8` 次调用冷却；fold 成功后还有 `post_fold_gap_calls: 8` 静默期。模型自己判断不想折不算故障。
4. **会话被面板 Freeze 了**：运行 `diagnose.py` 查看是否报 `SESSION_FROZEN_BY_PANEL`；或者在 `<shadow>/<session>/panel-overrides.json` 中检查 `"freeze": true`。
5. **想调得更激进**（用户明确要求更早、更狠地压时，才推荐改这些，不要擅自调）：
   - `context.live_compact.l2_min_tokens: 24000`（降低轮中小切门槛）
   - `context.live_compact.min_fold_saving: 4000`（降低 L3 折叠邀请门槛）
   - `context.live_compact.ingress_min_tokens: 2000`（抬高/降低普通归档下限——注意 `ingress_min_tokens` 是**抬高**下限的保护参数，想多归档非 read 工具应该调低而不是调高！）

---

### C08：Hermes Desktop 底部看不到「LC」胶囊
按顺序排查：
1. **确认桌面端身份**：桌面插件机制（`@hermes/plugin-sdk`、运行时 `plugin.js`）是 **Hermes 官方 Desktop（NousResearch/hermes-agent 仓库下的 `apps/desktop`，Electron）及官方 Webapp** 的功能。如果用户用的是第三方桌面壳（如独立的 Hermes Studio 项目、或较老的纯 TUI 终端），它们不支持 `desktop-plugins` 运行时插件。
   - **替代方案**：即使不支持桌面面板，压缩引擎在 TUI / CLI / Gateway 下照常工作！也可以用 **Web 仪表盘（Dashboard）** 查看（见 C09 开启 `/live-compact` 页面）。
2. **检查桌面插件文件是否就位**：
   - 检查 `$HERMES_HOME/plugins/live_compact/desktop/plugin.js` 是否存在；
   - 官方桌面端会自动把 `plugins/<包名>/desktop/plugin.js` 复制物化到 `$HERMES_HOME/desktop-plugins/live_compact/plugin.js`（旁边会生成一个 `.hermes-package.json` 标记文件）。如果用户没装到 `plugins/` 而是手动拷的，直接拷一份：
     ```bash
     mkdir -p "${HERMES_HOME:-$HOME/.hermes}/desktop-plugins/live_compact"
     cp <仓库根目录>/live_compact/desktop/plugin.js "${HERMES_HOME:-$HOME/.hermes}/desktop-plugins/live_compact/plugin.js"
     ```
   - **版本兼容**：部分版本只认 `plugin.runtime.js`（如果 `plugin.js` 没被识别，可将同名文件同时复制一份命名为 `plugin.runtime.js` 试一下，当前桌面端 `contrib/plugins.ts` 同时支持 `plugin.{js,ts,tsx}`）。
3. **检查 Hermes 的插件启用开关（极易遗漏！）**：
   Hermes Desktop 在菜单 **Capabilities ▸ Plugins**（或 **Settings ▸ Plugins**）里有前端插件的独立启用/禁用列表，开关状态保存在本地 localStorage（`hermes.plugins.*`）。如果用户之前禁用过，重新启用它并重启桌面端。
4. **检查桌面端开发者控制台报错**：让用户打开 Desktop 的 DevTools Console 过滤 `[plugins]` 或 `live_compact`，看是否有 `unsupported import`（只能是 `@hermes/plugin-sdk`、`react`、`react/jsx-runtime`、`react/jsx-dev-runtime`）或语法报错。

---

### C09：面板报 404 / 「后端 API 未挂载」/ `not in plugins.enabled` / 只看到胶囊但面板没数据
- **先分清两个后端进程（核心认知）**：
  - **`hermes-gateway.service`（Gateway 进程）**：管对话循环、`context.engine` 压缩引擎、`live_compact_context` 工具。重启或 reload 它只影响对话引擎。
  - **Hermes Desktop 的 `hermes serve` 进程（Dashboard / Web 后端进程）**：管 `/api/plugins/live_compact/...` 面板后端 API（`dashboard/plugin_api.py`）；同时桌面胶囊的前端 `desktop/plugin.js` 也跑在 **Desktop 桌面应用进程树**里。
  - **因此典型实机现象**：只执行了 `systemctl --user reload hermes-gateway`（或 restart gateway）而**没有重开 Hermes Desktop** → 对话压缩已经生效，但「LC」面板点开后报 404 / 提示后端 API 不可用，或者胶囊根本没刷新出来。
- **修复步骤（按顺序做）**：
  1. **确认 `plugins.enabled` 包含 `"live_compact"`**（推荐默认加入，消除旧文档矛盾；纯引擎通道虽不强制要求它，但面板后端 API 必须靠它挂载）：
     ```yaml
     context:
       engine: "live_compact"
     plugins:
       enabled:
         - "live_compact"
       disabled: []
     ```
     可直接运行自动修复（写前自动备份原文件）：
     ```bash
     python3 "$HERMES_HOME/plugins/live_compact/diagnose.py" --fix --hermes-home "$HERMES_HOME"
     ```
     > 注意区分：`plugins.enabled` 用下划线 `live_compact`；若写成横线 `live-compact` 会报 `ENABLED_WRONG_SPELLING` WARN，也要一并改成 `live_compact`。
  2. **确认重开了正确的进程**：
     - 改完 `plugins.enabled` 后，**完全退出并重开 Hermes Desktop**（让其进程树中的 `hermes serve` 后端重启，重新扫描并挂载插件路由），同时刷新/重载桌面插件前端。
     - 如果你用的是独立 Web Dashboard / 单独的 `hermes serve` 服务，重启对应的 Dashboard / `hermes serve` 进程（不是只重启 gateway）。
     - 补充机制说明：Hermes 对已在 `plugins.enabled` 里的插件支持首请求热挂载 `_try_hot_mount_plugin_api`，但前提是该后端进程的 `plugins.enabled` 配置缓存已经刷新；**刚把 `live_compact` 加进 `plugins.enabled` 时缓存里还没有它，最稳妥就是直接重开 Desktop / `hermes serve`**。
  3. **若重开后仍报 404，验证后端是否挂载**：在本机 loopback（或带上 dashboard 认证）请求 `/api/plugins/live_compact/status`：
     ```bash
     curl -sS -i http://127.0.0.1:9119/api/plugins/live_compact/status | head -n 20
     ```
     （端口以你的 `hermes serve` 实际监听端口为准，可用 `ss -ltnp | grep hermes` 查看。）
  4. **若底部连胶囊都没有**：重开 Desktop 后到 **Settings ▸ Plugins**（或 **Capabilities ▸ Plugins**）确认 **Live Compact** 已启用；再检查 `$HERMES_HOME/plugins/live_compact/desktop/plugin.js` 是否存在（见 C08）。
- **安全策略背景**：Hermes 官方安全机制（GHSA-mcfc-hp25-cjv7）规定：**用户插件目录下 `dashboard/plugin_api.py` 里的 Python 代码只有在 `plugins.enabled` 白名单里才会被 Web 后端导入执行**。只设置 `context.engine` 不足以挂载 API。
- **目录名一致性检查**：确认 `dashboard/manifest.json` 里的 `"name"` 是 `"live_compact"`（与 `plugin.js` 里的 `id: 'live_compact'` 一致），这样后端路径固定是 `/api/plugins/live_compact/...`。

---

### C10：面板按钮报「会话尚未产生归档目录」或「`unknown_session_id`」
- **原因 A（会话还没跑）**：引擎只有在该会话第一次执行 `select_context`（即发一条消息给模型）后才会创建 `<shadow>/<session>/` 目录并写入 `panel-status.json` 和 `state.json`。解决方法：让用户在目标会话里随便发一条消息跑一轮，再点面板按钮。
- **原因 B（进程路径不一致）**：Gateway（跑引擎的进程）和 Dashboard（跑面板 API 的进程）不在同一台机器，或者两边的 `HERMES_HOME` / `context.live_compact.shadow_dir` 指向了不同的目录。
  - 检查两边 `env` 里的 `HERMES_HOME`，以及 `config.yaml` 里 `context.live_compact.shadow_dir` 是否一致。
  - 如果引擎在远程机 A 上跑，而桌面端面板 API 被请求到了本机 B 的 Dashboard，跨机没有共享文件系统是读不到 `panel-status.json` 的（此时应确认桌面端连接到的是哪个后端连接 `connection`，让 Dashboard 跑在引擎所在的远端机上）。

---

### C11：模型 API 返回 400 消息格式/工具配对错误
- **设计保护**：插件的 `select_context` 内部在每次返回前都会调用 `has_valid_tool_pairing()` 严格校验 OpenAI 工具调用配对，发现不配平会自动回退到只做 L1 的安全列表（或 `None`），理论上不会把错配列表发给模型。Hermes 宿主在 `select_context` 之后还会跑自己的 request sanitizer。
- **如果仍然遇到 400**（例如和其它修改消息的中间件、pre_llm_call hook 冲突）：
  1. **立即执行软回滚**（秒级恢复，绝不丢历史）：
     ```bash
     python3 "${HERMES_HOME:-$HOME/.hermes}/plugins/live_compact/diagnose.py" --rollback-to-compressor --hermes-home "${HERMES_HOME:-$HOME/.hermes}"
     ```
  2. 让用户重启当前会话（或新开会话测试）。因为插件从不改数据库，回滚到 `compressor` 后下一轮 API 请求立即使用完整原始消息，400 会立刻消失（如果**回滚后仍然 400**，说明问题根本不是本插件引起的，而是原始会话里已有的脏消息或其它 hook 导致的，应转向排查其它插件）。
  3. 把报错请求的模型名、`provider`、HTTP 状态码和具体报错文本保存下来发给插件作者。

---

### C12：面板上的 token 数“不准确”或“不往下掉”
向用户解释两个口径差异：
- Hermes 自带的状态栏 token 占用显示的是当前估计值/上次值；
- Live Compact 面板上的 `last_prompt_tokens` 来自**最近一次真实模型 API 响应上报的 `usage.prompt_tokens`**（上游计费口径，最准）。在你点击面板的那一刻，它显示的是**上一次模型请求的输入大小**，不会随着你还没发送的草稿或刚落盘的磁盘卡片实时重算——**下一次模型请求发出并返回 usage 后，它就会自动更新成压缩后的新数值**。

---

### C13：Shadow 归档磁盘占用清理
默认归档根目录：`$HERMES_HOME/compaction-spine/shadow/`（可用 `context.live_compact.shadow_dir` 修改）。
- 插件自带容量闸门（默认 `shadow_max_mb: 256`，超限优先按修改时间从旧到新淘汰 `raw-*` 和 `cut-*`）。
- **安全清理旧归档的方法**：先确认哪些会话已经不用了，直接删除对应的**整个会话子目录**（如 `shadow/<session_id>/`）即可，因为压缩卡片只在当前会话引用自己的指针，不会影响别的会话，更不影响 Hermes 原始数据库。
  - 唯一注意：如果你删掉了一个**仍在活跃使用**的会话的归档目录，那个会话上下文里的旧预览卡片再凭指针 `read` 时就会提示找不到归档（但不影响模型继续聊）。因此只删已完成、确定不再回读的老会话目录。

---

### C14：Windows 专属问题
1. **执行策略报错**（`...install.ps1 cannot be loaded because running scripts is disabled`）：
   用显式 Bypass 调用：
   ```powershell
   powershell -NoLogo -NoProfile -ExecutionPolicy Bypass -File ".\scripts\install.ps1"
   ```
2. **Windows 自带 PowerShell 5.1 解析中文脚本报错**：`scripts/install.ps1` 为 UTF-8 无 BOM 编码，Windows PowerShell 5.1 可能按 GBK 误读中文字符导致语法报错。解决：
   - 优先用 **PowerShell 7（命令 `pwsh`）** 运行；
   - 或者不运行脚本，直接在 PowerShell 里手动拷贝（和安装脚本效果完全一样）：
     ```powershell
     $src = "C:\你的解压目录\hermes-live-compact\live_compact"
     $dst = "$HOME\.hermes\plugins\live_compact"
     New-Item -ItemType Directory -Force -Path $dst | Out-Null
     Copy-Item -Path "$src\*" -Destination $dst -Recurse -Force
     ```
     拷贝完同样可以用 `python diagnose.py` 自检文件是否完整。

---

### C15：`diagnose.py --fix` 或手动改配置后 `config.yaml` 多出几十个默认键 / `${...}` 密钥占位符变成明文 / 指定 `--hermes-home` 却改到了 `~/.hermes/config.yaml`（或备份错了文件）

- **典型症状（本机真实踩坑案例）**：
  - 跑完旧版 `diagnose.py --fix` 或某段“帮你改配置”的 Python 脚本后，原本干净的 `config.yaml` **顶层键从 73 个膨胀到 111 个**（多出几十个 Hermes 默认键）；
  - 原本写的 `${OPENAI_API_KEY}`、`${...}` 等**环境变量密钥占位引用被展开成了真实明文密钥**写进 YAML，或有安全清洗的字段格式被改变；
  - 明明命令里传了 `--hermes-home /其他/路径/.hermes`，结果 `/其他/路径/.hermes/config.yaml` 没变化，反而是 **`~/.hermes/config.yaml` 被改了**，或者备份文件生成到了错误的目录。
- **根因（旧版实现缺陷）**：
  1. 旧版 `diagnose.py --fix` 及很多 Agent 即兴写的脚本调用了 `from hermes_cli.config import load_config, save_config`，执行 `cfg = load_config()` 再 `save_config(cfg)`。`load_config()` 返回的是**合并了全部默认配置并展开环境变量引用后的内存全量字典**，`save_config(cfg)` 把这个膨胀字典**整体全量覆写**回磁盘，造成默认键污染、注释/原有格式丢失、密钥占位符丢失。
  2. `hermes_cli.config.load_config()` 和 `save_config()` **默认读写的是进程环境全局 `HERMES_HOME` 对应的配置文件，而不是脚本里拼出来的 `Path(hermes_home) / "config.yaml"`**。所以脚本里即使备份了 `Path(hermes_home) / "config.yaml"`，真正被 `save_config` 改写的却可能是默认 `~/.hermes/config.yaml`——**改错文件 + 备份错文件同时发生**。
- **即时恢复方法（先恢复现场，再重新正确配置）**：
  1. 先确认被改坏的到底是哪份 `config.yaml`（检查 `--hermes-home` 指定目录和默认 `~/.hermes` 两处），找出修改前生成的干净备份：
     - `diagnose.py` 自动备份：目标目录下的 `config.yaml.bak-live-compact-*`（**按修改时间核对，选改动之前那一份**）；
     - 手动备份：`config.yaml.bak-before-fix-*`、`config.yaml.bak-agent-*` 等。
  2. 查看各备份的顶层键数量或内容，确认哪份是未被污染的原件，然后**用备份原样覆盖回对应目录的 `config.yaml`**（先给当前坏文件再留一份 `.corrupted` 副本备查）：

     ```bash
     export HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
     cd "$HERMES_HOME"
     ls -lt config.yaml.bak-*        # 按时间核对，挑出改动前的干净备份
     cp -p config.yaml config.yaml.corrupted-before-restore   # 留档当前坏文件
     # 把下面路径换成你确认过的干净备份文件名：
     cp -p "$HERMES_HOME/config.yaml.bak-live-compact-20261229-120000" "$HERMES_HOME/config.yaml"
     # 若发现是 ~/.hermes/config.yaml 被误改而你的目标目录不是 ~/.hermes，也要对 ~/.hermes 下对应备份做同样的恢复（仅当用户授权操作该目录时）
     ```
  3. 确认已恢复：对比备份与恢复后文件一致（`cmp`），并用 `grep '\${' "$HERMES_HOME/config.yaml"` 确认 `${...}` 密钥占位符回来了。
- **正确做法（防止再犯）**：
  - **首选直接用修复后的新版 `diagnose.py --fix --hermes-home "$HERMES_HOME"`**：新版已废弃 `load_config()+save_config()`，改为**直接对目标 `Path(hermes_home) / "config.yaml"` 原文件做 `yaml.safe_load` → 最小局部修改 → `yaml.safe_dump` 写回**，并在写前自动在**同一目录**备份 `config.yaml.bak-live-compact-时间戳`。因此不会混入默认键、不展开 `${...}` 环境变量引用、绝不写到 `--hermes-home` 以外的文件。
  - **手动改配置时**：
    - 要么直接用编辑器只改目标 `$HERMES_HOME/config.yaml` 文本里的那几行；
    - 要么按本手册 **C01** 的安全代码模板：先 `shutil.copy2` 备份目标文件 → 对该文件 `yaml.safe_load` → 只改所需键 → `yaml.safe_dump(cfg, f, allow_unicode=True, sort_keys=False, width=1000)` 写回**同一个文件**。
    - **永远不要用 `load_config()` 读出来再 `save_config()` 整体覆写用户的 `config.yaml`。**

---

### C16：让 Agent 自己重启 Gateway 后当前对话突然中断/回复丢失，或者重启后对话正常但「LC」面板报 404 / 提示后端 API 不可用

- **典型症状**：
  - **场景 1（对话自杀中断）**：用户让 Agent 自己安装并重启 Hermes，Agent 执行了 `systemctl --user restart hermes-gateway`（或 `systemctl restart hermes-gateway`、`kill` Gateway PID），结果当前回合说到一半突然中断、用户界面上这条回复丢失或报错。
  - **场景 2（对话正常但面板 404）**：Gateway 重启后，新对话能跑、`Using context engine: live-compact` 日志也有了，但桌面底部「LC」面板点开报 404 / 「后端 API 不可用」，或者底部干脆没有 LC 胶囊。
- **根因（两个后端进程 + 自杀式重启机制）**：
  - **场景 1 根因**：当前 Agent 会话本身就跑在 `hermes-gateway.service` 进程里。执行 `systemctl restart` 会**立刻终止旧进程及其正在处理的当前回合**，根本不会等你把最终汇报发出去——相当于“自己动手掐断自己的喉咙”。这也违背了第 0 节铁律第 3 条「运行中禁杀进程」。
  - **场景 2 根因**：桌面「LC」面板的前端 `desktop/plugin.js` 和后端 API 进程（Desktop 拉起的 **`hermes serve`**）都跑在 **Hermes Desktop 桌面应用进程树**里，**不归 `hermes-gateway.service` 管**。只重启或 reload gateway **完全不会重启 `hermes serve`**，所以：
    1. `hermes serve` 还没重新加载 `plugins.enabled` / 挂载 `dashboard/plugin_api.py` 路由；或
    2. 配置里 `plugins.enabled` 根本没加 `live_compact`（旧 README 曾误导说“不需要加 `plugins.enabled`”），导致 `plugin_api.py` 按安全白名单规则不挂载。
- **解决方法**：
  1. **场景 1 已经发生了怎么补救**：
     - 插件文件和 `config.yaml` 的修改**在磁盘上已经生效**，Gateway 被杀后 systemd 会自动拉起新进程并加载新引擎。
     - **让用户重新发送刚才那条消息（或发一句“继续”）**，新 Gateway 进程就能正常回复。不要慌，历史对话存在数据库里并未丢失。
     - **以后正确的安全重启姿势（首选排干式 reload）**：
       ```bash
       # 安全：向 Gateway 发 SIGUSR1（unit ExecReload=/bin/kill -USR1 $MAINPID），排干等待当前回合回复发完后再自动重启
       systemctl --user reload hermes-gateway
       ```
       `reload` 走 `SIGUSR1` 优雅排干：先把当前这条回复完整发给用户，然后 Gateway 再自动重启加载新配置，**当前回合不会中断**。这与「运行中禁杀进程」铁律一致（它不是 kill，是优雅重载信号）。
     - **非 systemd 环境（无 `systemctl --user`）**：不要强行在回合内杀进程。先把配置改好、磁盘验证无误，**在最终回复里告知用户并结束当前回合**，由外部 shell / 用户手动重启 Gateway；若要对 gateway 进程发 `SIGUSR1`，同样必须先确认当前回合已结束。
  2. **场景 2 解决面板 404 / 无胶囊**：
     - 确认 `$HERMES_HOME/config.yaml` 里 `plugins.enabled` 包含 `"live_compact"`（且 `plugins.disabled` 不含它；可直接跑 `diagnose.py --fix --hermes-home "$HERMES_HOME"` 自动补齐并备份）：
       ```bash
       python3 "$HERMES_HOME/plugins/live_compact/diagnose.py" --fix --hermes-home "$HERMES_HOME"
       ```
     - **完全退出并重开 Hermes Desktop**（关键一步！让 Desktop 进程树里的 `hermes serve` 重新启动并挂载 `/api/plugins/live_compact/...` 路由）。只 reload gateway 不能代替这一步。
     - 重开 Desktop 后若底部仍无「LC」胶囊：到 **Settings ▸ Plugins**（或 **Capabilities ▸ Plugins**）确认 **Live Compact** 已启用，必要时按 C08 检查 `$HERMES_HOME/desktop-plugins/live_compact/plugin.js` 物化文件。
     - 若面板能打开但提示「尚未收到引擎状态」：在目标会话里发一条消息让引擎跑一轮（生成 `panel-status.json`），见 **C10**。

---

### C17：手动 `/compress` 后胶囊 L4 计数不递增（停在旧值，如 13）

- **现象**：用户手动执行 `/compress` 后，压缩本身已完成，但桌面底部「LC」胶囊上的 L4 计数仍停在旧值（如 13，未变为 14），看起来像 `/compress` 没有生效。
- **根因（临时实例 + 面板优先读 `panel-status.json`）**：
  1. 手动 `/compress` 的压缩可能跑在一次性临时引擎实例上：若 L4 计数只记在该实例的内存里，实例用完即弃，计数就丢了；
  2. 桌面面板优先读 `<shadow>/<session_id>/panel-status.json`，而旧版 `compress()` 完成后不刷新这个文件，于是面板继续显示刷新前的一份旧状态，计数短暂（或看起来长期）滞后。
- **修复后预期行为**：
  - L4 计数按会话目录落盘到 `<shadow>/<session_id>/` 下的持久状态，不依赖临时引擎实例存活；
  - `compress()` 完成后同步刷新同目录的 `panel-status.json`。
  - 因此手动 `/compress` 后，胶囊 L4 计数应立即递增（如 13→14），无需等待下一轮模型请求才更新。
- **排查 / 验证**：
  1. 确认运行的是含该修复的插件版本，且引擎已重新加载（gateway 排干 reload 或重开 CLI / 会话）；
  2. 核对 `<shadow>/<session_id>/panel-status.json` 中 L4 计数与文件更新时间是否随 `/compress` 同步变化，并确认面板与引擎的 `HERMES_HOME` / `shadow_dir` 一致（见 **C10**）；
  3. 若 `panel-status.json` 已更新、胶囊仍未变，再按 **C08 / C09** 查面板前端与 `hermes serve` 进程，不要误判为 `/compress` 未执行。

---

### C18：幽灵请求——模型把插件提示当成新的人类指令

**现象**：没有用户输入时模型“自发行动”：莫名多出一个回合、重复执行上一轮任务、或把折叠提示当成新任务去执行。请求里多出一行 `role="user"` 的 `<live_compact_notice>`，而用户根本没发过。

**根因**：旧实现把 L3 折叠邀请作为**独立的 `role="user"` 消息**追加到请求尾部。模型无法区分“插件提示”与“人类新指令”，于是把提示当成新任务执行——这就是幽灵请求（ghost directive）。它还会打断 OpenAI / Anthropic 的消息配对与前缀缓存（新增一行即重写整个尾部前缀）。

**根治（已在当前版本实现，`engine.py:_attach_notice_to_tail`）**：

- notice **永不**作为独立 user 行追加；只合并进尾部已有的 `tool` 或 `user` 消息（`base + "\n\n" + notice`），消息数、tool 配对、OpenAI / Anthropic 线格式全部不变；
- 合并时清除 `api_content` 旁路字段，避免线上传输旧内容；
- 尾部是 `assistant` 消息（或未知 role）时**本轮直接跳过** notice（宁可不提示，也不制造幽灵行）；
- notice 文本内明确标注“这不是用户消息 / 不是新指令”，且折叠是可选邀请。

**验证**：

- `tests/test_anti_ghost_notice.py` 与 `tests/test_live_compact.py` 的 L3 用例断言：投影消息数与原消息数相同、notice 合并在最后一条消息内、没有独立 user 行；
- 实测：任意一轮请求里若看到独立的 `<live_compact_notice>` user 行，说明引擎版本过旧或 notice 被其他 hook 重新拆行——升级引擎并 reload Gateway 即可。

### C19：L3 邀请无成交 / L4 触发（新经济学与邀请时机）

- **现象**：`notices_sent` 持续增加但 `l3_folds` 长期为 0，上下文一路涨到 L4 官方压缩；或明明占用不低却迟迟不见 L3 邀请。
- **先分清是不是“不该发”**：L3 常规档现在按 **rate 版经济学**判定（`economics: "penro"`，`c_fix` / `kRt` / `rent` / 回本），不是一到占用就发。先用 `live_compact_context(action="status")` 看 `notices_sent` 与 `l3_folds`，再按下面顺序查：
  1. **`billing_mode`**：默认 `metered` 按内置价目快照计费；误设 `flat` 时边际价为 0、`rent = 0`，常规档**永不触发**，只剩 urgent 档——本地/包月场景改 `local`（本地时间成本费率卡，L2/L3 照常）或 `metered`，不要用 `flat` 期望常规折叠；
  2. **价目卡**：模型未列价或标价过低时常规档难回本，用 `price_overrides` 按模型名覆盖 `[input, cache_read, output]`（USD/1M）；本地模型检查 `local_power_kw` / `local_kwh_price_usd` / `local_depreciation_usd_per_hour` / `local_prefill_tok_s` / `local_decode_tok_s` / `cache_read_speed_ratio` / `cache_write_multiplier` 是否与实测接近（默认约 `[0.085, 0.0085, 2.12]` USD/1M）；
  3. **`penro_preset`**：`latest`（默认）不做归档 miss 衰减；若反复回读已折叠归档仍不发邀请，先确认不是 `experimental` 的衰减在收紧门槛，必要时切回 `latest`；
  4. **邀请时机**：邀请只在**不在工具链中**时发出（新用户轮开始 / 纯文本最终回合），工具调用中间态直接跳过（不发、不计数）；一步一邀请，被忽略后冷却按 2 倍退避（上限 32 次调用）。若会话一直停留在工具链中间态，属预期行为，等新用户轮/纯文本回合再看；
  5. **批次上限**：常规档单次 `changes` 上限 4、urgent 档 8，`retry` 继承原 grant 档位；超限提交会被拒并提示上限——分批提交或等 urgent 档，不要反复用同一批超限提交。
- **验证**：调好 `billing_mode` / 价目后，下一新用户轮/纯文本回合应能看到 `<live_compact_notice>`（合并在尾部消息内，非独立 user 行）；`status` 里 `notices_sent` 增长且 `l3_folds` 开始递增即恢复正常。仍无邀请时先按 **C07** 排查 Freeze / 阈值，再考虑调低 `min_fold_saving` 或 `usable_window_cap` 提前门槛（不动 L4 阈值）。

## 4. 三档安全回滚 SOP（Agent 在无法快速定位时按此保命）

### 档位 A：软回滚到官方压缩器（推荐，首选）
保留插件文件，只把引擎切回官方，**用户对话上下文 100% 立即恢复原文**（下一轮请求生效，重启后稳定）：
```bash
export HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
python3 "$HERMES_HOME/plugins/live_compact/diagnose.py" --rollback-to-compressor --hermes-home "$HERMES_HOME"
# 然后用排干 reload 安全生效（不要在当前会话里直接 restart 自杀）：
systemctl --user reload hermes-gateway
```
若非 systemd 环境，执行后告诉用户在当前回合结束后重启 Hermes Gateway / 重开 CLI，下一轮对话即使用 Hermes 原生压缩，历史数据无损（`diagnose.py --rollback-to-compressor` 直接改目标 `config.yaml` 原文件并自动备份，不污染默认键）。

### 档位 B：保留引擎挂载但临时关闭四层压缩动作
如果用户想保留面板在线以便你继续查日志/统计，但不希望它继续改上下文投影：
- 通过面板 API `POST /api/plugins/live_compact/control` body `{"action": "disable"}`；或
- 手动在对应会话的 `<shadow>/<session>/panel-overrides.json` 写入 `{"freeze": true, "overrides": {"enabled": false}}`。  
（`read` 回读仍然可用，下一轮请求立即恢复未压缩的原始消息视图。）

### 档位 C：彻底卸载（用户明确要求不用了）
1. 先把 `config.yaml` 的 `context.engine` 改回 `"compressor"`（必须先做这一步，否则重启后会报找不到引擎）；
2. 从 `config.yaml` 的 `plugins.enabled` 移除 `"live_compact"`（可选）；
3. 移走或删除插件目录：
   - `$HERMES_HOME/plugins/live_compact/`
   - `$HERMES_HOME/desktop-plugins/live_compact/`（桌面端物化副本，删源后未自动清理的话手动删）
   - 在 Hermes Desktop 的 `Capabilities ▸ Plugins` 里若还有残留条目，禁用/移除即可。
4. 归档目录 `$HERMES_HOME/compaction-spine/shadow/` 可保留备查，或确认后删除。

---

## 5. 修复完成后给用户的标准汇报模板

修完后，请**按以下结构**向用户汇报（不要只说“修好了”，要说清重启步骤）：

1. **问题根因**：一句话说明是哪个错误码/配置项导致的（例如：`context.engine` 写成了横线 `live-compact`，而目录名是下划线 `live_compact`，导致 Hermes 加载失败自动回退到了官方 `compressor`）。
2. **已执行的操作与备份**：列出你改了什么，并明确写出 `config.yaml` 备份文件的完整路径（例如 `~/.hermes/config.yaml.bak-live-compact-20261229-...`）。
3. **自检结果**：粘贴 `diagnose.py` 摘要行（如 `ERROR=0, WARN=0` 或剩余的非阻塞 WARN 解释）。
4. **让新配置安全生效（区分 Gateway 与 Desktop）**：
   - **Gateway（对话引擎）**：优先执行排干式 `systemctl --user reload hermes-gateway`（SIGUSR1 会等你当前回复发完再重启，不要 `systemctl restart` 自杀，见 C16）；非 systemd 环境则明确告诉用户「请您在方便时重启一下 Gateway / 重开 CLI」。
   - **桌面「LC」面板（后端 API + 胶囊）**：请用户**完全退出并重开 Hermes Desktop**（或自行重开，因为 Desktop 不在 Gateway 进程树内），并确认 `plugins.enabled` 含 `"live_compact"`。
   告诉他们重启后怎么看是否成功：
   - 下一轮模型请求启动日志包含 `Using context engine: live-compact`（横线是显示标签，配置里用下划线 `live_compact`）；
   - 模型能调用 `live_compact_context`（`{"action":"status"}`）并返回正常 JSON（若无工具，查 C06 `platform_toolsets`）；
   - 重开 Desktop 后底部出现 `LC` 胶囊，点击面板不报 404，发一条消息后 token 统计开始更新（小上下文 `l2_cuts=0` 属正常，见 C07）。
