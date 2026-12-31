# live_compact — Hermes 四层上下文压缩引擎

> English version: [README.en.md](./README.en.md) · 本页为中文版

> **遇到问题（可直接交给 AI Agent 自纠）**：本包内置了专门写给 AI Agent 看的排错手册 [`TROUBLESHOOTING.md`](./TROUBLESHOOTING.md) 和零依赖自动诊断脚本 [`diagnose.py`](./diagnose.py)。你可以直接把本包目录或压缩包路径交给 Hermes Agent，让它读 `TROUBLESHOOTING.md` 并运行 `python3 diagnose.py --json`（需要自动修复配置时加 `--fix`，紧急回滚官方压缩器时加 `--rollback-to-compressor`）。
> 手动自检命令：`python3 ~/.hermes/plugins/live_compact/diagnose.py`（或解压目录里的 `diagnose.py`）。

`live_compact` 是为 Hermes 编写的外部 Context Engine 插件，通过 **L1 入站归档 + L2 本地正则小切 + L3 阶段折叠 + L4 官方兜底** 四层机制，在不篡改 Hermes 持久化会话历史的前提下压缩发给模型的上下文，并在本地磁盘保留可校验、可回读的原文归档。

| 层级 | 名称 | 一句话说明 | 额外 LLM 摘要调用 | 默认开关 |
| --- | --- | --- | --- | --- |
| L1 | 入站无损归档（Ingress Offload） | 超大/高价值工具结果在入站时替换为预览卡片，原文落盘并附回读指针 | 无 | `ingress_offload: true` |
| L2 | 本地确定性小切（Local Cut） | 用正则抽取约束、错误行、工具证据拼成 `Spine extract.` 卡片，替换完整闭合工具轮 | 无（零模型调用） | `local_cut: true` |
| L3 | 阶段折叠（Stage Fold） | 通过 `<live_compact_notice>` 邀请模型在当前轮顺手提交阶段摘要，原位替换历史区间 | 无（搭车当前轮，模型自行输出摘要） | `stage_fold: true` |
| L4 | 物理窗口兜底（Official Fallback） | 接近上下文窗口阈值时委托 Hermes 官方 `stock_compressor()` 做大摘要，先备份原文 | 有（调用官方压缩器） | 随引擎启用（由阈值控制） |

---

## 致敬与来源

本插件是站在两位作者的劳动成果之上编写的，向他们致敬：

- **DSH-live-compact**（“边做边压”四层上下文引擎）—— 作者 **MerkyorLynn**（`Tranquillitatis-Lab/dsh-live-compact`，MIT 许可）。本插件的四层架构（L1 入站归档 / L2 本地小切 / L3 阶段折叠 / L4 官方兜底）、Shadow 无损归档、Freeze 语义与“边做边压、保前缀缓存”的核心思想，均参考其公开成果。许可证亦跟随 DSH-live-compact，采用 **MIT**。
- **Penro Loop**（《Penro Loop: The Endless Ascent Inside a Finite Context Window》）—— 作者 **Xiangjin Xie**（`arXiv:2612.27532`；配套代码 `muzhi-xie/penro-loop`，Apache-2.0 许可）。本插件的 L1 动态阈值与 L3 折叠门禁所依据的**缓存经济学**（重写前缀的缓存失效代价 vs 保留原文的输出代价、回读概率 q 与复用间隔 τ）来自该论文的方法与思想。

需要说明的是：**方法与思想不受版权保护**，本插件是对上述公开成果的独立 Python 实现（与 penro-loop 的 TypeScript 实现、DSH 的 npm 实现语言不同，代码为原创重写）；我们引用其方法时已做署名致敬，文档中的公式与说明均为本项目自己的表述，未逐字复制论文或上游文档。引用格式：Xiangjin Xie, *Penro Loop: The Endless Ascent Inside a Finite Context Window*, arXiv:2612.27532 (2026)。

## 一点立场：关于训练数据（作者声明）

本项目完全建立在开放许可与公开引用之上。作者明确反对以未经授权的版权作品——包括盗版书籍——作为训练燃料的做法，不认同 Anthropic（Claude 背后的公司）在训练数据来源上的做法。

需要澄清：本项目采用 **MIT 许可**，任何人（含 Anthropic）都可依法使用、修改、分发本代码；上面的表态是作者的价值立场，不构成对许可的额外限制，也不改变 MIT 授予的权利。

---

## 更新记录

### v1.1.0 (2026-12-31) — 对齐 DSH-live-compact v1.4.1 / Penro Loop v1.2.1

- **L3 经济学（Penro 估计器）**：新增 `rates.py` 价目/费率模块（USD/1M 价目快照 + 本地时间成本卡）；τ/q、步长统计、摘要/折叠比率 EWMA；预设 `latest` / `paper-v1` / `experimental`；λ/h、定价悬崖；rent 累积 + 回本次数；k\* 前缀最优；done/active/fold 三池 + piggyback；`archiveMisses` 刹车；估计器状态持久化到 `state.json`。
- **计费模式**：`billing_mode` 支持 `metered`（默认）、`local`（显式；本地按时间成本卡，L2/L3 照常工作）、`flat`（rent=0，只保留 urgent）、`auto`。
- **L3 规则**：常规批最多 4 段、urgent 最多 8 段、retry 继承原档；常规邀请只在纯文本最终回合发出（urgent/retry 例外）。
- **窗口**：`usableWindow = min(ctx − output_reserve_tokens, 阈值线, usable_window_cap)`。
- **Shadow**：独占写改 `O_EXCL`/`os.link` 真 no-clobber，写失败 fail-closed。
- **计数器**：`l3_fold_calls`（调用数）与 `l3_folds`（区间数）分开。
- **面板**：胶囊同步全部新键、`foldCalls` 显示、`billing_mode` 进简介视图（`plugin.yaml` 升至 0.3.0）。
- **测试**：6 文件套件 87 passed；新增 9 个测试文件 104 项（总计 191 passed / 6 skipped / 0 failed）。
- **未做（下一版）**：压力分档折叠（建议/要求/必须）与可回溯归档容量会计。

更早版本见 `git tag`（v1.0.0–v1.0.5）。

---

## 目录

- [致敬与来源](#致敬与来源)
- [一点立场：关于训练数据（作者声明）](#一点立场关于训练数据作者声明)
- [更新记录](#更新记录)
- [目录与命名约定（重要）](#目录与命名约定重要)
- [安装](#安装)（**AI Agent 直接照抄：[一键顺利安装 SOP（实战验证版）](#交给-ai-agent-安装一键顺利安装-sop实战验证版)**）
- [启用配置](#启用配置)
- [它是怎么工作的](#它是怎么工作的)
- [四层工作机制详解](#四层工作机制详解)
- [幽灵请求：发现与根治](#幽灵请求发现与根治)
- [配置项总表](#配置项总表)
- [内置工具 `live_compact_context`](#内置工具-live_compact_context)
- [适用版本与注意事项](#适用版本与注意事项)
- [排错速查](#排错速查)
- [回滚与卸载](#回滚与卸载)

---

## 目录与命名约定（重要）

1. **插件目录位置**：Hermes 用户级 Context Engine 放在 `$HERMES_HOME/plugins/<目录名>/` 下。
   - `$HERMES_HOME` 默认是 `~/.hermes`，也可由环境变量 `HERMES_HOME` 指定。
   - `<目录名>` 必须匹配正则 `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`。
   - **本插件规定目录名为 `live_compact`**，因此最终目标目录是 `$HERMES_HOME/plugins/live_compact/`。

2. **目录内部结构（不要多套一层）**：仓库里源码在子目录 `live_compact/` 中，安装后要把该子目录的**内容**直接放到 `$HERMES_HOME/plugins/live_compact/` 下，即：
   ```text
   $HERMES_HOME/
   └── plugins/
       └── live_compact/
           ├── __init__.py
           ├── engine.py
           ├── archive.py
           ├── cards.py
           ├── plugin.yaml
           └── ...
   ```
   错误示范：`$HERMES_HOME/plugins/live_compact/live_compact/__init__.py`（多套了一层，Hermes 会找不到插件入口）。

3. **下划线 vs 横线（最容易踩的坑）**：
   - 在 Hermes `config.yaml` 中，`context.engine` 匹配的是**目录名 `live_compact`（下划线）**：
     ```yaml
     context:
       engine: "live_compact"
     ```
   - 代码里 `engine.name` 属性返回的是 `"live-compact"`（**横线**），那只是内部显示标签（例如启动日志里打印的 `Using context engine: live-compact`）。
   - **配置项里请永远写 `"live_compact"`（下划线），不要照抄日志里的 `"live-compact"`。**

---

## 安装

### 交给 AI Agent 安装：一键顺利安装 SOP（实战验证版）

> **本节写给负责安装的 AI Agent**：以下 5 步已在本机真实环境踩坑验证。请按顺序原样执行（仅需按实际情况调整 `REPO_DIR` 与 `HERMES_HOME` 两个变量），不要跳步，尤其**不要违反第 4、5 步的进程重启规则**。遇到问题再查 [`TROUBLESHOOTING.md`](./TROUBLESHOOTING.md)。

先设置本次操作使用的两个变量（后续每步若在不同 shell 中执行，请重新 export 这两个变量）：

```bash
export REPO_DIR="<仓库根目录>"   # 按实际仓库位置调整
export HERMES_HOME="$HOME/.hermes"                                                 # 目标 Hermes 目录
```

#### 第 1 步：运行安装脚本（只拷文件，不改配置）

```bash
export REPO_DIR="<仓库根目录>"
export HERMES_HOME="$HOME/.hermes"
bash "$REPO_DIR/scripts/install.sh" "$HERMES_HOME"
echo "install exit code: $?"
test -f "$HERMES_HOME/plugins/live_compact/__init__.py" && echo "layout OK" || echo "layout WRONG"
```

- 退出码应为 **0**（修复后的 `install.sh` 尾部正常结束）。
- 脚本**只复制文件到 `"$HERMES_HOME/plugins/live_compact/"`**（已存在旧目录时先备份为 `live_compact.bak-时间戳`），**绝不修改 `config.yaml`**。
- 必须确认 `test -f "$HERMES_HOME/plugins/live_compact/__init__.py"` 通过；若出现 `"$HERMES_HOME/plugins/live_compact/live_compact/__init__.py"`，说明多套了一层目录，见 `TROUBLESHOOTING.md` C03。

#### 第 2 步：自动安全配置合并与自检修复（`diagnose.py --fix`）

```bash
python3 "$HERMES_HOME/plugins/live_compact/diagnose.py" --fix --hermes-home "$HERMES_HOME"
```

修复后的 `--fix` 行为保证：
- **只改目标 `"$HERMES_HOME/config.yaml"` 原文件**：直接对该文件做 `yaml.safe_load` → 最小局部修改 → `yaml.safe_dump` 写回；**不会**调用 `hermes_cli.config.load_config()/save_config()`，因此**不会混入几十个 Hermes 默认配置键、不会把 `${...}` 环境变量密钥占位引用展开成明文、不会写错到 `--hermes-home` 以外的文件**。
- **写前自动备份**：在同目录生成 `config.yaml.bak-live-compact-时间戳` 备份文件。
- **自动完成全部必要配置**：
  - 设置 `context.engine: "live_compact"`（下划线）；
  - 把 `live_compact` 加进 `plugins.enabled`（保证桌面 LC 面板 / Web 仪表盘 API 挂载），并从 `plugins.disabled` 移除 `live_compact`；
  - 给 `platform_toolsets` 下**所有已存在的列表型平台值（含空列表 `[]`）**以及列表型 `enabled_toolsets` 补上 `"context_engine"`，保证模型能拿到 `live_compact_context` 工具。

> **解释器缺少 `yaml` 模块怎么办**：新版 `diagnose.py` 已做双层自动处理：先由 `_find_yaml_module()` 尝试当前解释器或 Hermes venv 中 ABI 匹配的 PyYAML；若当前 `python3` 与 Hermes venv 的 Python 大版本不同（例如裸工具链 Python 3.14 无法导入 Python 3.11 编译的 PyYAML 扩展），会**自动查找带 PyYAML 的 Python 解释器（如 `~/.hermes/hermes-agent/venv/bin/python3`、`/usr/bin/python3`）并通过子进程委托完成 `yaml.safe_load` 与 `yaml.safe_dump`**。因此绝大多数情况下直接运行上面的 `python3 ...` 即可成功。若全系统确实都找不到任何带 PyYAML 的解释器，`--fix` 会安全拒绝写入并保持原文件不变，此时可手动指定与当前解释器同版本的 `PYTHONPATH` 后重跑：
> ```bash
> PYTHONPATH=$(echo "$HOME"/.hermes/hermes-agent/venv/lib/python*/site-packages) \
>   python3 "$HERMES_HOME/plugins/live_compact/diagnose.py" --fix --hermes-home "$HERMES_HOME"
> ```

#### 第 3 步：只读复检（确认 `healthy: true` / `ERROR=0`）

```bash
# 方式 1：人类可读报告（看「总体状态: ✅ 健康（无 ERROR）」与「ERROR=0」）
python3 "$HERMES_HOME/plugins/live_compact/diagnose.py" --hermes-home "$HERMES_HOME"

# 方式 2：JSON 报告（检查 summary.healthy == true 且 summary.error_count == 0）
python3 "$HERMES_HOME/plugins/live_compact/diagnose.py" --hermes-home "$HERMES_HOME" --json
```

- 预期结果：无 ERROR（退出码 `0`），`healthy: true`、`ERROR=0`。若默认 `python3` 缺 `yaml`，同样按第 2 步换成 Hermes 自带解释器或设置 `PYTHONPATH`。
- **常见正常 WARN（`healthy` 仍为 `true`，不阻塞使用）**：例如 `SESSION_FROZEN_BY_PANEL`（用户主动在面板冻结了某会话，属正常功能，暂停 L1/L2/L3）。若有警告可对照 [`TROUBLESHOOTING.md`](./TROUBLESHOOTING.md) 判断。
- **若报 `platform_toolsets` / `TOOLSET_MISSING_CONTEXT_ENGINE`（或 `PANEL_NOT_IN_ENABLED`）相关 WARN**：说明平台工具集列表缺 `context_engine`（或面板未启用），**直接重跑第 2 步的 `--fix` 命令**，再重跑本步复检即可。

#### 第 4 步：安全重启 Gateway（让对话引擎加载新配置）

> **⛔ 严禁在当前会话内执行 `systemctl --user restart hermes-gateway`（或 `systemctl restart` / 直接 kill 进程）！**
> 如果你这个 Agent 当前会话本身就跑在 `hermes-gateway.service` 里，`restart` 会**立刻杀死当前回合进程**，你的最终回复根本发不出去、用户看到对话中断报错。

**正确做法——优先用排干式 reload（SIGUSR1）**：

```bash
systemctl --user reload hermes-gateway
```

本机 systemd unit 配置了 `ExecReload=/bin/kill -USR1 $MAINPID`：Gateway 收到 `SIGUSR1` 后走**排干（drain）重启**——**先把你当前这条回复正常发完，再自动重启加载新的 Context Engine**，当前回合不会中断。

- **非 systemd 环境 / CLI 环境**：不要在工具调用中途杀自己所在的进程。先完成所有配置与文件验证并在回复中告知用户，**结束当前回合后**再由外部 shell / 用户执行重启；若确认要对 gateway 进程发 `SIGUSR1`，也必须先确认当前回合已结束。
- 详细原理与「重启后回复丢失」排错见 `TROUBLESHOOTING.md` **C16**。

#### 第 5 步：重开 Hermes Desktop（让桌面「LC」面板 API 挂载）

- **原因（两个后端进程必须分清）**：对话引擎与工具跑在 **`hermes-gateway.service`** 里；而桌面底部「LC」胶囊的前端 `desktop/plugin.js` 和面板后端 API 进程 **`hermes serve`** 属于 **Hermes Desktop 桌面应用进程树**，**不归 `hermes-gateway.service` 管**。
- 因此**只 reload gateway 而不重开 Desktop**，常出现「底部看到了 LC 胶囊，但点开面板数据 404 / 提示后端 API 未挂载」或胶囊根本未出现。
- **操作**：完全退出并重新打开 Hermes Desktop（不是只关窗口到托盘，要确保 `hermes serve` 后端一起重启）。
- 重开 Desktop 后若底部仍无胶囊：进入 **Settings ▸ Plugins**（或 **Capabilities ▸ Plugins**），确认 **Live Compact** 插件开关处于已启用状态。

#### 验收确认清单（重启后逐项核对）

1. **引擎日志**：重启后下一轮模型请求日志出现 `Using context engine: live-compact`。
   - 注意：横线 `live-compact` 是引擎 `name` 显示标签；`config.yaml` 里写 `context.engine: "live_compact"`（下划线）是完全正确的，不要改成横线。
2. **工具可用**：让 Agent 调用一次 `live_compact_context`，参数 `{"action": "status"}`，确认返回正常 JSON 统计（若提示找不到工具，检查 `platform_toolsets` / `enabled_toolsets` 是否含 `context_engine`，跑 `--fix` 后重开对应客户端会话）。
3. **面板数据**：Desktop 底部出现「LC」胶囊，点开后能拉到状态数据（不 404）；若显示尚未收到引擎状态，先在当前会话发一条消息跑一轮。

#### 无损回滚（一行恢复官方压缩器）

```bash
python3 "$HERMES_HOME/plugins/live_compact/diagnose.py" --rollback-to-compressor --hermes-home "$HERMES_HOME"
# 或手动把 config.yaml 里的 context.engine 改回 "compressor"，然后 systemctl --user reload hermes-gateway
```

`live_compact` 的所有压缩只发生在请求级投影上，**从不修改 Hermes 历史消息数据库**。回滚后下一轮请求 **100% 恢复原始完整上下文**，历史消息库分毫未动。

---

### 一键安装脚本

仓库提供两个安全优先的安装脚本（位于 `scripts/`）：

- `scripts/install.sh`：POSIX 兼容 shell / bash 脚本，适用于 Linux、macOS、WSL。
- `scripts/install.ps1`：PowerShell 脚本，适用于 Windows（Windows PowerShell 5.1 与 PowerShell 7+ 均可）。

两个脚本的行为一致且安全：

1. 参数与默认值：
   - bash：`HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"`，并支持用位置参数 `$1` 覆盖。
     - 优先级：`$1` 位置参数 > `HERMES_HOME` 环境变量 > `$HOME/.hermes`。
   - PowerShell：`param([string]$HermesHome = $env:HERMES_HOME)`，当参数和环境变量都为空时回退到 `$HOME\.hermes`。
     - 优先级：`-HermesHome` 参数 > `HERMES_HOME` 环境变量 > `$HOME\.hermes`。
2. **自动备份旧版本**：如果 `$HERMES_HOME/plugins/live_compact` 已存在，先把整个旧目录用 `mv` / `Move-Item` 移动备份为同级的 `live_compact.bak-YYYYMMDD-HHMMSS`（例如 `live_compact.bak-20261229-143000`），再拷贝新版本；若拷贝中途失败，脚本会尝试自动把备份移回原位。
3. **干净拷贝**：只拷贝仓库 `live_compact/` 子目录的内容到目标目录（不多套目录层级），并自动排除/清理 `__pycache__` 目录和 `*.pyc` 文件。
4. **绝不修改你的 `config.yaml`**：脚本不会读取后覆写、也不会自动改写 `$HERMES_HOME/config.yaml`，只在结束时打印手动配置片段、重启提示和回滚方法。

#### 在 Linux / macOS / WSL 上运行

在仓库根目录（`hermes-live-compact/`）执行：

```bash
# 1) 使用默认 $HOME/.hermes（或环境变量 HERMES_HOME）
bash scripts/install.sh

# 2) 用位置参数指定 HERMES_HOME
bash scripts/install.sh /path/to/.hermes

# 3) 用环境变量指定 HERMES_HOME
HERMES_HOME=/path/to/.hermes bash scripts/install.sh

# 也可以赋予可执行权限后直接运行（注意给 install.sh 保留 LF 换行）
chmod +x scripts/install.sh
./scripts/install.sh
```

#### 在 Windows PowerShell 上运行

在仓库根目录（例如 `H:\你的仓库目录\hermes-live-compact`）打开 PowerShell：

```powershell
# 1) 使用 $env:HERMES_HOME，未设置则用 $HOME\.hermes
powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1

# 2) 显式指定 HERMES_HOME
powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1 -HermesHome "C:\Users\<你>\.hermes"

# 如果当前已经在 PowerShell 会话中，也可以直接调用：
# Set-ExecutionPolicy -Scope Process Bypass -Force
# .\scripts\install.ps1 -HermesHome "$HOME\.hermes"
```

> **跨系统路径提示**：如果你的 Hermes 跑在 WSL 里，而仓库在 Windows 盘（如 `H:\...` 挂载为 `/mnt/h/...`），请在 **WSL 终端内**运行 `bash scripts/install.sh`，并把 `HERMES_HOME` 指向 WSL 内 Hermes 实际使用的 `~/.hermes`（或对应的 Linux 路径），确保 Hermes 进程能直接读取插件文件和 `$HERMES_HOME/compaction-spine/shadow` 归档目录。

### 手动安装（不使用脚本时）

只要保证「目标路径正确 + 不多套一层目录 + 不在 `plugins.disabled` 里」即可。以 bash 为例：

```bash
export HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
mkdir -p "$HERMES_HOME/plugins"

# 若已有旧版本，先备份
if [ -d "$HERMES_HOME/plugins/live_compact" ]; then
  mv "$HERMES_HOME/plugins/live_compact" \
     "$HERMES_HOME/plugins/live_compact.bak-$(date +%Y%m%d-%H%M%S)"
fi

# 拷贝 live_compact/ 子目录的内容（注意 /. 结尾）
mkdir -p "$HERMES_HOME/plugins/live_compact"
cp -R ./live_compact/. "$HERMES_HOME/plugins/live_compact/"

# 清理 Python 缓存
find "$HERMES_HOME/plugins/live_compact" -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true
find "$HERMES_HOME/plugins/live_compact" -type f -name '*.pyc' -exec rm -f {} + 2>/dev/null || true
```

---

## 启用配置

编辑 Hermes 的配置文件 `$HERMES_HOME/config.yaml`（通常是 `~/.hermes/config.yaml`）。

### 1. 指定 Context Engine

```yaml
context:
  engine: "live_compact"   # 注意：是下划线的目录名 live_compact，不是 "live-compact"
```

- 想回退到 Hermes 官方内置压缩器时，把它改回 `"compressor"`（或删除 `engine` 这一行），重启 Hermes 即可。
- `context:` 是 Hermes 顶层配置块；如果你的 `config.yaml` 里已经有 `context:` 块，请把 `engine: "live_compact"` 合并进已有的 `context:` 下，**不要重复定义两个顶层 `context:` 键**。

### 2. 检查 `plugins.enabled` / `plugins.disabled`（区分两条加载通道）

Hermes 加载本插件有两条**相互独立**的通道，对 `plugins.enabled` 的要求不同：

1. **纯压缩引擎通道（ContextEngine 目录发现通道）**：通过 `context.engine: "live_compact"` 加载。理论上不强制要求 `plugins.enabled` 含 `live_compact`（留空或不写也能加载引擎），但**必须不在 `plugins.disabled` 里**（一旦出现在 `disabled` 中会一票否决并回退官方 `compressor`）。
2. **桌面底部「LC」面板与 Web 仪表盘 API 通道（Web 插件后端路由通道）**：`dashboard/plugin_api.py` 受 Hermes 安全白名单（GHSA-mcfc-hp25-cjv7）门控，**必须把 `live_compact` 加进 `plugins.enabled`** 后端路由 `/api/plugins/live_compact/...` 才会挂载；否则胶囊点击后报 **404** 或拿不到面板数据。

**推荐做法（默认配置）**：直接把 `live_compact` 加进 `plugins.enabled`，同时保持 `plugins.disabled` 不含它（如原本是 `[]` 则保持 `[]`）——这样压缩引擎和桌面/Web 面板两条通道同时可用。运行 `diagnose.py --fix` 也会自动帮你完成这一配置：

```yaml
plugins:
  enabled:
    - "live_compact"   # 推荐加入：启用桌面 LC 面板与 Web 仪表盘后端 API
  disabled: []         # 确认这里面没有 live_compact（原本为 [] 则保持 []）
```

### 3. 检查 `platform_toolsets` 与 `enabled_toolsets`（决定模型能否拿到工具）

源码事实（`agent/agent_init.py:1890-1894` 与 `hermes_cli/tools_config.py:335-345`）：
- 只有当 `agent.enabled_toolsets` 为 `None`（未限制）或其中包含 `'context_engine'` 时，Hermes 才会把 `context_compressor.get_tool_schemas()` 的工具（即 `live_compact_context`）注入模型。
- **`platform_toolsets` 优先级陷阱**：只要 `platform_toolsets` 下某个平台（如 `cli`、`desktop`、`telegram`）配置了**显式列表值（含空列表 `[]`）**，Hermes 就按该平台列表决定工具集（不再走全局继承）。因此若该平台列表不含 `"context_engine"`，**对应平台的模型就完全看不到 `live_compact_context` 工具**——既无法 `read` 回读归档原文，也无法响应 L3 `fold` 折叠邀请（而 `diagnose.py` 旧版只查顶层 `enabled_toolsets`，曾出现 `healthy: true` 但模型没工具的漏检；新版已加入 `platform_toolsets` 检查并在 `--fix` 中自动补齐）。
- 同理，顶层 `enabled_toolsets` 若为显式列表，也需包含 `"context_engine"`。

**推荐修复方式（优先）**：直接运行自动修复，它会精准给所有已存在的列表型平台工具集（含 `[]`）和列表型 `enabled_toolsets` 补上 `"context_engine"`，不改变其它工具继承行为：

```bash
python3 "$HERMES_HOME/plugins/live_compact/diagnose.py" --fix --hermes-home "$HERMES_HOME"
```

手动配置示例（保留各平台原有工具项，追加 `context_engine`）：

```yaml
platform_toolsets:
  cli:
    - context_engine
    # ... 保留该平台原有工具集
  desktop:
    - context_engine
    # ... 保留该平台原有工具集

# 若顶层 enabled_toolsets 也是列表，同样加入 context_engine：
enabled_toolsets:
  - context_engine
  # ... 保留原有工具集
```

> 不建议为了图省事把用户的 `platform_toolsets` 或 `enabled_toolsets` 改成 `null`：那会改变全部工具集的继承/裁剪行为，可能把用户原本刻意禁用的工具集重新放开。优先精准追加 `"context_engine"`。

### 4. 细粒度参数配置（可选）

`live_compact` 自带合理默认值（`engine.py` 中的 `DEFAULTS` 字典），不配细粒度参数也能工作。代码实际支持以下配置来源（按代码执行顺序）：

1. **内置默认值 `DEFAULTS`**：引擎构造时深拷贝 `DEFAULTS` 作为基础配置。
2. **`LC_*` 环境变量**（在 `__init__` → `_build_initial_config` 中读取，**只识别下面这 8 个变量**，不存在通用的 `LC_<大写键名>` 映射规则）：

   | 环境变量 | 实际写入的配置键 | 解析规则 |
   | --- | --- | --- |
   | `LC_ENABLED` | `enabled` | 布尔解析：`1/true/yes/on`（不区分大小写）→ `true`，`0/false/no/off` → `false`，其他值 → `true` |
   | `LC_SHADOW_DIR` | `shadow_dir` | 非空字符串时生效；若同时设置，优先于 `LC_SHADOW_ROOT` |
   | `LC_SHADOW_ROOT` | `shadow_dir` | `LC_SHADOW_DIR` 为空/未设置且本变量非空时，写入 `shadow_dir`（不是 `shadow_root`） |
   | `LC_KEEP_ROUNDS` | `keep_rounds` | 整数，`max(0, int(v))`，非法值回退默认 `3` |
   | `LC_L2_MIN_TOKENS` | `l2_min_tokens` | 整数，`max(0, int(v))`，非法值回退当前值 |
   | `LC_MIN_TOKENS` | **同时写入 `l2_min_tokens` 和 `l2_turn_end_min_tokens`** | 整数 `v = max(0, int(v))`；**不是 L1 的 `ingress_min_tokens`**！且在 `LC_L2_MIN_TOKENS` 之后处理，两者同时设置时它会覆盖 `l2_min_tokens` |
   | `LC_KEEP_ROUND_TOKENS` | `keep_round_tokens` | 整数，`max(0, int(v))` |
   | `LC_ENGINE_MODE` | `engine_mode` | 非空字符串原样写入（有效值为 `"cloud"` / `"local"`） |

   除上述 8 个变量外，其他 `LC_*`（例如 `LC_INGRESS_MIN_TOKENS`、`LC_SHADOW_MAX_MB` 等）**代码一概不读**。

3. **构造函数显式 `config` 字典**（`LiveCompactEngine(config={...})`，`_build_initial_config` 中最后合并进 `self.config`）：覆盖 `DEFAULTS` 和 `LC_*` 环境变量；Hermes 以目录插件方式无参构造时通常为空 `{}`。
4. **Hermes 配置文件**（在 `on_session_start` 时由 `_load_hermes_file_config` 调用 `hermes_cli.config.load_config()` 读取，晚于 `__init__`）：
   - 读取位置按顺序二选一：优先 `config.yaml` 中的 **`context.live_compact:`** 块（`context:` 下的子键 `live_compact`，下划线，与 `context.engine` 平级）；若该块不是字典，则回退尝试**顶层 `live_compact:`** 块。两处都写时只用 `context.live_compact`。
   - **过滤规则**：接受 `DEFAULTS` 中的 71 个键（见下文「配置项总表」）以及别名 `shadow_root`，且该键未被构造函数显式 `config` 字典或 `LC_*` 环境变量固定。其他未知键在 YAML 文件里会被**静默忽略**。字符串形式的布尔值（如 `"false"`）会自动解析为布尔值，加不加引号均可。
   - **与 `LC_*` 的覆盖关系（重要）**：整体优先级从高到低为：**构造函数显式 `config` 字典 > `LC_*` 环境变量（仅限已显式设置的那些键） > `config.yaml`（`context.live_compact` / 顶层 `live_compact`）> `DEFAULTS`**。`LC_*` 环境变量会优先于文件配置，不会被文件配置覆盖。
   - 若 `threshold_percent` / `threshold_tokens` 出现在文件配置中且未被显式 `config` 固定，还会同步刷新实例属性 `self.threshold_percent` / `self.threshold_tokens`。

示例：

```yaml
context:
  engine: "live_compact"
  live_compact:
    enabled: true
    engine_mode: "cloud"
    keep_rounds: 3
    l2_min_tokens: 48000
    # ... 其余键见下文「配置项总表」
```

仓库根目录的 [`config.example.yaml`](./config.example.yaml) 提供了一份**全部默认细粒度键的中文注释清单**（默认全部注释掉，按需取消注释即可），可直接复制片段到你的 `config.yaml`。

### 5. 重启 Hermes 并验证生效

修改 `config.yaml` 后，**必须重启 Hermes 进程**才会生效：
- **CLI**：退出当前 CLI 进程并重新打开。
- **Gateway（systemd）**：若当前会话跑在 gateway 里，**不要执行 `systemctl --user restart hermes-gateway`**（会杀死当前回合）；使用排干重启 `systemctl --user reload hermes-gateway`（走 `SIGUSR1`，发完当前回复后再重启），或结束当前回合后由外部重启。
- **桌面「LC」面板 / Web 仪表盘**：面板 API 跑在 Desktop 的 `hermes serve` 后端进程里，不归 gateway 管。改完 `plugins.enabled` 等配置后，**需要重开 Hermes Desktop**（只 reload gateway 不会重挂桌面面板 API，容易遇到胶囊在但面板 404）。

> 安全修改 `config.yaml` 提醒：手动修改请直接编辑 YAML 文本，或对目标文件做 `yaml.safe_load` → 局部改 → `yaml.safe_dump`。**不要用 `hermes_cli.config.load_config()` 读后 `save_config()` 全量覆写**——`load_config()` 会合并全部默认键并展开环境变量密钥引用（实测顶层键从 73 膨胀到 111，且密钥 `${...}` 占位符丢失）。引擎内部运行时用 `load_config()` 读取参数是正常的，与“写回 `config.yaml`”是两回事。

验证是否真正激活：

- 查看 Hermes 启动日志：当 `not agent.quiet_mode`（非静默模式）时，`agent_init.py` 会打印一条 info 日志：
  ```text
  Using context engine: live-compact
  ```
  再次提醒：日志里的 `live-compact` 是 `name` 属性的显示标签（横线），这正说明加载成功；而 `config.yaml` 里依然要写 `live_compact`（下划线）。
- 也可以在对话中直接让模型调用工具查看统计：
  > 请调用 `live_compact_context` 工具，`action` 设为 `"status"`，告诉我当前的压缩统计。
  （前提：`context_engine` 工具集未被 `enabled_toolsets` 禁用，见[适用版本与注意事项](#适用版本与注意事项)。）

---

## 它是怎么工作的

### 1. 官方 `ContextEngine` 契约

插件继承 Hermes 官方 `ContextEngine` 抽象基类（ABC），实现标准接口：

- `name` property：返回 `"live-compact"`（内部显示标签）。
- `update_from_response(...)`：从模型响应中更新引擎状态。
- `should_compress(...)`：判断真实 token 是否触及物理窗口压缩阈值（L4 入口之一）。
- `compress(...)`：执行 L4 压缩（委托给 `host.stock_compressor()`）。

引擎支持**无参构造**，不依赖外部传入特殊参数；模型上下文窗口大小由宿主 Hermes 通过 `update_model()` 注入。引擎通过 `get_tool_schemas()` 自动向模型暴露 `live_compact_context` 工具。

### 2. 请求级投影（Projection）——绝不改会话数据库

核心入口 `select_context()` 在**每次向模型 API 发送请求前**返回一份“替换后的消息列表”。这份投影：

- **只作用于当前这一次 API 请求**。
- **绝不写入 Hermes 的 session DB，也不修改持久化对话历史**。
- 原文在 **Hermes 自己的数据库**和**本地磁盘 Shadow 归档**里各保留了一份。

这带来一个非常关键的好处：**随时把 `config.yaml` 里的 `context.engine` 改回 `"compressor"` 并重启，下一次请求立刻 100% 恢复完整原始对话历史**——零残留、零“压缩把会话日志改坏了”的风险，也不需要任何“修复/恢复数据库”的操作。

### 3. Shadow 磁盘归档（内容寻址 + 原子写 + SHA-256 校验）

所有被替换掉的原文，都会先落盘保存：

- **存储位置（`_archive_root` 的真实逻辑）**：
  - 取 `str(self.config.get("shadow_dir") or self.config.get("shadow_root") or "").strip()`，非空则作为归档根目录；否则回退到 `<HERMES_HOME>/compaction-spine/shadow`（`HERMES_HOME` 依次取 `on_session_start` 传入的 `hermes_home`、引擎初始化参数/环境变量 `HERMES_HOME`、默认 `~/.hermes`）。
  - 会话子目录名 `session_key` 由 `session_id` 经 `safe_segment` 清洗（只保留 `[A-Za-z0-9_-]`，截断到 96 字符）得到，完整路径为 `<归档根目录>/<session_key>/`（其中工具卡片缓存在其下的 `ingress/` 子目录）。
  - 注意：`shadow_root` 只是代码里兼容读取的别名，**不在 `DEFAULTS` 中**，因此写在 `config.yaml` 里会被忽略；自定义目录请使用 **`shadow_dir`**（或环境变量 `LC_SHADOW_DIR` / `LC_SHADOW_ROOT`）。
- **原子写入**：先写临时文件 → `fsync` 刷盘 → `os.replace` 原子发布到正式文件名。绝不会出现写到一半崩溃留下半个损坏文件的情况。
- **文件命名前缀**：
  - `raw-*.txt`：L1 归档的工具结果原文
  - `cut-*.txt`：L2 小切替换掉的区间原文
  - `fold-*.txt`：L3 折叠（或删除）的区间原文
  - `official-*.txt`：L4 交给官方压缩器之前的大摘要/上下文完整备份
- **安全与一致性**：
  - 使用 **SHA-256** 哈希校验防篡改；回读时会核验哈希与归属。
  - **只有磁盘落盘成功，才替换内存中的请求投影**。如果磁盘写失败，宁可不压缩这一段，也不冒丢失原文的风险。
- **容量上限与淘汰**：默认上限 256 MB（`shadow_max_mb: 256`，代码中下限钳制为 `max(8, shadow_max_mb)` MB）。超出上限时按优先级 `raw-*` → `cut-*` → 其他文件（各组内按修改时间 `mtime` 从旧到新）淘汰 `.txt`/`.json` 配对文件，直到占用降到上限的 85% 以内。
- **归档文件命名与隔离**：`raw-<hash>.txt` 的文件名取自 `sha256(session_key + "\0" + tool_call_id)` 的前 24 位；`cut` / `fold` / `official` 归档文件首行写有 `# hermes-live-compact session=<session_key> id=<id>` 头（读取时会剥离该行以对齐原始行号）。回读时按当前会话目录定位并核验 `.json` 中的 SHA-256 与单文件大小上限。

### 4. 工具配对安全与 KV 缓存友好

在 OpenAI / Anthropic 等工具调用协议里，`assistant.tool_calls` 与后续 `role="tool"` 消息（靠 `tool_call_id` 配对）必须完整闭合，否则 API 会直接报错。本插件在每一层都严格遵守配对规则：

- **L1**：只针对单条工具结果**原地替换 `content`** 字段，不动 `tool_call_id`，也不增删消息条数，天然保持配对。
- **L2**：只切“**完整闭合的工具轮单元**”（一个带 `tool_calls` 的 assistant 消息 + 与它配平的全部 tool 结果）。而且**刀口严格单调向右推进**——绝不切到已有卡片左边的前缀区域，避免破坏前缀稳定性、保护 KV 缓存命中率。
- **L3**：把选定的摘要区间**原位替换**为摘要消息（或删除占位）。
- **统一出口检查**：每次 `select_context()` 返回投影前，都会运行**严格的工具配对检查**；一旦检查不通过，**自动回退为不替换（返回未破坏配对的原始消息）**，确保不会因为压缩导致请求被 API 拒绝。

---

## 四层工作机制详解

### L1：入站无损归档（`ingress_offload`）

在工具结果进入模型上下文时立即检查：

- **`read` 类工具**：`read_tools` 默认 `["read", "read_file", "view", "fs_read"]`（匹配时不区分大小写），阈值硬编码为 **12,000 token**（须 `total_tok > 12000` 才归档，见下方“精确比较条件”）。
- **报错结果**（非 `read` 类）：阈值 `max(8000, 普通动态阈值)`。
- **普通工具（Penro 缓存经济学动态阈值）**：阈值大约在 **1,300 ~ 12,000 token** 之间动态变化。公式考虑“重写前缀导致的缓存失效代价”与“保留原文的输出/携带代价”之比，依赖：
  - `rewrite_over_cache_ratio`（默认 `4.0`）
  - `output_over_cache_ratio`（默认 `15.0`）
  - 当前上下文长度估算
- **超大输出直通**：当文本字符数 `len(text) > ingress_large_chars`（默认 **200,000 字符**，代码下限钳制 `max(1, ...)`）时视为 `large`，跳过 token 阈值判断直接归档（对 `read` 类工具同样适用）。
- **额外门槛与预览预算**：
- `ingress_min_tokens`（默认 `0`）：当 `> 0` 时取 `threshold = max(threshold, ingress_min_tokens)`，对 `read`、报错、普通工具均生效（注意环境变量 `LC_MIN_TOKENS` 控制的不是它，而是 L2 阈值）。
  - `ingress_preview_tokens`（默认 `650`）：预览卡片的 token 预算（代码下限 `max(100, ...)`）。
- **精确归档判断条件**：先按 `read` / 报错 / 普通算出 `threshold`（`read` 优先于报错判断），应用 `ingress_min_tokens` 后：
  - 若 `large`（`len(text) > ingress_large_chars`）为真，直接进入归档流程；
  - 否则若 `len(text) * 2 < threshold`（粗略字符预筛）或 `estimate_tokens(text) <= threshold`，则跳过不归档；即非超大输出必须满足 **`estimate_tokens(text) > threshold`（严格大于）** 才归档。
  - 已经是预览卡片的内容（包含 `[shadow:ingress:` 或 `compaction-spine/shadow`）不会重复归档；已在 `_tool_cards` 缓存中的 `tool_call_id` 也不会重复处理。
- **永不归档名单**：`exclude_tools` 默认为 `["live_compact_context", "edit", "write", "todo_write"]`（匹配时转小写比较）。这些工具**永不归档**，避免把压缩工具自己的输出或刚写入的文件状态压成预览造成循环/混淆。
- **预览卡片内容**：包含头尾摘录、首个错误行定位、JSON 结构摘要（如果是 JSON 输出），以及回读指针 `[shadow:ingress:<tool_call_id>]`。原文备份带 SHA-256 校验。

### L2：本地确定性小切（`local_cut`）

零模型调用，完全在本地用**正则抽取**完成：

- **卡片内容**：抽取用户约束、错误行、带真实 `tool_call_id` 的工具证据，拼成以 `Spine extract.` 开头的卡片（`KEEP` 字符预算内置为 **7000** 字符）。
- **触发时机**（以下阈值未显式配置时**按可用窗口 `usable` 比例缩放**，与上游 DSH / Penro Loop 一致；显式配置 `l2_min_tokens` / `l2_turn_end_min_tokens` 时按显式值覆盖）：
  - `usable = min(context_length − output_reserve_tokens, 阈值线, usable_window_cap)`（≥ 0 钳制；阈值线 = `threshold_tokens`，即 `context_length × threshold_percent`；`usable_window_cap` 为 0 时不封顶）。`output_reserve_tokens` 默认 **0**，不改变现有行为；该组成只影响 L2 起线 / `big_gate` / 压力线 / urgent 余量 / L3 经济门槛，**不动 L4 的阈值线**。
  - **起线**：`l2_min_tokens_eff = min(usable - margin, max(min(48000, 0.55*usable), 0.30*usable))`（200k 窗口 ≈ **48,000**，1M 窗口 ≈ **252,000**）；`l2_turn_end_min_tokens_eff = l2_min_tokens_eff × 20000 // 48000`（沿用默认比例 5/12；200k 窗 ≈ 20,000）。
  - **轮中修剪**：当投影 token 估算值 `>= l2_min_tokens_eff`（比较符是 `>=`）时触发轮中修剪；非 drain 的轮中触发**每次 `select_context` 最多切 1 段**，且要求单段净省 `saved >= l2_mid_turn_min_gain`（默认 **8,000** token），并受轮中冷却间隔 `l2_cooldown_calls`（默认 **4** 次请求）约束 —— **压力区（`pressure`）内绕过该冷却**。
  - **轮末 drain**：`on_turn_complete` 置位 `_turn_end_pending` 后，下一次 `select_context` 会消费该标记；若 `total_tok >= l2_turn_end_min_tokens_eff`（`>=`）则进入 drain，单次最多连续切 **8 段**。每切一段后，若满足 `total_tok <= keep_round_tokens`（默认 **32,000**）或 `total_tok < l2_min_tokens_eff` 即停止继续 drain（若 `total_tok` 仍 `>= l2_min_tokens_eff`，后续每段仍须满足 `l2_mid_turn_min_gain`）。
  - **单段最小净省判定**：`min_gain = l2_mid_turn_min_gain`（当前处于 `total_tok >= l2_min_tokens_eff` 状态时）否则为 `chunk_min`（默认 **1,000** token）；若 `saved < min_gain` 则停止本次切割。
- **保护最近原文**：始终保留最近 `keep_rounds`（默认 **3**）个完整工具轮的原文不切割。
- **切分粒度约束**：
  - 单段最大 `chunk_max`（默认 **32,000** token）
  - 最小净省 `chunk_min`（默认 **1,000** token；轮中另用更严格的 `l2_mid_turn_min_gain`）
- **上限让位 L4**：`big_gate` 默认 **0 = auto**，即跟随可用窗口 `usable`（L4 阈值线：200k 窗 160,000 / 1M 窗约 839,000）；显式正数时按 `max(1000, v)` 生效。`total_tok >= big_gate` 后不再做小切。
- **压力区（`pressure`）**：`brakingMargin = clamp(max(braking_p90_mult·gP90, gMax) + braking_padding_tokens, braking_min_tokens, min(braking_max_fraction·usable, braking_max_tokens))`（默认 12,000~24,000，gP90/gMax 为观测到的单步 token 增量统计）；`pressure_start = usable - brakingMargin`，当 `last_prompt_tokens >= pressure_start` 即为压力区。压力区内：L2 轮中冷却被绕过（强制放行）、L3 进入 urgent 档绕过经济门槛、`big_gate` 自动跟随 `usable` 不再提前停。
- **切分起点与 `engine_mode` / `l2_cross_user`**：
  - 切割下界 `min_start_idx = max(最后一条 system 消息索引, 最后一张已有卡片索引, last_user_idx)`，只切 `起点 > min_start_idx` 的完整工具轮。
  - 当 **`engine_mode == "local"` 或 `l2_cross_user` 为 `False`**（`l2_cross_user` 默认 `false`）时，`last_user_idx` 取**最后一条真实用户消息**的索引（默认严格保护当前用户轮次不跨切）。
  - 仅当 **`engine_mode == "cloud"` 且显式设置 `l2_cross_user: true`** 时不设 `last_user_idx` 下界（允许跨阶段清理更旧的工具轮），但卡片拼接仍只在连续闭合的完整工具轮单元间断开（绝不把 user/assistant 非工具消息卷进区间）。

### L3：阶段折叠（`stage_fold`，Penro 缓存经济学）

L3 不额外发起独立的 LLM 摘要请求，而是让模型**搭车当前轮**自己写摘要：

1. **经济门槛**（与上游 DSH / Penro Loop 一致，未显式配置时按可用窗口 `usable = threshold_tokens` 比例缩放；显式配置非默认 `min_fold_saving` 时以该绝对值覆盖常规门槛）：估算候选区间摘要卡 token 为 `est_card_tok = max(300, int(span_tokens * fold_self_pay_ratio))`（`fold_self_pay_ratio` 默认 **0.10**），预计净省 `saved = max(0, span_tokens - est_card_tok)`。只有当候选区间满足下面条件时才参与邀请评选：
   ```text
   常规(.econ)档：latest_prompt_tokens >= occupancy_floor
                 且 saved >= max(block_min, c_fix * fold_conservatism)   （且该档 relief_total >= min_relief）
   urgent / retry 档：saved >= urgent_min_relief                          （默认 256，绕过经济门槛）
   ```
   - `occupancy_floor = min(0.45*usable, fold_occupancy_cap=96000, fold_occupancy_floor=16000 + fold_occupancy_ratio=0.08*usable)`。
   - `min_relief = min(0.20*usable, clamp(fold_relief_min=12000, fold_relief_max=32000, fold_relief_ratio=0.04*usable))`。
   - 若 `fold_conservatism` 仍为初值 `"auto"`，`c_fix` 的乘数按 `1.0` 处理，此时 `c_fix = suffix_tokens * rewrite_penalty_ratio + est_card_tok * output_over_cache_ratio * 0.08`。
   - 当常规档候选里有 ≥ 4 条 `kind=summary` 条目时，`block_min = min(min_relief, fold_min_self_pay)`（`fold_min_self_pay` 默认 **4000**）。
   - 按 `score = saved - 0.2 * c_fix` 打分，从评分最高的区间发起推荐（邀请列表最多列出 8 个区间段供选择）。
   - **折叠范围分档**：`_collect_groups` 给每个组打 `zone`：`done`（最新一条真实 user 消息之前的已完成阶段）/ `active`（之后、仍在保护尾之外的）。**常规经济档只折 `done`**（以及被它纳入的旧摘要）；`urgent` / `retry` 档可扩展到 `active`；保护尾（`keep_rounds`）永远不在可折范围。
2. **冷却与退避**：
   - 基础冷却间隔 `fold_cooldown_calls` 默认 **8** 次模型调用。
   - **一步一邀请（对齐上游）**：一次授权只在发出的那一步出现一次，**不再**每隔 2 次调用补发常规提醒；下一次调用时若仍未使用即视为忽略，作废授权并累加 `_ignore_streak`（`urgent` 授权例外：仍保留 1 次重复提醒）。
   - 忽略后的冷却时间为 `min(32, cooldown_base * 2 ** min(10, max(0, _ignore_streak - 1)))`（默认首次忽略 16 次调用，再次忽略 32 次调用封顶）；用户消息签名变化也会使授权自动作废（不增加 `_ignore_streak`）。
   - **不可附着的投影不计数**：`_notice_attachable(proj)` 要求在尾部 `tool`/`user` 消息（非合成卡）上能真正挂上便签；挂不上时不发、不计 `notices_sent`、不消耗冷却。
   - **urgent 邀请不受 `_ignore_streak` 抑制**：被忽略后只按 `urgent_cooldown_calls`（默认 **4** 次调用）间隔即可重发。
   - 模型成功提交折叠后，`_ignore_streak` 清零，并重置基础冷却 `_next_invite_call = _call_idx + fold_cooldown_calls`。
   - **折叠后静默期**：成功后记 `_post_fold_until = _call_idx + post_fold_gap_calls`（默认 **8** 次调用），期间常规档不再发邀请（`urgent` / `retry` 不受限）；`post_l3_gap_calls`（默认 **4**）用于 L3 与其它提示之间的互斥间隔。
3. **`<live_compact_notice>` 邀请机制**：
   - 满足经济与冷却条件且当前**不在工具链中**（新用户轮开始，或纯文本最终回合）时，插件把便签**临时并入发给模型的消息列表最末一条 `tool`/`user` 消息的尾部**（`_attach_notice_to_tail`），**绝不新增独立 `role="user"` 行**（防幽灵请求，见下文）。
   - 这条便签**仅本次 API 请求可见**，**绝不写入 Hermes 会话历史**（通过投影实现，下一轮如果不需要就不会再出现）。
   - 邀请中的可折叠位置使用形如 **`g0001`** 的标签（**本次邀请内的连续位置编号**，每次 fold 或新 user 消息后重新编号）。模型只能折叠**邀请里同一连续段内**的区间，不能跨段乱折。
   - **retry 授权**：fold 提交被拒或 `find` 命中后，会把当时那批标签/键存为一次性 `_retry_grant`；下一次 `select_context` 立刻发一条只含这些 span 的复核邀请（`mode=retry`），标签按最新投影重算；`_fold_err` 的 hint 同时附上 `_recommend_ranges()` 给出的当前可折 top 区间（含 token 估算），可直接照抄。
4. **模型响应方式**：模型看到后，可以选择单独调用工具提交自己写的阶段摘要：
   ```json
   {
     "action": "fold",
     "changes": [
       {"start_id": "g0001", "end_id": "g0012", "text": "阶段摘要：……"}
     ]
   }
   ```
   - 插件把摘要**原位替换**到对应历史区间的投影里，并把原文落盘为 `fold-<id>.txt`。
   - 也支持 `text: null` 的**可逆删除**：只保留 `<live_compact_deleted/>` 占位和归档 ID，原文仍在磁盘上，可随时通过 `read` 找回。
5. **Urgent 防爆窗模式（上游 `hardUrgent` 定义）**：`brakingMargin = clamp(max(braking_p90_mult*gP90, gMax) + braking_padding_tokens, braking_min_tokens, min(braking_max_fraction*usable, braking_max_tokens))`（默认 `max(2*gP90, gMax)+400`，夹在 **12,000 ~ min(0.35*usable, 24,000)** 之间；`gP90`/`gMax` 是本会话观测到的单步 token 增量分位/最大值，样本不足时退回 `hard_urgent_margin_tokens` 固定值口径）。当 `usable - last_prompt_tokens <= brakingMargin` 且剩余空间仍在单调收窄（或已 `<= gMax + 400`）时进入 urgent 模式：**绕过经济门槛**（`saved >= urgent_min_relief` 即可）、便签改为 `Low headroom (~NK before limit). Fold now.` 并去掉"可忽略"一句、冷却仅隔 `urgent_gap_calls`（默认 **4** 次调用，每步可重发一次）。
6. **摘要长度限制**：`fold_max_chars` 默认 **32,000** 字符，限制单段摘要的最大长度。
7. **压力区（`pressure`）与 L2 的联动**：`pressure_start = usable - brakingMargin`，`last_prompt_tokens >= pressure_start` 即为压力区；压力区内 L2 轮中冷却被绕过、L3 走 urgent 档、L2 不再被 `big_gate` 提前挡住。压力区之前常规档可有条件跳过（便签里的"可忽略"只存在于常规档）。

8. **价目与经济学（rate 版）**：常规档的 `c_fix` / `kRt` / `rent` / 回本判定按价目卡的归一化三价 `[1, c, o]` 计算（`r_cr = 0` 时 `c` 退回 0.05；L3 钳制 `c* = min(c, 0.10)`、`o* = max(o, 50·c*)`），`rent` 按每步省下的 token 累积，`rent` 积累达到 `c_fix` 且回本次数达标才发常规邀请。价目卡按 `billing_mode` 取：
   - `metered`（默认）：有标价模型取内置价目快照（USD/1M），`price_overrides` 可按模型名覆盖 `[input, cache_read, output]`；
   - `local`（显式开启）：本地模型按**时间成本**折算成同单位三价，L2/L3 仍照常工作；综合小时成本 `C_h = local_power_kw × local_kwh_price_usd + local_depreciation_usd_per_hour`（电费 + 折旧，默认 `0.6 × 0.085 + 0.56 ≈ 0.611` USD/h），`c = C_h / 3600`，`r_in = c×1e6 / local_prefill_tok_s`、`r_cr = c×1e6 / (cache_read_speed_ratio × local_prefill_tok_s)`、`r_out = c×1e6 / local_decode_tok_s`（缓存写价再乘 `cache_write_multiplier`）；默认约 `[0.085, 0.0085, 2.12]` USD/1M，归一化 `[1, 0.10, 25]`；
   - `flat`（包月 / coding plan）：边际 token 价为 0 → `rent = 0`，常规经济档永不触发，只剩 urgent 档（绕过经济门槛）。
   `penro_preset` 选估计器预设：`latest`（默认，归档 miss 不衰减估计）、`paper-v1`（论文口径）、`experimental`（归档 miss 触发估计衰减）。
9. **单次提交批次上限（按档）**：常规档 `max_changes_econ` 默认 **4**，urgent 档 `max_changes_urgent` 默认 **8**；`retry` 继承原 grant 的档位上限。工具 schema 的 `changes` 仍是 1–8，但实际上限以邀请里写明的档位为准，超限提交会被拒并提示上限。
10. **邀请时机**：L3 邀请只在**不在工具链中**时发出（新用户轮开始 / 纯文本最终回合，均无待执行的工具调用）；工具调用中间态不发邀请，避免打断正在进行的工具链。一步一邀请、冷却与退避见下。

### L4：物理窗口兜底（`should_compress` + `compress`）

这是防止物理上下文窗口溢出的最后一道防线，复用 Hermes 官方压缩能力：

- **触发条件**：真实 token 数超过 `threshold_tokens` 时触发。
  - `threshold_tokens` 默认由 `threshold_percent`（默认 **0.8**）× 模型窗口大小计算得出（`update_model` 注入窗口时重算；若模型窗口为 0 则用 `context_length_default`，默认 **200,000**）。
  - 也可以显式设置 `threshold_tokens` 为 **> 0** 的整数来直接指定绝对阈值。
  - 比较符为 `prompt_tokens >= threshold_tokens`（且 `prompt_tokens > 0`，不在 30 秒失败冷却期内）。
- **执行流程**：
  1. **先备份**：把当前完整上下文落盘为 `official-<id>.txt`。
  2. **还原 L1 原文**：默认 `restore_raw_for_official: true` 会把当前上下文里的 L1 预览卡片还原成**原始完整工具结果**，再交给 Hermes 官方 `stock_compressor()` 做 LLM 大摘要——让官方压缩器看到完整信息，信息损失最小。
  3. **挂载回读指针**：大摘要完成后，在摘要消息末尾挂上 `[shadow:official:<id>]` 回读指针，并提示模型需要细节时用工具回读、**不要凭空编造码表**。
- **失败保护**：如果官方摘要失败（如 API 报错），自动进入 **30 秒冷却**，并**返回原消息列表**，不丢任何数据。
- **手动 `/compress` 的 L4 计数落盘**：用户手动执行 `/compress` 时，压缩可能跑在一次性临时引擎实例上，因此 L4 计数不能只留在临时实例的内存里，必须按会话目录落盘到 `<shadow>/<session_id>/` 下的持久状态；同时 `compress()` 完成后要同步刷新同目录的 `panel-status.json`。面板优先读 `panel-status.json`，修复前 `compress()` 不刷新它时，压缩本身已完成但胶囊上的 L4 计数会滞后（停在旧值）；修复后手动 `/compress` 应立即让胶囊计数递增（如 13→14），无需等下一轮请求。

---

## 幽灵请求：发现与根治

### 现象

早期版本把 L3 折叠邀请（`<live_compact_notice>`）作为一条**独立的 `role="user"` 消息**追加到请求末尾。模型读到它时，会把它当成一条全新的“人类指令”去执行——出现“幽灵请求”：莫名其妙地多出一个回合、模型以为用户又下达了新任务、甚至按提示里的示例去折叠与当前任务无关的区间。这类行为在日志里表现为：没有任何用户输入，却出现一次以插件提示为由的行动。

### 根因

问题不在提示内容，而在**消息形态**：

- 模型（OpenAI 与 Anthropic 的线格式都是如此）只看 `role`，不区分“系统插件提示”和“用户原话”——任何尾部的 `role="user"` 行都会被当作新的用户发言。
- 独立追加还会打乱消息计数与 tool_call 配对，并让 OpenAI / Anthropic 两边的线格式表现不一致。

### 根治（已上线）

`engine.py` 的 `_attach_notice_to_tail()`：

1. **永不追加独立 `role="user"` 行**——把 notice 合并进请求末尾**已有**的 `tool` 或真实 `user` 消息（内容拼接，不新增消息）。
2. 尾部是 `assistant` 消息（或无法识别）时**直接跳过本次提示**，宁可不提示也不伪造用户发言。
3. 合并后清除 `api_content` 旁路字段，确保线格式序列化用的是更新后的内容；不触碰工具调用配对。

效果：消息数不变、用户-工具配对不变、OpenAI / Anthropic 线格式行为一致；模型看到的是“上一条消息末尾附带的上下文提示”，而非一条新指令。回归测试见 `tests/test_anti_ghost_notice.py` 与 `tests/test_live_compact.py` 的 `test_l3_notice_invitation_and_fold_commit_roundtrip`（断言 notice 必须合并进最后一条消息、不得新增独立 user 行）。

### 自查

- 用 `live_compact_context(action="status")` 查看 `notices_sent`；若发现模型在无用户输入时“自发行动”，先检查请求末尾是否出现独立的 `<live_compact_notice>` user 行（旧版本特征）。
- 升级后用一次真实 L3 折叠验证：notice 应出现在最后一条 tool/user 消息的末尾，请求消息总数与折叠前相同。

---

## 配置项总表

以下 **71 个键**与 `engine.py` 中 `DEFAULTS` 字典的键**一一对应**，不多不少。它们均可放在 `config.yaml` 的 `context.live_compact:` 下（代码只把 `k in DEFAULTS` 的键合并进 `self.config`；未列出的键名如 `shadow_root` 在 YAML 中会被忽略）。其中只有 `enabled`、`shadow_dir`、`keep_rounds`、`l2_min_tokens`、`keep_round_tokens`、`engine_mode` 这 6 个键有对应的 `LC_*` 环境变量（另加 `LC_SHADOW_ROOT` 别名和会同时改两个 L2 阈值的 `LC_MIN_TOKENS`，详见上文「细粒度参数配置」）。完整可注释模板见 `config.example.yaml`。

> **类型注意**：YAML 中的布尔值请直接写 `true` / `false`，**不要加引号**写成 `"false"`——除 `LC_ENABLED` 外，代码对配置布尔值直接用 `bool(value)` 判断（`local_cut` / `ingress_offload` / `stage_fold` 等开关若传入非空字符串 `"false"` 会被当成真值）。

### 通用配置

| 键名 | 类型 | 默认值 | 对应环境变量 | 作用说明 |
| --- | --- | --- | --- | --- |
| `enabled` | bool | `true` | `LC_ENABLED` | 请求级投影总开关；设为 `false` 时 `select_context` 返回 `None`（不做 L1/L2/L3 投影，交回宿主原逻辑），但**不影响** Hermes 调用 `should_compress`/`compress` 的 L4 判定 |
| `engine_mode` | str | `"cloud"` | `LC_ENGINE_MODE` | 运行模式，可选 `"cloud"` 或 `"local"`；仅当为 `"local"` 且 `l2_cross_user` 为 `false` 时，L2 严格不跨最后一条用户消息 |
| `context_length_default` | int | `200000` | 无 | 模型窗口大小未知（`context_length == 0`）时的兜底窗口 token 数，用于计算默认 L4 `threshold_tokens` |
| `shadow_dir` | str | `""` | `LC_SHADOW_DIR` / `LC_SHADOW_ROOT` | Shadow 归档根目录；空字符串表示自动使用 `$HERMES_HOME/compaction-spine/shadow` |
| `shadow_max_mb` | int | `256` | 无 | Shadow 归档容量上限（MB，实际下限 `max(8, v)`）；超出后按 `raw-*` → `cut-*` → 其他优先级、同组内按修改时间从旧到新淘汰至 85% |

### L1 入站无损归档

| 键名 | 类型 | 默认值 | 对应环境变量 | 作用说明 |
| --- | --- | --- | --- | --- |
| `ingress_offload` | bool | `true` | 无 | 是否启用 L1 工具结果入站归档 |
| `read_tools` | list[str] | `["read", "read_file", "view", "fs_read"]` | 无 | 被视为 `read` 类的工具名单（不区分大小写），阈值硬编码 12,000 token（须 `total_tok > 12000` 或为超大输出才归档） |
| `rewrite_over_cache_ratio` | float | `4.0` | 无 | Penro 缓存经济学参数：缓存重写代价相对系数，影响普通工具约 1,300~12,000 token 动态阈值 |
| `output_over_cache_ratio` | float | `15.0` | 无 | Penro 缓存经济学参数：输出/保留代价相对系数，同时影响 L1 动态阈值与 L3 的 `c_fix` 输出代价项 |
| `ingress_large_chars` | int | `200000` | 无 | 超大输出字符数门槛（下限 `max(1, v)`）；`len(text) > ingress_large_chars` 时跳过 token 阈值直接归档 |
| `ingress_min_tokens` | int | `0` | **无**（`LC_MIN_TOKENS` 改的是 L2 阈值！） | 当 `> 0` 时取 `max(threshold, ingress_min_tokens)` 抬高 L1 归档门槛（对非超大输出 `not large` 的 `read`、报错和普通工具均生效；`large` 时跳过 token 检查） |
| `ingress_preview_tokens` | int | `650` | 无 | L1 预览卡片的 token 预算（代码下限 `max(100, v)`） |
| `exclude_tools` | list[str] | `["live_compact_context", "edit", "write", "todo_write"]` | 无 | 永不归档的工具名单（不区分大小写） |

> 补充说明：`read_tools` 优先级高于报错判断；非 `read` 的报错结果归档阈值为 `max(8000, 普通动态阈值)`（代码里 8000、12000 为写死常量）；普通工具的 Penro 动态阈值公式为 `int(min(12000, max(1300, round(650 + q * k_rt / (k_in + 10)))))`（`q` 初值 0.1，代码内部状态系数），约在 1,300 ~ 12,000 token 区间。

### L2 本地确定性小切

| 键名 | 类型 | 默认值 | 对应环境变量 | 作用说明 |
| --- | --- | --- | --- | --- |
| `local_cut` | bool | `true` | 无 | 是否启用 L2 正则本地小切（零模型调用，生成 `Spine extract.` 卡片） |
| `l2_min_tokens` | int | `48000`（未显式配置时按窗口自动） | `LC_L2_MIN_TOKENS`（注意 `LC_MIN_TOKENS` 也会覆盖它） | 触发**轮中修剪**的上下文 token 阈值（`total_tok >= l2_min_tokens`）。未显式配置时按上游 `hybridL2Start` 自动计算：`min(usable-margin, max(min(l2_start_floor, l2_start_ratio_cap*usable), l2_start_ratio*usable))`，200k 窗仍为 48000，1M 窗约 252,000 |
| `l2_turn_end_min_tokens` | int | `20000`（未显式配置时按窗口自动） | 无（仅 `LC_MIN_TOKENS` 会一并改写它） | 单轮结束（`on_turn_complete`）后触发**轮末 drain** 的 token 阈值（`total_tok >= l2_turn_end_min_tokens`）；未显式配置时按 `l2_min_tokens` 同比例派生 |
| `keep_round_tokens` | int | `32000` | `LC_KEEP_ROUND_TOKENS` | 轮末 drain 连切的目标：切到 `total_tok <= keep_round_tokens` 或 `total_tok < l2_min_tokens` 停止 |
| `keep_rounds` | int | `3` | `LC_KEEP_ROUNDS` | 保留最近 N 个完整工具轮原文不切割（`max(0, v)`） |
| `chunk_max` | int | `32000` | 无 | L2 单次贪心拼接相邻工具轮的最大 token 数（下限 `max(256, v)`；首个工具轮单元本身超限仍保留） |
| `chunk_min` | int | `1000` | 无 | L2 非轮中紧急状态（`total_tok < l2_min_tokens`）下切割的最小净省 token 数 |
| `l2_mid_turn_min_gain` | int | `8000` | 无 | 当 `total_tok >= l2_min_tokens` 时切割要求的最小净省 token 数 |
| `l2_cooldown_calls` | int | `4` | 无 | L2 轮中（非 drain）修剪的冷却间隔（单位：`select_context` 调用次数，`max(0, v)`） |
| `l2_cross_user` | bool | `false` | 无 | 是否允许在 `cloud` 模式下越过最后一条真实用户消息向左切（默认 `false` 保护当前用户轮；`local` 模式下无论此项为何均保护最后一条用户消息） |
| `big_gate` | int | `0`（auto） | 无 | 上下文 `total_tok >= big_gate` 后不再进行 L2 小切。`0` = 跟随可用窗口 `usable`（即 L4 阈值线，1M 窗约 839,000）；显式正数时按 `max(1000, v)` 生效 |
| `l2_start_ratio` | float | `0.30` | 无 | 未显式配置 `l2_min_tokens` 时，L2 起线占可用窗口的比例（对齐上游 `hybridL2Start`） |
| `l2_start_ratio_cap` | float | `0.55` | 无 | 小窗口时起线绝对值的封顶比例（`min(l2_start_floor, cap*usable)`） |
| `l2_start_floor` | int | `48000` | 无 | 起线比例的绝对基准（200k 窗口下 `0.30*usable` 恰为 48000） |
| `output_reserve_tokens` | int | `0` | 无 | 输出预留：`usable = min(context_length − output_reserve_tokens, 阈值线, usable_window_cap)`（≥ 0 钳制）；默认 0 不改变行为，不动 L4 阈值线 |
| `usable_window_cap` | int | `0` | 无 | 对齐上游 `penroUsableWindow`：`>0` 时把可用窗口 `usable` 封顶到该值（有效值 `min(阈值线, cap)`），L2 起线/`big_gate`/压力线/urgent 余量/经济门槛全部随之按更小窗口提前；**不修改 L4 阈值 `threshold_tokens`**，因此触发点永久低于 L4 线，不会锁死 |

> 补充：L2 卡片内 `KEEP` 段的字符预算为内置常量 **7000** 字符。

### L3 阶段折叠

| 键名 | 类型 | 默认值 | 对应环境变量 | 作用说明 |
| --- | --- | --- | --- | --- |
| `stage_fold` | bool | `true` | 无 | 是否启用 L3 阶段折叠（`<live_compact_notice>` 邀请模型提交摘要） |
| `min_fold_saving` | int | `12000` | 无 | 显式配置时作为普通档经济门槛下限（`saved >= max(min_fold_saving, c_fix * fold_conservatism)`）；**未显式配置**时按 `min(0.20*usable, clamp(fold_relief_min, fold_relief_max, fold_relief_ratio*usable))` 自动缩放（200k 窗 12,000；1M 窗 32,000） |
| `fold_conservatism` | float | `1.0` | 无 | 折叠保守度系数，乘在固定代价 `c_fix` 上（下限 `max(0.0, v)`）；值越大越不容易发起折叠邀请 |
| `rewrite_penalty_ratio` | float | `0.45` | 无 | 折叠点后后缀的缓存重写惩罚系数（`c_fix = suffix_tokens * rewrite_penalty_ratio + est_card_tok * output_over_cache_ratio * 0.08`） |
| `fold_cooldown_calls` | int | `8` | 无 | L3 折叠邀请的基础冷却调用次数；忽略提醒后冷却按 `min(32, base * 2**...)` 退避 |
| `hard_urgent_margin_tokens` | int | `0`（auto） | 无 | `0` = 跟随上游 `brakingMargin`（见下）；`>0` 时用固定绝对紧急余量（距窗口剩余空间 `<= 该值` 进 urgent 模式） |
| `fold_max_chars` | int | `32000` | 无 | 单段折叠摘要允许的最大字符数（代码下限 `max(256, v)`，工具参数校验上限） |
| `max_changes_econ` | int | `4` | 无 | 常规（econ）档单次 `fold` 提交的 `changes` 上限（邀请里写 1~4） |
| `max_changes_urgent` | int | `8` | 无 | urgent 档单次 `fold` 提交的 `changes` 上限（邀请里写 1~8）；`retry` 继承原 grant 的档位上限 |
| `fold_retry` | bool | `true` | 无 | fold 校验失败或 `find` 命中后，下一轮发一次 scoped retry 邀请（只含失败/命中的标签，附推荐区间） |
| `urgent_min_relief` | int | `256` | 无 | urgent/retry 档绕过经济门槛后的最小净省 token（上游 `MIN_URGENT_RELIEF`） |
| `urgent_gap_calls` / `urgent_cooldown_calls` | int | `4` / `4` | 无 | 两次 urgent 邀请的最小间隔（每步可重发一次）及 urgent 冷却 |
| `braking_p90_mult` / `braking_padding_tokens` | float/int | `2.0` / `400` | 无 | `brakingMargin = clamp(max(mult*p90, gMax)+pad, braking_min_tokens, min(braking_max_fraction*usable, braking_max_tokens))` |
| `braking_min_tokens` / `braking_max_tokens` / `braking_max_fraction` | int/int/float | `12000` / `24000` / `0.35` | 无 | 紧急区余量的绝对上下限与窗口比例封顶 |
| `post_fold_gap_calls` / `post_l3_gap_calls` | int | `8` / `4` | 无 | fold 成功后常规档静默调用数；紧邻已有 span 的后续邀请最小间隔 |
| `fold_occupancy_floor` / `fold_occupancy_ratio` / `fold_occupancy_cap` | int/float/int | `16000` / `0.08` / `96000` | 无 | 常规档占位门槛：`latest >= min(0.45*usable, cap, floor + ratio*usable)` |
| `fold_relief_ratio` / `fold_relief_cap_ratio` / `fold_relief_min` / `fold_relief_max` | float/float/int/int | `0.04` / `0.20` / `12000` / `32000` | 无 | 常规档 `minRelief = min(cap_ratio*usable, clamp(min, max, ratio*usable))` |
| `fold_self_pay_ratio` / `fold_min_self_pay` | float/int | `0.10` / `4000` | 无 | 每个 range 必须自付预期摘要成本（`ratio` 比例 / `min_self_pay` 绝对下限） |

### L3 经济学 / 价目

| 键名 | 类型 | 默认值 | 对应环境变量 | 作用说明 |
| --- | --- | --- | --- | --- |
| `billing_mode` | str | `"metered"` | 无 | 计费口径：`metered`（默认，按标价取价目卡）/ `local`（显式，本地时间成本费率卡，L2/L3 照常）/ `flat`（包月，`rent=0`，常规档永不触发，只剩 urgent） |
| `local_power_kw` | float | `0.6` | 无 | 本地整机功耗（kW），折算电费 |
| `local_kwh_price_usd` | float | `0.085` | 无 | 电价（USD/kWh） |
| `local_depreciation_usd_per_hour` | float | `0.56` | 无 | 设备折旧折算的每小时成本（USD/h） |
| `local_prefill_tok_s` | int | `2000` | 无 | 本地 prefill 速度（token/s），决定 `r_in` |
| `local_decode_tok_s` | int | `80` | 无 | 本地 decode 速度（token/s），决定 `r_out` |
| `cache_read_speed_ratio` | float | `10.0` | 无 | 缓存读速度相对 prefill 的倍数（决定 `r_cr`） |
| `cache_write_multiplier` | float | `1.0` | 无 | 缓存写价相对缓存读价的倍数 |
| `penro_preset` | str | `"latest"` | 无 | 估计器预设：`latest`（默认，归档 miss 不衰减）/ `paper-v1`（论文口径）/ `experimental`（归档 miss 衰减估计） |
| `active_work_hysteresis` | float | `2.0` | 无 | active 区迟滞倍数，避免 done/active 边界抖动 |
| `price_overrides` | dict | `{}` | 无 | 模型名 → `[input, cache_read, output]`（USD/1M），覆盖内置价目快照 |

> 本地费率卡公式：`C_h = local_power_kw × local_kwh_price_usd + local_depreciation_usd_per_hour`；`c = C_h / 3600`；`r_in = c×1e6 / local_prefill_tok_s`、`r_cr = c×1e6 / (cache_read_speed_ratio × local_prefill_tok_s)`、`r_out = c×1e6 / local_decode_tok_s`。默认约 `[0.085, 0.0085, 2.12]` USD/1M。

### L4 官方窗口兜底

| 键名 | 类型 | 默认值 | 对应环境变量 | 作用说明 |
| --- | --- | --- | --- | --- |
| `threshold_percent` | float | `0.8` | 无 | 占模型上下文窗口的比例，用于计算默认 `threshold_tokens`（有效窗口 × 该比例） |
| `threshold_tokens` | int | `0` | 无 | 显式指定触发 L4 的绝对 token 阈值；**> 0** 时优先生效，否则按 `threshold_percent` 计算 |
| `restore_raw_for_official` | bool | `true` | 无 | 交给官方 `stock_compressor()` 前，把上下文中的工具输出从 L1 归档还原为原始完整工具结果（官方压缩前的 `official-*.txt` 备份本身也总是写入还原后的完整原文） |

---

## 内置工具 `live_compact_context`

引擎通过 `get_tool_schemas()` 自动向 Hermes 暴露工具 **`live_compact_context`**。它是模型自助回读原文、搜索可折叠区间、提交折叠摘要和查询统计的唯一入口。

> **注意**：工具能否注入模型，取决于 `enabled_toolsets` 与 `platform_toolsets`（各平台显式列表，含空列表 `[]`）是否允许 `"context_engine"` 工具集。如果模型说找不到 `live_compact_context`，请先跳到 [`enabled_toolsets` 与 `platform_toolsets` 工具注入排坑](#enabled_toolsets-与-platform_toolsets-工具注入排坑)，或直接运行 `diagnose.py --fix --hermes-home "$HERMES_HOME"` 自动补齐。

### `action="read"`：回读磁盘归档原文

读取 Shadow 归档内容，返回前进行 **SHA-256 哈希校验**与**会话归属验证**，绝不返回被篡改或属于其他会话的归档。

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `target` | string | 必填 | 归档目标：`ingress:<tool_call_id>`、`cut:<id>`、`fold:<id>`、`official:<id>`、`fold:index`；支持 `target#L10-L20` 指定行区间 |
| `offset` | int | `1` | 起始行号 |
| `limit` | int | `120` | 读取行数，**上限 500** |
| `column` | int | — | 单行续读时的列偏移（用于超宽单行断点续读） |
| `query` | string | — | 行内字面关键词过滤，只返回包含该子串的行 |

**指针与 `target` 的对应关系**：卡片里看到的指针形如 `[shadow:ingress:<tool_call_id>]` 或 `[shadow:official:<id>]`，传给 `read` 的 `target` 时去掉 `shadow:` 前缀即可，即：

- 卡片指针 `[shadow:ingress:call_abc123]` → `target` 填 `"ingress:call_abc123"`
- 摘要末尾 `[shadow:official:f0001]`（示例 ID） → `target` 填 `"official:<对应id>"`
- 想先看有哪些折叠归档 → `target` 填 `"fold:index"`

示例（模型工具调用参数）：

```json
{"action": "read", "target": "ingress:call_abc123#L1-L80", "offset": 1, "limit": 80}
```

### `action="find"`：搜索可折叠组

| 参数 | 类型 | 说明 |
| --- | --- | --- |
| `queries` | string[] | **1~8 个**字面关键词子串，每个长度 **≤ 512 字符** |

在当前上下文的可折叠组中搜索，最多返回 **20 个** `{id, tokens, cue}` 命中组摘要，供模型挑选区间后再调用 `fold`。

```json
{"action": "find", "queries": ["Traceback", "数据库连接"]}
```

### `action="fold"` / `action="replace"`：提交阶段摘要或替换区间

| 参数 | 类型 | 说明 |
| --- | --- | --- |
| `changes` | array | **1~8 个**变更对象，每个含 `{start_id, end_id?, text, override?}` |
| `start_id` / `end_id` / `text` | — | 顶层单段简写：也可不包 `changes`，直接传顶层 `start_id` / `end_id`（可选）/ `text` |

- `text` 为摘要字符串时执行折叠替换；`text` 为 **`null`** 时执行可逆删除（留下 `<live_compact_deleted/>` 占位和归档 ID）。
- **先全部校验，再原子提交**：提交前会一次性校验整批变更，包括：
  - 区间连续性（以及 `g0001` 等标签属于当前邀请的同一连续段、归属当前会话）
  - 工具配对完整性（不能切断 tool_calls / tool 配对）
  - 最小净省门槛（非 urgent 且未 `override` / 非 `replace` 时须满足 `saving >= max(256, int(removed_tokens * 0.01))`）
  - `text` 长度 **≤ `fold_max_chars`**（默认 32,000）
- **任何一个不合格，整批拒绝**，不破坏当前状态；全部通过后，先落盘 `fold-<id>.txt` 原文，成功后才替换投影。

示例：

```json
{
  "action": "fold",
  "changes": [
    {"start_id": "g0001", "end_id": "g0008", "text": "已完成依赖安装与配置检查，关键结论：……"}
  ]
}
```

单段可逆删除简写：

```json
{"action": "fold", "start_id": "g0010", "end_id": "g0012", "text": null}
```

### `action="status"`：查看压缩统计

返回当前引擎的统计数据，例如：

- `l1_offloads`、`l1_saved_tokens`（L1 归档次数与节省 token）
- `l2_cuts`、`l2_saved_tokens`（L2 小切次数与节省 token）
- `l3_folds`、`l3_saved_tokens`（L3 折叠次数与节省 token）
- `active_spans`（当前活动区间数）等

两种查看方式：

1. **直接在对话里让模型调用**（推荐，最省事）：
   > 帮我调用 `live_compact_context`，参数 `{"action": "status"}`，把 L1/L2/L3 各层节省了多少 token 列出来。
2. **自己写 Python 脚本查询**：在能拿到当前会话引擎实例（或通过 Hermes 的 ContextEngine 管理入口获取引擎对象）的 Python 环境里，直接调用引擎实例的 `get_status()` 方法读取统计字典。由于引擎不修改会话数据库，统计仅反映当前引擎实例内存中的运行计数。

---

---

## Hermes Desktop 面板与可视化设置（v0.2.0 新增）

从 v0.2.0 起，本插件自带 **Hermes Desktop 桌面面板**、**Web Dashboard 页面**和 **Settings 参数设置页**，无需 `npm` 或任何前端构建步骤（纯运行时 ESM / IIFE）。

### 面板包含什么功能？
- **底部状态栏「LC」胶囊**：点击展开/收起详情浮层；显示当前上下文占用、四层（L1 入站归档 / L2 本地小切 / L3 阶段折叠 / L4 官方压缩）各自执行次数与累计节省 token。
- **概览与实时控制（Freeze / 禁用 / 立即折叠邀请）**：
  - **❄️ 冻结（Freeze）/ ▶️ 解冻**：冻结后 L1/L2/L3 停止压缩与折叠写入（`fold`/`replace` 也会被拒），但 `live_compact_context` 的 `read`/`find` 回读和 L4 官方防爆窗压缩仍然保留（与 DSH 的 Freeze 语义一致）。
  - **⏸ 禁用（Disable）/ 启用**：关闭/恢复插件的上下文投影压缩。
  - **🔄 立即触发折叠邀请**：忽略冷却让引擎在下一次请求时强制评估并发一次 `<live_compact_notice>` 给模型。
- **参数设置面板（两处都能改）**：
  1. 面板内「参数设置」标签页；
  2. Hermes Desktop 设置页的 **Settings ▸ Plugins ▸ Live Compact**（含子页面）。
  提供两种保存方式：
  - **会话级热生效（`保存为热生效`）**：写入 `<session_dir>/panel-overrides.json`，引擎在下一次 `select_context` 时按文件 mtime 毫秒级热加载，**不用重启**；
  - **永久写入 `config.yaml`（`永久保存`）**：写入 `context.live_compact` 配置块（写前自动备份 `config.yaml.bak-live-compact-*`），下次启动或新会话生效。
- **归档原文浏览器**：列出最近的 `cut:` / `fold:` / `official:` 归档，点击即可在面板里按行查看压缩前的原文（支持分页）。

### 开启面板前必须做的一步配置（非常重要！）
Hermes 官方安全机制规定（GHSA-mcfc-hp25-cjv7）：**用户插件的后端 Python API 只有在显式列入 `plugins.enabled` 白名单时才会被加载**——哪怕 `context.engine` 已经指向它！

因此，想让面板能连上后端（拉取状态、点 Freeze、改参数），请在 Hermes 的 `config.yaml` 中同时写：

```yaml
context:
  engine: "live_compact"          # 注意下划线目录名

plugins:
  enabled:
    - "live_compact"              # 必须加这一项，否则前端能看到胶囊，但后端 API 不挂载（404）
  disabled: []                    # 确保里面没有 live_compact
```

> 为什么只用 `context.engine` 时引擎能跑，而面板必须加 `plugins.enabled`？
> 因为上下文引擎走的是独立的 `ContextEngine` 目录发现通道（按 `context.engine` 选目录加载），而面板的 FastAPI 路由（`/api/plugins/live_compact/...`）走的是 Hermes 通用 Web 插件加载通道，后者有 `plugins.enabled` 白名单门控（同时热挂载失败时也可在界面点击开关触发一次首请求热挂载 `_try_hot_mount_plugin_api`）。
>
> **推荐默认把 `live_compact` 加入 `plugins.enabled`**：这样即使当前不打开面板也不会有任何副作用，日后打开桌面 LC 面板或 Web 仪表盘时不会因 404 踩坑（`diagnose.py --fix` 默认就是这么做的）。另外注意：面板 API 跑在 Desktop 的 `hermes serve` 后端进程里，改完 `plugins.enabled` 后若面板仍 404，请**重开 Hermes Desktop**，而不是只重启 gateway。

### 面板文件结构（随插件一起安装到 `plugins/live_compact/`）
```text
$HERMES_HOME/plugins/live_compact/
├── __init__.py                  # ContextEngine 入口
├── engine.py                    # 四层引擎（含 panel-status.json 快照 & 热覆盖重载）
├── archive.py / cards.py
├── plugin.yaml                  # name: live_compact
├── desktop/
│   └── plugin.js                # Hermes Desktop 运行时桌面插件（底部胶囊 + 详情浮层 + Settings 页）
└── dashboard/
    ├── manifest.json            # Web Dashboard 插件清单（name: live_compact, api: plugin_api.py）
    ├── plugin_api.py            # FastAPI 后端路由（挂载于 /api/plugins/live_compact/）
    └── dist/index.js            # Web Dashboard 内嵌页面（IIFE，免构建）
```

桌面端启动时会自动发现 `plugins/live_compact/desktop/plugin.js` 并把它物化到 `$HERMES_HOME/desktop-plugins/live_compact/` 加载，且支持热重载；在 Web 浏览器版里同理。若你只想手动安装前端部分，也可以单独把 `desktop/plugin.js` 拷到 `$HERMES_HOME/desktop-plugins/live_compact/plugin.js`（此时仍需保留上面的 `plugins/live_compact/` 后端目录）。

### 进程隔离说明（重要架构细节）
Hermes 中运行会话的 Gateway/Agent 进程与提供 Web/面板接口的 Dashboard 进程**可能不是同一个进程**。本插件不依赖进程内单例共享状态，而是通过会话归档目录下的两个原子 JSON 文件进行跨进程通信：
- **引擎 → 面板**：`<shadow>/<session_id>/panel-status.json`（引擎每次请求/用量更新时节流写入：token、四层统计、活跃卡片列表、当前生效配置）；
- **面板 → 引擎**：`<shadow>/<session_id>/panel-overrides.json`（面板写入 `freeze` 开关、`overrides` 参数覆盖、`force_fold_invite_at` 时间戳；引擎按 `mtime` 热加载）。
- **`compress()` → 面板（手动 `/compress`）**：手动 `/compress` 可能跑在一次性临时引擎实例上，L4 计数要按会话目录落盘，且 `compress()` 完成后须同步刷新 `panel-status.json`（面板优先读它）；否则压缩已完成、胶囊计数仍停在旧值。修复后应立即递增（如 13→14），详见 `TROUBLESHOOTING.md` **C17**。

因此只要 Gateway 和 Dashboard 共享同一个 `$HERMES_HOME`（或同一个 `shadow_dir` 挂载路径），面板上看到的数据和点的开关就是实时准确的。若面板显示「尚未收到引擎状态（engine 未运行或未产生 panel-status.json）」，先在当前会话发一条消息跑一轮即可。

---

## 适用版本与注意事项

### Hermes 版本契约要求

本插件依赖 Hermes 较新的 Context Engine 插件契约与请求级投影接口。你的 Hermes 需要同时满足：

1. 存在 `agent/context_engine/contract.py`（定义 `ContextEngine` ABC）。
2. `agent/conversation_loop.py` 中调用了 `select_context`（支持请求级投影）。
3. 支持 `config.yaml` 中的 `context.engine` 配置项。

**如果 Hermes 版本较旧**（没有 `ContextEngine` 或没有 `select_context`），引擎会退化：

- 只走 `compress` 阈值压缩（相当于失去 `select_context` 的逐请求 L1/L2/L3 投影效果）；或者
- 在加载时判定接口不可用，回退到 Hermes 内置的 `compressor`。

**自检命令（请在 Hermes 自己的 Python 虚拟环境里执行）**：

先激活 Hermes 使用的虚拟环境（或直接用该虚拟环境的 `python` 可执行文件绝对路径），然后运行：

```bash
# 1) 检查 ContextEngine ABC 是否存在（能打印出类对象而不报 ModuleNotFoundError / ImportError 即通过）
python -c "import agent.context_engine as m; print(m.ContextEngine)"

# 2) 检查 contract.py 文件位置
python -c "import agent.context_engine.contract as c; print(c.__file__)"

# 3) 检查 conversation_loop.py 是否调用了 select_context（输出文件路径和 True 即通过）
python -c "import agent.conversation_loop as m, inspect; s = inspect.getsource(m); print(m.__file__); print('select_context in loop:', 'select_context' in s)"
```

如果你就在 Hermes 源码 checkout 根目录下，也可以直接用 `grep`：

```bash
ls agent/context_engine/contract.py
grep -n "select_context" agent/conversation_loop.py
grep -n "context_engine" agent/agent_init.py
```

### `enabled_toolsets` 与 `platform_toolsets` 工具注入排坑

Hermes 通过工具集（toolsets）白名单裁剪注入给模型的工具。结合源码事实：
- `agent/agent_init.py:1890-1894`：只有当 `agent.enabled_toolsets` 为 `None`（不限制）或列表中显式包含 `'context_engine'` 时，Hermes 才注入 `context_compressor.get_tool_schemas()` 的工具（`live_compact_context`）。
- `hermes_cli/tools_config.py:335-345`：`platform_toolsets` 中某平台只要是**显式列表（含空列表 `[]`）**，Hermes 就按该平台列表决定工具集，不再沿用全局默认全量工具集。因此即使顶层 `enabled_toolsets` 没限制，`platform_toolsets` 下 `cli` / `desktop` / `telegram` 等平台列表不含 `"context_engine"` 时，**对应平台的模型依然拿不到 `live_compact_context` 工具**。

**典型踩坑场景（本机实测最高发）**：
1. `config.yaml` 里有 `platform_toolsets: {cli: [...], desktop: [...], telegram: []}` 这类平台白名单，列表里没有 `context_engine`（注意空列表 `[]` 也是显式列表，同样会屏蔽工具！）。
2. 旧版 `diagnose.py` 只检查 `enabled_toolsets` 漏检 `platform_toolsets`，导致自检报告 `healthy: true`，模型实际却没有工具。新版 `diagnose.py` 已新增 `platform_toolsets` 缺 `context_engine` 的 WARN 检查，`--fix` 会自动补齐所有已存在的列表型平台值（含 `[]`）和列表型 `enabled_toolsets`。

**症状**：
- 模型反馈工具列表里没有 `live_compact_context`，或调用报 `Unknown tool`；
- L1/L2 归档仍在后台发生（上下文里出现了 `cut:` 指针或 `Spine extract.` 卡片），但模型无法调用 `read` 回读原文，也无法响应 L3 `fold` 折叠邀请。

**推荐修复（一键自动精准修复，首选）**：

```bash
python3 "$HERMES_HOME/plugins/live_compact/diagnose.py" --fix --hermes-home "$HERMES_HOME"
# 然后按当前运行环境安全重启（gateway 内会话用排干 reload，Desktop 会话重开 Desktop 或新开会话）
systemctl --user reload hermes-gateway
```

**手动修改示例**（精准追加 `"context_engine"`，保留各列表原有项）：

```yaml
# 顶层 enabled_toolsets 若是列表，加入 context_engine（若为 null/未写则无需改）：
enabled_toolsets:
  - context_engine
  # ... 保留你原本需要的其他工具集

# platform_toolsets 下每个已存在的列表（包括空列表 []）都加上 context_engine：
platform_toolsets:
  cli:
    - context_engine
    # ... 该平台其他原有工具集
  telegram:
    - context_engine
    # 原本若是 telegram: []，加上 - context_engine 即可（或按需求保留其他项）
```

> **为什么不优先推荐改成 `null`**：把 `enabled_toolsets` 或 `platform_toolsets` 设为 `null`（或删除该键）确实能让工具恢复默认注入，但会**改变全部工具集的继承与裁剪行为**（把用户刻意屏蔽的平台工具也放出来）。因此优先推荐只往已有列表里加 `"context_engine"`，由 `diagnose.py --fix` 自动处理最稳妥。改完后重启对应 Hermes 进程/会话生效。

### `compression.in_place` 与本引擎的关系

Hermes 自身有原地压缩配置 `compression.in_place`。本引擎的 `compress()` 委托给 **`host.stock_compressor()`（Hermes 官方内置压缩器）** 执行：

- 当触发 L4 时，遵循宿主正常的压缩提交事务流程。
- 即便 L4 真的发生了上下文大摘要替换，由于我们在执行前已经把完整上下文落盘为 `official-<id>.txt`（`[shadow:official:<id>]`），模型仍然可以用 `live_compact_context(action="read", target="official:<id>")` 找回原文细节。
- 日常的 L1 / L2 / L3 全部通过 `select_context()` 请求级投影完成，不依赖也不改写持久化会话日志。

---

## 排错速查

| 症状 | 可能原因 | 解决方法 |
| --- | --- | --- |
| 启动日志没有 `Using context engine: live-compact`，仍用官方压缩 | `context.engine` 写成了 `"live-compact"`（横线）或路径多套了一层目录 | 改为 `"live_compact"`（下划线），确认文件直接在 `plugins/live_compact/` 下 |
| 启动日志提示插件被禁用并回退 `compressor` | `plugins.disabled` 里包含 `live_compact` | 从 `plugins.disabled` 移除 `live_compact`，重启 Hermes |
| 改了 `config.yaml` 没反应 | Hermes 进程未重启，或只 reload 了 gateway 但没重开 Desktop | 重开 CLI；gateway 内会话用 `systemctl --user reload hermes-gateway` 排干重启；桌面面板问题重开 Hermes Desktop |
| 模型找不到 `live_compact_context` 工具（自检却 healthy） | `platform_toolsets` 下某平台显式列表（含 `[]`）或 `enabled_toolsets` 列表未包含 `"context_engine"` | 运行 `diagnose.py --fix --hermes-home "$HERMES_HOME"` 自动补齐（优先于设为 `null`） |
| 面板能看到「LC」胶囊，但点开 404 / 无数据 | 只重启了 gateway 没重开 Desktop（`hermes serve` 未重新挂载 API），或 `plugins.enabled` 未含 `live_compact` | 确认 `plugins.enabled` 含 `live_compact` 后重开 Hermes Desktop（见 C09/C16） |
| 手动 `/compress` 后胶囊 L4 计数不递增（停在旧值，如 13） | `/compress` 可能跑在一次性临时引擎实例上，计数未按会话目录落盘，或 `compress()` 未同步刷新面板优先读取的 `panel-status.json` | 确认已更新插件并重载引擎后重试；修复后应立即 13→14（见 `TROUBLESHOOTING.md` **C17**） |
| `config.yaml` 多出几十个默认键 / `${...}` 密钥占位变明文 / 改错文件 | 用 `load_config()` + `save_config()` 全量覆写，或旧版 `--fix` 未按 `--hermes-home` 读写 | 从 `config.yaml.bak-live-compact-*` 恢复；改用新版 `diagnose.py --fix` 或直改目标 YAML（见 C15） |
| Agent 自己重启 gateway 后当前回复中断丢失 | 会话跑在 `hermes-gateway.service` 内却执行了 `systemctl restart` | 重发上一条消息即可恢复；以后改用 `systemctl --user reload hermes-gateway`（见 C16） |
| 旧版 Hermes 上只触发大摘要、没有卡片 | Hermes 缺少 `ContextEngine` 或 `select_context` 支持 | 运行自检命令确认；升级 Hermes 到支持 ContextEngine 契约的版本 |
| 回读提示哈希或归属校验失败 | 归档文件被外部手动改动/移动，或跨会话读取 | 不要手动编辑 `compaction-spine/shadow` 下的文件；只在同一会话内回读对应 ID |

---

## 许可证

本项目采用 **MIT 许可**（见 [`LICENSE`](./LICENSE)），跟随上游 DSH-live-compact（MerkyorLynn）的许可选择。允许自由使用、修改、分发与商用，唯一条件是保留版权与许可声明。

致敬与来源说明见上文「[致敬与来源](#致敬与来源)」。作者立场声明（关于训练数据）见「[一点立场：关于训练数据（作者声明）](#一点立场关于训练数据作者声明)」，该声明不构成对 MIT 许可的额外限制。

---

## 回滚与卸载

### 100% 无损回滚到官方压缩器（推荐）

因为 `live_compact` 通过请求级投影工作，**从不修改 Hermes 的持久化会话历史**，所以回滚极其简单：

1. 用自带脚本一键回滚（自动备份目标 `config.yaml`）：
   ```bash
   export HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
   python3 "$HERMES_HOME/plugins/live_compact/diagnose.py" --rollback-to-compressor --hermes-home "$HERMES_HOME"
   ```
2. 或者手动编辑 `$HERMES_HOME/config.yaml`，二选一：
   - 把 `context.engine` 改回 `"compressor"`：
     ```yaml
     context:
       engine: "compressor"
     ```
   - 或者直接删除 `context.engine` 这一行（恢复 Hermes 默认行为）。
3. 安全重启 Hermes 进程使其生效（CLI 退出重开；gateway 内当前会话用 `systemctl --user reload hermes-gateway` 排干重启，避免自杀式 `restart`）。

重启后**下一次请求立刻 100% 使用原始完整历史 + 官方内置压缩器**。**不需要任何“恢复数据库”“导出导入会话”的操作。**

### 回滚到上一个插件文件版本

如果安装新版本后想退回旧文件（比如行为差异），安装脚本之前已经自动备份过旧目录：

```bash
# bash 示例（先确认具体备份目录名）
ls -d ~/.hermes/plugins/live_compact.bak-*
rm -rf ~/.hermes/plugins/live_compact
mv ~/.hermes/plugins/live_compact.bak-YYYYMMDD-HHMMSS ~/.hermes/plugins/live_compact
# 然后把 config.yaml 的 context.engine 保持为 "live_compact"（或 "compressor"），重启 Hermes
```

```powershell
# PowerShell 示例
Get-ChildItem "$HOME\.hermes\plugins\live_compact.bak-*"
Remove-Item "$HOME\.hermes\plugins\live_compact" -Recurse -Force
Move-Item "$HOME\.hermes\plugins\live_compact.bak-YYYYMMDD-HHMMSS" "$HOME\.hermes\plugins\live_compact"
```

### 完全卸载

1. 按上文先把 `config.yaml` 的 `context.engine` 改回 `"compressor"` 并重启 Hermes（避免卸载后配置指向不存在的引擎）。
2. 把插件目录移走或删除（同样把路径里的 `~/.hermes` 换成你的 `$HERMES_HOME`）：
   ```bash
   # 移走（可恢复）或 rm -rf 删除
   mv ~/.hermes/plugins/live_compact ~/live_compact.uninstalled
   ```
   Windows PowerShell：
   ```powershell
   Move-Item "$HOME\.hermes\plugins\live_compact" "$HOME\live_compact.uninstalled"
   ```
3. **可选清理磁盘归档**：如果不再需要回读历史原文备份，可以手动删除 Shadow 归档目录下的对应会话文件或整个目录：
   ```text
   $HERMES_HOME/compaction-spine/shadow
   ```
   （注意：删除后，`official:` / `ingress:` 等历史回读指针将无法再找回原文；Hermes 自身的会话数据库不受影响。）
