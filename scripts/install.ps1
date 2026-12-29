<#
.SYNOPSIS
    安装 live_compact Hermes 上下文引擎插件（Windows PowerShell / PowerShell 7+）。

.DESCRIPTION
    安全保证：
      1. 若目标目录已存在，先整体移动备份为 live_compact.bak-YYYYMMDD-HHMMSS 再安装；失败尝试恢复。
      2. 只拷贝仓库 live_compact/ 子目录的内容（不多套一层目录），排除 __pycache__ 和 *.pyc。
      3. 绝不自动读取或覆写用户的 config.yaml，只在最后打印手动修改说明与回滚方法。

.PARAMETER HermesHome
    Hermes 主目录。默认取环境变量 HERMES_HOME，若为空则回退到 $HOME\.hermes。

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1 -HermesHome "C:\Users\me\.hermes"
#>

param(
    [string]$HermesHome = $env:HERMES_HOME
)

$ErrorActionPreference = 'Stop'

if ([string]::IsNullOrWhiteSpace($HermesHome)) {
    $HermesHome = Join-Path $HOME ".hermes"
}

# 定位仓库根目录与源码目录（脚本位于 <repo>\scripts\install.ps1）
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $ScriptDir
$SrcDir = Join-Path $RepoRoot 'live_compact'

if (-not (Test-Path -LiteralPath $SrcDir -PathType Container)) {
    throw "找不到源码目录: $SrcDir。请确认在完整的 hermes-live-compact 仓库中运行本脚本。"
}

$HasManifest = Test-Path -LiteralPath (Join-Path $SrcDir 'plugin.yaml') -PathType Leaf
$HasInit = Test-Path -LiteralPath (Join-Path $SrcDir '__init__.py') -PathType Leaf
if (-not ($HasManifest -or $HasInit)) {
    throw "$SrcDir 下未找到 plugin.yaml 或 __init__.py，目录内容看起来不完整。"
}

$PluginsDir = Join-Path $HermesHome 'plugins'
$TargetDir = Join-Path $PluginsDir 'live_compact'
$BackupDir = ''

Write-Host "==> Hermes 主目录 (HermesHome): $HermesHome"
Write-Host "==> 源码目录: $SrcDir"
Write-Host "==> 目标安装目录: $TargetDir"

New-Item -ItemType Directory -Force -Path $PluginsDir | Out-Null

try {
    if (Test-Path -LiteralPath $TargetDir) {
        $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
        $BackupDir = Join-Path $PluginsDir "live_compact.bak-$stamp"
        while (Test-Path -LiteralPath $BackupDir) {
            Start-Sleep -Seconds 1
            $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
            $BackupDir = Join-Path $PluginsDir "live_compact.bak-$stamp"
        }
        Write-Host "==> 检测到已存在的插件目录，先备份到: $BackupDir"
        Move-Item -LiteralPath $TargetDir -Destination $BackupDir
    }

    # 拷贝 $SrcDir 的内容到 $TargetDir（不多套一层 live_compact）
    New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null
    Get-ChildItem -LiteralPath $SrcDir -Force | ForEach-Object {
        Copy-Item -LiteralPath $_.FullName -Destination $TargetDir -Recurse -Force
    }

    # 排除 __pycache__ 和 *.pyc（先收集完整列表，深层目录优先删除，避免父目录先删导致报错）
    $pycacheDirs = @(Get-ChildItem -LiteralPath $TargetDir -Recurse -Force -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue)
    foreach ($d in ($pycacheDirs | Sort-Object { $_.FullName.Length } -Descending)) {
        if (Test-Path -LiteralPath $d.FullName) {
            Remove-Item -LiteralPath $d.FullName -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
    $pycFiles = @(Get-ChildItem -LiteralPath $TargetDir -Recurse -Force -File -Filter '*.pyc' -ErrorAction SilentlyContinue)
    foreach ($f in $pycFiles) {
        if (Test-Path -LiteralPath $f.FullName) {
            Remove-Item -LiteralPath $f.FullName -Force -ErrorAction SilentlyContinue
        }
    }
}
catch {
    if ($BackupDir -and (Test-Path -LiteralPath $BackupDir)) {
        Write-Warning "安装未完成，正在尝试从备份恢复旧版本: $BackupDir"
        if (Test-Path -LiteralPath $TargetDir) {
            Remove-Item -LiteralPath $TargetDir -Recurse -Force -ErrorAction SilentlyContinue
        }
        try {
            Move-Item -LiteralPath $BackupDir -Destination $TargetDir
            Write-Warning "旧版本已恢复到 $TargetDir"
            $script:BackupDir = ''
        }
        catch {
            Write-Error "自动恢复失败！请手动将 $BackupDir 移回 $TargetDir。原始错误: $($_.Exception.Message)"
        }
    }
    throw
}

$backupLine = if ($BackupDir) { $BackupDir } else { '无（首次安装）' }

$DiagPath = Join-Path $TargetDir 'diagnose.py'
$TroubleshootingPath = Join-Path $TargetDir 'TROUBLESHOOTING.md'
$ConfigPath = Join-Path $HermesHome 'config.yaml'
$ShadowDir = Join-Path $HermesHome 'compaction-spine\shadow'

$summary = @"
============================================================
 live_compact 文件安装完成！
============================================================
安装位置:   $TargetDir
旧版备份:   $backupLine
诊断脚本:   $DiagPath
排错手册:   $TroubleshootingPath

【重要】安装脚本本身没有改动你的 config.yaml（$ConfigPath）。
接下来请选择「方式一（首选推荐）」或「方式二（手动配置）」完成启用：

============================================================
方式一（首选推荐 / 最省事，推荐直接交给 AI Agent 执行）：
  运行安装后的自检修复脚本自动完成配置合并与备份：

    python "$DiagPath" --fix --hermes-home "$HermesHome"
    （若你的环境只有 python3 命令，把 python 换成 python3 即可）

  随后再运行一次自检，确认输出包含 healthy: true（且退出码为 0）：

    python "$DiagPath" --hermes-home "$HermesHome"
    （如需机器可读结果可加 --json，检查 "healthy": true）

  说明：新版 diagnose.py --fix 直读直写目标 config.yaml 原文件、写入前自动备份，
  不会混入 Hermes 默认键，也不会展开环境变量密钥引用（原样保留引用写法）。
  遇到问题可把目录 $TargetDir 丢给 Hermes Agent，结合 TROUBLESHOOTING.md 自动排查。

============================================================
方式二：手动配置时的 3 个关键点（编辑 $ConfigPath）：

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
  如果当前 Agent 会话本身就跑在 Linux 的 hermes-gateway.service 里，
  【严禁对 hermes-gateway 服务直接执行 systemctl restart 或 stop】
  （直接 restart 会立刻杀掉当前回合进程，导致你的回复中断、用户收不到结果）！

  正确做法（Linux systemd 部署）：执行排干式（drain）reload ——
    systemctl --user reload hermes-gateway
  它对应 unit 里的 ExecReload=/bin/kill -USR1 `$MAINPID：先让当前回合回复正常发完，
  随后进程再自动重启并加载新引擎。Windows 本地桌面 / CLI 会话直接重开 Hermes Desktop 或 CLI 即可。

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
    python "$DiagPath" --rollback-to-compressor --hermes-home "$HermesHome"
  然后 reload gateway（Linux 执行 systemctl --user reload hermes-gateway）或重开 Hermes 即可。
  因为本插件只作用于单次请求投影，从不写入 Hermes 持久化会话历史。

如何卸载插件文件：
  移走或删除目录 $TargetDir 后 reload gateway / 重启 Hermes 即可。
  （磁盘原文归档默认在 $ShadowDir，可按需清理。）
============================================================
"@

Write-Host ""
Write-Host $summary
