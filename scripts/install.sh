#!/usr/bin/env bash
# live_compact 安装脚本（POSIX 兼容，可用于 Linux / macOS / WSL）
#
# 用法：
#   bash scripts/install.sh [HERMES_HOME]
#
# HERMES_HOME 优先级：$1 位置参数 > 环境变量 HERMES_HOME > 默认 $HOME/.hermes
#
# 安全保证：
#   1. 若目标目录已存在，先整体移动备份为 live_compact.bak-YYYYMMDD-HHMMSS 再安装。
#   2. 只拷贝仓库 live_compact/ 子目录的内容（不多套一层目录），排除 __pycache__ 和 *.pyc。
#   3. 绝不自动读取或覆写你的 config.yaml，只在最后打印手动修改说明与回滚方法。

set -eu

print_usage() {
  cat <<'EOF'
用法: bash scripts/install.sh [HERMES_HOME]

参数:
  HERMES_HOME   Hermes 主目录（默认取环境变量 HERMES_HOME，未设置则为 $HOME/.hermes）
  -h, --help    显示本帮助

示例:
  bash scripts/install.sh
  bash scripts/install.sh /path/to/.hermes
  HERMES_HOME=/path/to/.hermes bash scripts/install.sh
EOF
}

case "${1:-}" in
  -h|--help)
    print_usage
    exit 0
    ;;
esac

HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
if [ "${1:-}" != "" ]; then
  HERMES_HOME="$1"
fi

# 定位仓库根目录与源码目录（脚本位于 <repo>/scripts/install.sh）
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
REPO_ROOT=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
SRC_DIR="$REPO_ROOT/live_compact"

if [ ! -d "$SRC_DIR" ]; then
  echo "[错误] 找不到源码目录: $SRC_DIR" >&2
  echo "请确认在完整的 hermes-live-compact 仓库中运行本脚本。" >&2
  exit 1
fi

if [ ! -f "$SRC_DIR/plugin.yaml" ] && [ ! -f "$SRC_DIR/__init__.py" ]; then
  echo "[错误] $SRC_DIR 下未找到 plugin.yaml 或 __init__.py，目录内容看起来不完整。" >&2
  exit 1
fi

PLUGINS_DIR="$HERMES_HOME/plugins"
TARGET_DIR="$PLUGINS_DIR/live_compact"
BACKUP_DIR=""
SUCCESS=0

# 异常退出时若已把旧目录移走但新目录未装完，尝试自动回滚旧目录
restore_on_failure() {
  if [ "$SUCCESS" -ne 1 ] && [ -n "$BACKUP_DIR" ] && [ -d "$BACKUP_DIR" ]; then
    echo "[警告] 安装未完成，正在尝试从备份恢复旧版本: $BACKUP_DIR" >&2
    rm -rf "$TARGET_DIR"
    if mv "$BACKUP_DIR" "$TARGET_DIR"; then
      echo "[恢复] 旧版本已恢复到 $TARGET_DIR" >&2
    else
      echo "[严重] 自动恢复失败！请手动执行: mv \"$BACKUP_DIR\" \"$TARGET_DIR\"" >&2
    fi
  fi
}
trap restore_on_failure 0
trap 'exit 1' INT TERM HUP

echo "==> Hermes 主目录 (HERMES_HOME): $HERMES_HOME"
echo "==> 源码目录: $SRC_DIR"
echo "==> 目标安装目录: $TARGET_DIR"

mkdir -p "$PLUGINS_DIR"

# 若目标已存在（目录、文件或符号链接），先完整移走备份
if [ -e "$TARGET_DIR" ] || [ -L "$TARGET_DIR" ]; then
  BACKUP_DIR="$PLUGINS_DIR/live_compact.bak-$(date +%Y%m%d-%H%M%S)"
  _tries=0
  while [ -e "$BACKUP_DIR" ]; do
    _tries=$((_tries + 1))
    if [ "$_tries" -gt 10 ]; then
      echo "[错误] 备份目录名持续冲突: $BACKUP_DIR" >&2
      exit 1
    fi
    sleep 1
    BACKUP_DIR="$PLUGINS_DIR/live_compact.bak-$(date +%Y%m%d-%H%M%S)"
  done
  echo "==> 检测到已存在的插件目录，先备份到: $BACKUP_DIR"
  mv "$TARGET_DIR" "$BACKUP_DIR"
fi

# 拷贝 SRC_DIR 的内容（注意 /. 避免多套一层 live_compact）
mkdir -p "$TARGET_DIR"
cp -R "$SRC_DIR/." "$TARGET_DIR/"

# 排除 __pycache__ 和 *.pyc
find "$TARGET_DIR" -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true
find "$TARGET_DIR" -type f -name '*.pyc' -exec rm -f {} + 2>/dev/null || true

SUCCESS=1

cat <<EOF

============================================================
 live_compact 文件安装完成！
============================================================
安装位置:   $TARGET_DIR
$(if [ -n "$BACKUP_DIR" ]; then echo "旧版备份:   $BACKUP_DIR"; else echo "旧版备份:   无（首次安装）"; fi)
诊断脚本:   $TARGET_DIR/diagnose.py
排错手册:   $TARGET_DIR/TROUBLESHOOTING.md

【重要】安装脚本本身没有改动你的 config.yaml（$HERMES_HOME/config.yaml）。
接下来请选择「方式一（首选推荐）」或「方式二（手动配置）」完成启用：

============================================================
方式一（首选推荐 / 最省事，推荐直接交给 AI Agent 执行）：
  运行安装后的自检修复脚本自动完成配置合并与备份：

    python3 "$TARGET_DIR/diagnose.py" --fix --hermes-home "$HERMES_HOME"

  随后再运行一次自检，确认输出包含 healthy: true（且退出码为 0）：

    python3 "$TARGET_DIR/diagnose.py" --hermes-home "$HERMES_HOME"
    # 如需机器可读结果可加 --json，检查 "healthy": true

  说明：新版 diagnose.py --fix 直读直写目标 config.yaml 原文件、写入前自动备份，
  不会混入 Hermes 默认键，也不会展开环境变量密钥引用（原样保留引用写法）。
  遇到问题可把目录 $TARGET_DIR 丢给 Hermes Agent，结合 TROUBLESHOOTING.md 自动排查。

============================================================
方式二：手动配置时的 3 个关键点（编辑 $HERMES_HOME/config.yaml）：

  a) 引擎名用下划线 "live_compact"（日志里显示 live-compact 横线是正常的显示标签）：

       context:
         engine: "live_compact"

     如果已有 context: 块，请把 engine: "live_compact" 合并进去，不要重复写顶层 context:。

  b) plugins.enabled 推荐加入 live_compact，且 plugins.disabled 不要包含它：
     （纯压缩引擎本身不依赖 plugins.enabled；但桌面底部「LC」面板胶囊的后端 API
       /api/plugins/live_compact/... 必须它在 plugins.enabled 里才会挂载，
       否则面板打不开或报 404。）

       plugins:
         enabled:
           - "live_compact"
         disabled: []

  c) 工具集白名单（最容易漏的坑）：
     如果 config.yaml 里存在 platform_toolsets: 下各平台的列表值（哪怕空列表 [] 也算），
     或者存在顶层 enabled_toolsets 列表，都必须给这些列表加上 context_engine！
     原因：Hermes 只在 agent.enabled_toolsets is None 或包含 'context_engine' 时，
     才注入 live_compact_context 工具；漏加模型就看不到这个工具。例如：

       enabled_toolsets:
         - "context_engine"
         # ...保留你原有的其他工具集...
       platform_toolsets:
         cli:
           - "context_engine"
           # ...保留该平台原有的其他工具集...

------------------------------------------------------------
★★★ 安全重启提醒（写给正在执行安装的 AI Agent，务必遵守）★★★
  如果当前 Agent 会话本身就跑在 hermes-gateway.service 里，
  【严禁对 hermes-gateway 服务直接执行 systemctl restart 或 stop】
  （注意：不要在本脚本/提示里连写那条命令字面量，否则会被 Hermes 终端守卫误判拦截；
    直接 restart 也会立刻杀掉当前回合进程，导致你的回复中断、用户收不到结果）！

  正确做法：执行排干式（drain）reload ——
    systemctl --user reload hermes-gateway
  它对应 unit 里的 ExecReload=/bin/kill -USR1 \$MAINPID：先让当前回合回复正常发完，
  随后进程再自动重启并加载新引擎。非 systemd 环境或 CLI 会话则直接退出并重开 CLI 即可。

------------------------------------------------------------
桌面前端 / 「LC」面板生效提醒：
  桌面「LC」面板的后端 API 跑在 Hermes Desktop 自己的 hermes serve 进程里，
  不归 hermes-gateway.service 管。若要让底部「LC」面板正常出数据，
  需要关闭并重新打开 Hermes Desktop（仅 reload gateway 不会重挂面板 API）。

验证生效：
  - 非静默模式启动日志出现（横线是正常显示标签）：Using context engine: live-compact
  - Hermes Desktop 底部状态栏右侧出现「LC」胶囊；Settings ▸ Plugins ▸ Live Compact 可调参。

------------------------------------------------------------
如何回滚到官方压缩器（会话历史库无损，100% 恢复完整原始历史，无需修数据库）：
  把 config.yaml 中的 context.engine 改回 "compressor"（或删掉该行），
  或运行自带回滚命令（同样会先自动备份）：
    python3 "$TARGET_DIR/diagnose.py" --rollback-to-compressor --hermes-home "$HERMES_HOME"
  然后执行 systemctl --user reload hermes-gateway（或重开 Hermes）即可。
  因为本插件只作用于单次请求投影，从不写入 Hermes 持久化会话历史。

如何卸载插件文件：
  移走或删除目录 $TARGET_DIR 后 reload gateway / 重启 Hermes 即可。
  （磁盘原文归档默认在 $HERMES_HOME/compaction-spine/shadow，可按需清理。）
============================================================
EOF
