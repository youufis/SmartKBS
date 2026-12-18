# SmartKBS Desktop - 后端包复制脚本
# 在 PyInstaller 完成后，将 backend Python 包和数据文件复制到 _internal/ 中
# 原因：PyInstaller 的 --add-data 与 Python 包同名目录冲突，导致 backend 包不被收集

param(
    [string]$BackendSource = (Resolve-Path "$PSScriptRoot\..\backend").Path,
    [string]$OutputDir = "$PSScriptRoot\backend-dist\smartkb-backend\_internal\backend"
)

Write-Host "复制 backend 包到: $OutputDir" -ForegroundColor Cyan

# 创建目标目录
New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null

# 使用 robocopy 复制所有文件和目录（排除 __pycache__ 和 .pyc 文件）
$robocopyArgs = @(
    $BackendSource,
    $OutputDir,
    "/E",           # 复制子目录（包括空目录）
    "/COPY:DAT",    # 复制数据、属性、时间戳
    "/NDL",         # 无目录日志
    "/NFL",         # 无文件日志
    "/NJH",         # 无作业头
    "/NJS",         # 无作业摘要
    "/R:0",         # 无重试
    "/XD", "__pycache__", ".git", (Join-Path $BackendSource 'logs'),  # 排除目录：缓存、仓库元数据、本地开发日志
    #   ↑ 用完整路径只排掉 backend\logs（dev-server 的 out/err/pid），不会误伤深层同名目录
    "/XF", "*.db", "*.db-shm", "*.db-wal", "system_config.json", "system_config.json.bak", "system_config*.bak", "*.bak"  # 排除数据库和配置文件
)

$result = Start-Process -Wait -NoNewWindow -FilePath "robocopy" -ArgumentList $robocopyArgs -PassThru
if ($result.ExitCode -ge 8) {
    Write-Host "robocopy 失败，退出码: $($result.ExitCode)" -ForegroundColor Red
    exit 1
}

# robocopy 的 /XF 对通配符支持有限，额外清理确保删除
Get-ChildItem -Path $OutputDir -Recurse -Include "*.db", "*.db-shm", "*.db-wal", "system_config*", "*.bak", "*.tmp" -Force -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue

# robocopy 的 /XD 只在复制时跳过，若目标里已有旧副本（例如 -ReuseBackend 复用 backend-dist），
# 这里再显式删一次，确保 logs 不会残留在产物里。
Remove-Item -LiteralPath (Join-Path $OutputDir 'logs') -Recurse -Force -ErrorAction SilentlyContinue

Write-Host "✅ backend 包复制完成" -ForegroundColor Green

# 验证关键文件
$keyFiles = @("__init__.py", "main.py", "config.py", "api\__init__.py", "prompts\__init__.py")
$allOk = $true
foreach ($f in $keyFiles) {
    $path = Join-Path $OutputDir $f
    if (Test-Path $path) {
        Write-Host "   ✅ $f" -ForegroundColor Green
    } else {
        Write-Host "   ❌ $f" -ForegroundColor Red
        $allOk = $false
    }
}

if (-not $allOk) {
    Write-Host "错误: backend 包关键文件缺失！" -ForegroundColor Red
    exit 1
}

if (Test-Path -LiteralPath (Join-Path $OutputDir 'logs')) {
    Write-Host "❌ 产物里仍有 backend\logs（开发日志不应随包分发）" -ForegroundColor Red
    exit 1
}
Write-Host "✅ 已确认 logs 未随包分发" -ForegroundColor Green

$leak = @(Get-ChildItem -Path $OutputDir -Recurse -File -Force -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -like 'system_config*' -or $_.Extension -in '.bak', '.tmp' })
if ($leak.Count -gt 0) {
    Write-Host "❌ 产物中仍含配置/备份文件（可能泄露 APPID 与 API Key）：" -ForegroundColor Red
    $leak | ForEach-Object { Write-Host ("   " + $_.FullName) }
    exit 1
}
Write-Host "✅ 已确认无 system_config*/备份文件残留" -ForegroundColor Green
Write-Host "✅ 全部验证通过" -ForegroundColor Green
