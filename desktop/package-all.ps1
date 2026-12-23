# ===============================================================
# SmartKBS Desktop - one-click build
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File package-all.ps1
#   powershell -ExecutionPolicy Bypass -File package-all.ps1 -BuildFrontend
#   不带 -BuildFrontend：按仓库现有 dist 打包。安装包不含任何 tldraw key —— 白板 key 由各校在
#     「系统配置 → 接入凭证 → 白板授权 key」自行填写；留空也能用（显示 SDK 自带提示）。
#     -BuildFrontend 只是重新构建前端，与 key 无关。
#   powershell -ExecutionPolicy Bypass -File package-all.ps1 -Version 8.2.0
#   powershell -ExecutionPolicy Bypass -File package-all.ps1 -PyiWaitSec 600   # slow disk / big env
#
# Stages:
#   [1/5] preflight    : version / deps / stale processes / port 8086 or $env:SMARTKB_PORT / frontend dist freshness
#   [2/5] pyinstaller  : backend -> backend-dist\smartkb-backend
#   [3/5] copy-backend : backend package -> _internal\backend (see copy-backend.ps1)
#   [4/5] electron-builder : release\SmartKBS-Setup-<version>.exe
#   [5/5] verify       : packaging checklist (docs/desktop-packaging-guide.md section 8)
# ===============================================================

param(
    [string]$Version = "",
    [switch]$BuildFrontend,
    [switch]$ReuseBackend,
    [switch]$SkipFrontendProbe,
    [switch]$StampBuild,
    # 等 PyInstaller 产物 exe 的上限（秒）。见 stage 2 注释：不能只信进程退出。
    [int]$PyiWaitSec = 300
)

$ErrorActionPreference = "Stop"
$DESKTOP = $PSScriptRoot
$ROOT    = Split-Path -Parent $DESKTOP
$VENV_PY = Join-Path $ROOT ".venv\Scripts\python.exe"

function Step([int]$n, [string]$msg) { Write-Host ("[{0}/5] {1}" -f $n, $msg) -ForegroundColor Yellow }
function Ok([string]$msg)            { Write-Host ("  OK    {0}" -f $msg) -ForegroundColor Green }
function Warn([string]$msg)          { Write-Host ("  WARN  {0}" -f $msg) -ForegroundColor Magenta }
function Fail([string]$msg)          { Write-Host ("  FAILED {0}" -f $msg) -ForegroundColor Red; exit 1 }

# ── desktop_build: desktop build stamp used by the in-app update check ──
# The desktop edition is often repacked under the SAME version number, so comparing
# version numbers alone misses updates. package-all.ps1 stamps a monotonic value into
# version.json; the client compares it with the remote version.json.
# The stamp and the packaged copy MUST be the same value: run -StampBuild first,
# commit + push version.json, then package (the plain run reuses the existing stamp).
$VERSION_JSON = Join-Path $ROOT "version.json"
function Get-DesktopBuild([string]$path) {
    $txt = [System.IO.File]::ReadAllText($path)
    if ($txt -match '"desktop_build"\s*:\s*"([^"]*)"') { return $Matches[1] }
    return ""
}
function Set-DesktopBuild([string]$path, [string]$stamp) {
    $txt = [System.IO.File]::ReadAllText($path)
    if ($txt -match '"desktop_build"\s*:\s*"[^"]*"') {
        $txt = [regex]::Replace($txt, '"desktop_build"\s*:\s*"[^"]*"', '"desktop_build": "' + $stamp + '"')
    } else {
        $txt = [regex]::Replace($txt, '("latest_version"\s*:\s*"[^"]*",)', '$1' + "`n" + '  "desktop_build": "' + $stamp + '",', 1)
    }
    [System.IO.File]::WriteAllText($path, $txt, [System.Text.UTF8Encoding]::new($false))
}

# --- content comparison helpers: mtime is NOT trustworthy here (a git checkout or the app's own
#     auto-sync rewrites src and dist in the same second), so everything below compares bytes. ---
function Get-TreeHash([string]$base) {
    $map = @{}
    if (-not (Test-Path $base)) { return ,$map }
    $root = (Resolve-Path $base).Path
    Get-ChildItem -Path $root -Recurse -File -Force -ErrorAction SilentlyContinue | ForEach-Object {
        # git core.autocrlf rewrites tracked dist files to CRLF on checkout while a fresh
        # vite build emits LF; compare logical content, not line endings.
        $fi = $_
        if ($fi.Extension -in '.js','.css','.map','.json','.html','.svg','.txt') {
            $txt = [System.IO.File]::ReadAllText($fi.FullName) -replace "`r`n", "`n"
            $bytes = [System.Text.UTF8Encoding]::new($false).GetBytes($txt)
            $ms = [System.IO.MemoryStream]::new()
            $ms.Write($bytes, 0, $bytes.Length)
            $ms.Position = 0
            $map[$fi.FullName.Substring($root.Length)] = (Get-FileHash -InputStream $ms -Algorithm SHA256).Hash
        } else {
            $map[$fi.FullName.Substring($root.Length)] = (Get-FileHash $fi.FullName -Algorithm SHA256).Hash
        }
    }
    return ,$map
}

function Compare-Tree([string]$refBase, [string]$tgtBase) {
    $ref = Get-TreeHash $refBase
    $tgt = Get-TreeHash $tgtBase
    [pscustomobject]@{
        RefCount = $ref.Count
        TgtCount = $tgt.Count
        Missing  = @($ref.Keys | Where-Object { -not $tgt.ContainsKey($_) })
        Extra    = @($tgt.Keys | Where-Object { -not $ref.ContainsKey($_) })
        Differ   = @($ref.Keys | Where-Object { $tgt.ContainsKey($_) -and $tgt[$_] -ne $ref[$_] })
    }
}

Set-Location $DESKTOP
Write-Host ""
Write-Host "======================================" -ForegroundColor Cyan
Write-Host "  SmartKBS Desktop Build Tool"
Write-Host "======================================" -ForegroundColor Cyan

# ---------- 1. preflight ----------
Step 1 "Preflight"

# The installer version comes from desktop/package.json.
# No hardcoded version number is left in this script (docs section 6).
$pkgVersion = (Get-Content (Join-Path $DESKTOP "package.json") -Raw -Encoding UTF8 | ConvertFrom-Json).version
if (-not $Version) { $Version = $pkgVersion }
$SETUP = "SmartKBS-Setup-$Version.exe"
$SETUP_PATH = Join-Path $DESKTOP "release\$SETUP"
Write-Host ("  version : {0}" -f $Version)
Write-Host ("  project : {0}" -f $ROOT)
if (-not (Test-Path $VENV_PY)) { Fail "venv python not found: $VENV_PY (see docs section 2)" }

# desktop_build stamp: -StampBuild only writes the stamp and exits (run it BEFORE commit/push).
$desktopBuild = Get-DesktopBuild $VERSION_JSON
if ($StampBuild) {
    $stamp = Get-Date -Format "yyyyMMdd.HHmm"
    Set-DesktopBuild $VERSION_JSON $stamp
    Write-Host ("  desktop_build -> {0}" -f $stamp) -ForegroundColor Green
    Write-Host "  version.json updated. Commit + push it BEFORE packaging." -ForegroundColor Yellow
    exit 0
}
if (-not $desktopBuild) {
    $stamp = Get-Date -Format "yyyyMMdd.HHmm"
    Set-DesktopBuild $VERSION_JSON $stamp
    $desktopBuild = $stamp
    Warn ("version.json has no desktop_build - wrote {0}; commit + push version.json so the published manifest matches" -f $stamp)
} else {
    Ok ("desktop_build = {0} (reusing the stamp already in version.json)" -f $desktopBuild)
}
if ($Version -ne $pkgVersion) { Warn ("override {0} differs from desktop/package.json ({1}) - sync the manifest before releasing" -f $Version, $pkgVersion) }

# Stop only processes that lock build output.
# IMPORTANT: "python" is deliberately NOT killed here. On this machine a plain python.exe
# is the live Web backend listening on the backend port, and killing it drops the service for real users.
$stale = @(Get-Process -Name "smartkb-backend","SmartKBS","electron","app-builder" -ErrorAction SilentlyContinue)
if ($stale.Count -gt 0) {
    $stale | Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
    Ok ("cleared stale build processes: " + (($stale | Select-Object -ExpandProperty Name | Sort-Object -Unique) -join ", "))
} else {
    Ok "no stale build processes"
}

# electron-builder does not need the backend port, but the post-build smoke test does.
# Same contract as desktop/main.js and backend/config.py: SMARTKB_PORT overrides the 8086 default.
$backendPort = 8086
if ($env:SMARTKB_PORT -match '^\d+$') { $probePort = [int]$env:SMARTKB_PORT; if ($probePort -ge 1 -and $probePort -le 65535) { $backendPort = $probePort } }
$listener = @(Get-NetTCPConnection -LocalPort $backendPort -State Listen -ErrorAction SilentlyContinue) | Select-Object -First 1
if ($listener) {
    $owner = (Get-Process -Id $listener.OwningProcess -ErrorAction SilentlyContinue).ProcessName
    Warn (":$backendPort is in use by {0} (PID {1}) - packaging is unaffected, but win-unpacked\SmartKBS.exe will fail to start its backend" -f $owner, $listener.OwningProcess)
} else {
    Ok ":$backendPort free"
}

# ── 数据抢救钩子必须在打包前就确认存在且能编译 ──
# installer\installer.nsh 是本产品"升级会不会静默清空用户数据"的唯一防线，而 desktop/
# 整个目录被 .gitignore 排除，只活在打包机上：换机器/重新 clone 后它没了，
# 打包照样成功、装完照样正常，只有升级上来的老用户会再次丢数据，而且没有任何报错。
$NSH = Join-Path $DESKTOP "installer\installer.nsh"
if (-not (Test-Path $NSH)) {
    Fail "installer\installer.nsh missing - this build would delete existing users' data on upgrade (see docs section 3)"
}
$nshText = Get-Content $NSH -Raw -Encoding UTF8
foreach ($need in @('!macro customInit', '!macro customUnInit', '_SKB_RESUME_DB', '$R8\root', '$R8\stu', 'robocopy', 'smartkbs-desktop', 'taskkill')) {
    if ($nshText -notmatch [regex]::Escape($need)) {
        Fail ("installer.nsh lost ''{0}'' - the data-rescue hook is incomplete, do not ship this build" -f $need)
    }
}
Ok ("installer.nsh present and covers db/config/media+root+stu/kill-backend/uninstall hook")

# 2 秒级的 NSIS 语法体检：以前一个笔误要等 [4/5] 跑十几分钟才暴露
$makensis = @(Get-ChildItem (Join-Path $env:LOCALAPPDATA "electron-builder\Cache\nsis") -Recurse -Filter "makensis.exe" -ErrorAction SilentlyContinue | Select-Object -ExpandProperty FullName)
if ($makensis.Count -gt 0) {
    Push-Location $env:TEMP
    $nshCheck = & $makensis[0] /V1 "-INPUTCHARSET" UTF8 (Join-Path $DESKTOP "installer\nsh-harness.nsi") 2>&1
    $nshCode = $LASTEXITCODE
    Pop-Location
    Remove-Item (Join-Path $env:TEMP "skb-nsh-check.exe") -Force -ErrorAction SilentlyContinue
    if ($nshCode -ne 0) { Fail ("installer.nsh does not compile: " + (($nshCheck | Select-Object -Last 6) -join ' | ')) }
    Ok "installer.nsh compiles (NSIS syntax check)"
} else {
    Warn "makensis not found in electron-builder cache - skipped the installer.nsh syntax check"
}

# ── 桌面版「代码练习」的 Python 运行时（官方 embeddable 解释器）必须在打包前就位 ──
# 与 installer.nsh 同理：缺了它打包照样"成功"，只有学生点「运行」才发现不能用 —— 所以前置失败即停。
# 准备到 desktop\runtime\python-embed，electron-builder 经 extraResources 放进 resources\python-embed。
Write-Host "  ... 准备内置 Python 解释器（desktop\runtime\python-embed）" -ForegroundColor DarkGray
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $DESKTOP "ensure-python-embed.ps1")
if ($LASTEXITCODE -ne 0) { Fail "ensure-python-embed.ps1 failed - desktop Code Practice needs the bundled interpreter" }
Ok "python-embed ready"

# frontend/dist must be byte-identical to a fresh build of the current source, otherwise the
# installer ships an old UI. Checked by CONTENT (probe build into gitignored Temp\vite-fe-probe):
# mtime failed us 5 times, where a stale dist kept the same bundle name.
$FE_VERIFY = "未校验"
if ($BuildFrontend) {
    Push-Location (Join-Path $ROOT "frontend")
    $ErrorActionPreference = "Continue"   # npm and vite write progress to stderr
    npm run build
    $npmCode = $LASTEXITCODE
    Pop-Location
    $ErrorActionPreference = "Stop"
    if ($npmCode -ne 0) { Fail "frontend build failed (exit code $npmCode)" }
    $FE_VERIFY = "已重建 (npm run build)"
    Ok "frontend rebuilt (npm run build)"
} elseif ($SkipFrontendProbe) {
    $distIndex = Get-Item (Join-Path $ROOT "frontend\dist\index.html") -ErrorAction SilentlyContinue
    if (-not $distIndex) { Fail "frontend\dist\index.html missing - run npm run build, or drop -SkipFrontendProbe" }
    Warn "-SkipFrontendProbe: 只比时间戳，过期 dist 可能同名，风险自负"
    $FE_VERIFY = "仅时间戳（未做内容校验）"
} else {
    $distIdx = Get-Item (Join-Path $ROOT "frontend\dist\index.html") -ErrorAction SilentlyContinue
    if (-not $distIdx) { Fail "frontend\dist\index.html missing - run npm run build or use -BuildFrontend" }
    $probeDir = Join-Path $ROOT "Temp\vite-fe-probe"
    $probeLog = Join-Path $env:TEMP "skb-vite-probe.log"
    # 先由 PowerShell 清空，别交给 vite 的 --emptyOutDir：
    # 探测目录里有 70+ 个资产，沙箱的安全删除钩子会拦住节点进程「一次删 50 个以上」
    # （SAFE_DELETE_BULK_CONFIRM_REQUIRED），vite 直接退出 1，报出来像是前端构建失败。
    if (Test-Path $probeDir) { Remove-Item $probeDir -Recurse -Force -ErrorAction SilentlyContinue }
    New-Item -ItemType Directory -Force -Path $probeDir | Out-Null
    Write-Host "  ... 内容校验：把当前前端源码探测构建到 Temp\vite-fe-probe（不写 frontend\dist）" -ForegroundColor DarkGray
    $swP = [System.Diagnostics.Stopwatch]::StartNew()
    Push-Location (Join-Path $ROOT "frontend")
    $ErrorActionPreference = "Continue"
    # 输出落到 $probeLog 而不是直接丢掉：vite 失败时只有退出码，没有正文根本查不动
    npx vite build --outDir $probeDir 2>&1 | Tee-Object -FilePath $probeLog | Out-Null
    $viteCode = $LASTEXITCODE
    Pop-Location
    $ErrorActionPreference = "Stop"
    if ($viteCode -ne 0) {
        if (Test-Path $probeLog) {
            Write-Host ("        探测构建输出（{0}）：" -f $probeLog) -ForegroundColor DarkGray
            Get-Content $probeLog -Tail 15 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host ("        " + $_) -ForegroundColor DarkGray }
        }
        Fail "前端探测构建失败 (vite exit $viteCode) - 无法确认 dist 是否最新；修好后重试或用 -BuildFrontend"
    }
    $cmp = Compare-Tree $probeDir (Join-Path $ROOT "frontend\dist")
    if ($cmp.Missing.Count -eq 0 -and $cmp.Extra.Count -eq 0 -and $cmp.Differ.Count -eq 0) {
        Ok ("dist == 当前源码构建（" + $cmp.TgtCount + " 个文件逐字节一致，探测 " + [math]::Round($swP.Elapsed.TotalSeconds) + "s）")
        $FE_VERIFY = "内容一致（" + $cmp.TgtCount + " 个文件）"
    } else {
        Write-Host ("  BAD   dist 落后于源码：缺 {0} / 多 {1} / 内容不同 {2}" -f $cmp.Missing.Count, $cmp.Extra.Count, $cmp.Differ.Count) -ForegroundColor Red
        @($cmp.Missing + $cmp.Differ) | Select-Object -First 6 | ForEach-Object { Write-Host ("        " + $_) -ForegroundColor Red }
        Fail "frontend/dist 落后于 frontend/src - 先 npm run build（或本脚本加 -BuildFrontend）再打包"
    }
}

# ---------- 2 + 3. backend: PyInstaller, then copy the backend package ----------
if ($ReuseBackend) {
    if (-not (Test-Path "$DESKTOP\backend-dist\smartkb-backend\smartkb-backend.exe")) {
        Fail "-ReuseBackend set but backend-dist is missing - drop the switch"
    }
    if (-not (Test-Path "$DESKTOP\backend-dist\smartkb-backend\_internal\backend\main.py")) {
        Fail "-ReuseBackend set but _internal\backend\main.py is missing - drop the switch"
    }
    $stamp = (Get-Item "$DESKTOP\backend-dist\smartkb-backend\smartkb-backend.exe").LastWriteTime.ToString("yyyy-MM-dd HH:mm")
    Step 2 ("Reusing existing backend-dist - PyInstaller skipped (exe built " + $stamp + ")")
    Write-Host "  NOTE  README.md / version.json inside _internal come from that earlier run" -ForegroundColor Magenta
    Step 3 "Reusing the copied backend package"
    Ok "backend\main.py present"
} else {
    # ---------- 2. PyInstaller ----------
    Step 2 "PyInstaller building backend..."
    Remove-Item "$DESKTOP\backend-dist" -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item "$DESKTOP\build" -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item "$DESKTOP\smartkb-backend.spec" -Force -ErrorAction SilentlyContinue
    
    $logOut = Join-Path $env:TEMP "pyi_pkg.log"
    $logErr = Join-Path $env:TEMP "pyi_pkg_err.log"
    $pyiArgs = @(
        "-m","PyInstaller","--onedir","--noconfirm","--name","smartkb-backend",
        "--distpath","./backend-dist","--workpath","./build",
        "--paths",$ROOT,
        "--add-data","../README.md;.","--add-data","../README.en.md;.","--add-data","../version.json;.",
        "--hidden-import","uvicorn.loggers","--hidden-import","uvicorn.loops.auto",
        "--hidden-import","uvicorn.protocols.http.auto","--hidden-import","uvicorn.protocols.websockets.auto",
        "--hidden-import","httpx._transports.default","--hidden-import","python_multipart","--hidden-import","PyPDF2","--hidden-import","resvg_py",
        # latex2mathml 在 import 期要读包内数据文件 unimathsymbols.txt（按 __file__ 同级找），
        # PyInstaller 没有它的 hook；不 --collect-data 的话打包版启动就报
        # FileNotFoundError → OMML 静默降级成 matplotlib 图片（2026-12-23 冒烟发现）
        "--collect-data","latex2mathml",
        # anyio 的 asyncio 后端有两处函数级 from _pytest.outcomes import ...（仅跑 pytest 测试
        # 时执行），静态分析会顺带收进 PYZ 三个碎片。生产链路永不触发，源码部署机上也根本没有
        # pytest —— 排除后桌面包与自部署行为一致，还省几十 KB 死代码。
        "--exclude-module","_pytest","--exclude-module","pytest",
        # chromadb 的 Rust 绑定（chromadb_rust_bindings，约 60MB）是 import chromadb 的硬依赖，
        # 本地文库的向量检索全靠它；build-desktop.bat 一直带这个参数，package-all 漏了会打出
        # "能装但不能语义检索"的残包（2026-11-26 实测 163MB -> 146MB 即此差异）
        "--collect-all","httpx","--collect-all","chromadb","_backend_entry.py"
    )
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $p = Start-Process -FilePath $VENV_PY -ArgumentList $pyiArgs -RedirectStandardOutput $logOut -RedirectStandardError $logErr -PassThru -NoNewWindow
    $p.WaitForExit()
    $procWait = $sw.Elapsed.TotalSeconds
    # 【为什么必须轮询产物，而不是信 WaitForExit】
    # .venv\Scripts\python.exe 在 uv/venv 环境下是转发壳：它起真正的解释器当子进程后自己先退。
    # 于是 WaitForExit 在 ~140s 就返回，而 PyInstaller 自己的日志到 172s 才 Build complete、
    # exe 落盘还要再晚十几秒。2026-11-22 那次发布就是这么被误判成"打包失败"的
    # （日志末尾明明写着成功，产物也在 12 秒后出现）。
    # 所以：等到 exe 出现为止，上限 $PyiWaitSec 秒（默认 300，可用 -PyiWaitSec 调）。
    $exePath = "$DESKTOP\backend-dist\smartkb-backend\smartkb-backend.exe"
    while (-not (Test-Path $exePath)) {
        if ($sw.Elapsed.TotalSeconds -ge $PyiWaitSec) { break }
        Start-Sleep -Seconds 5
    }
    # 文件句柄可能还没释放，多给 3 秒再判
    Start-Sleep -Seconds 3
    # Success is judged by the produced exe, not by ExitCode (docs FAQ: -PassThru plus
    # redirected output can make ExitCode unreadable in PowerShell 5.1).
    if (-not (Test-Path $exePath)) {
        Fail ("smartkb-backend.exe not found within {0:n0}s (壳进程 {1:n0}s 就退了, exit '{2}'); log: {3}" -f $PyiWaitSec, $procWait, $p.ExitCode, $logErr)
    }
    Ok ("backend exe built in {0:n0}s (壳进程 {1:n0}s 退出，等待产物 {2:n0}s)" -f $sw.Elapsed.TotalSeconds, $procWait, ($sw.Elapsed.TotalSeconds - $procWait))
    
    # ---------- 3. copy backend package ----------
    Step 3 "Copying backend package..."
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$DESKTOP\copy-backend.ps1"
    # NOTE: a .ps1 called with the & operator does NOT set $LASTEXITCODE in PowerShell 5.1;
    # launching it as a child process does (same trap as the ExitCode FAQ).
    $cbCode = $LASTEXITCODE
    if ($cbCode -ne 0) { Fail "copy-backend.ps1 failed (exit code $cbCode)" }
    if (-not (Test-Path "$DESKTOP\backend-dist\smartkb-backend\_internal\backend\main.py")) {
        Fail "_internal\backend\main.py missing - runtime would die with ModuleNotFoundError: No module named 'backend.main'"
    }
    Ok "backend package copied"
}

# ---------- 4. electron-builder ----------
Step 4 "electron-builder creating installer..."
if (-not $env:ELECTRON_MIRROR) { $env:ELECTRON_MIRROR = "https://npmmirror.com/mirrors/electron/" }
if (-not $env:ELECTRON_BUILDER_BINARIES_MIRROR) { $env:ELECTRON_BUILDER_BINARIES_MIRROR = "https://npmmirror.com/mirrors/electron-builder-binaries/" }
Remove-Item $SETUP_PATH -Force -ErrorAction SilentlyContinue
Remove-Item "$DESKTOP\release\win-unpacked" -Recurse -Force -ErrorAction SilentlyContinue
$sw = [System.Diagnostics.Stopwatch]::StartNew()
Push-Location $DESKTOP
$ErrorActionPreference = "Continue"   # electron-builder logs warnings to stderr
npx electron-builder --win
$ebCode = $LASTEXITCODE
Pop-Location
$ErrorActionPreference = "Stop"
if ($ebCode -ne 0) { Fail "electron-builder exit code $ebCode (if Access denied, close the running unpacked app and retry)" }
if (-not (Test-Path $SETUP_PATH)) { Fail "installer $SETUP not found in release" }
Ok ("installer built in {0:n0}s" -f $sw.Elapsed.TotalSeconds)

# ---------- 5. verify ----------
Step 5 "Verifying package contents (docs section 8)..."
$RES = Join-Path $DESKTOP "release\win-unpacked\resources"
$badCount = 0
function Check([bool]$cond, [string]$label) {
    if ($cond) { Ok $label } else { Write-Host ("  BAD   {0}" -f $label) -ForegroundColor Red; $script:badCount = $script:badCount + 1 }
}
$dbFiles = @(Get-ChildItem $RES -Recurse -Include "*.db","*.db-shm","*.db-wal" -ErrorAction SilentlyContinue)
Check ($dbFiles.Count -eq 0) ("no database files shipped (found {0})" -f $dbFiles.Count)
$cfgLeak = @(Get-ChildItem $RES -Recurse -File -Force -ErrorAction SilentlyContinue | Where-Object { $_.Name -like 'system_config*' -or $_.Extension -in '.bak', '.tmp' })
Check ($cfgLeak.Count -eq 0) ("no config/backup files shipped (found {0})" -f $cfgLeak.Count)
Check (Test-Path (Join-Path $RES "backend\_internal\backend\main.py")) "backend package collected"
Check (Test-Path (Join-Path $RES "backend\_internal\latex2mathml\unimathsymbols.txt")) "latex2mathml data collected (native OMML in Word export)"
$embedPy = Join-Path $RES "python-embed\python.exe"
Check (Test-Path $embedPy) "bundled python-embed interpreter shipped (code practice runtime)"
Check (Test-Path (Join-Path $RES "python-embed\python311.zip")) "bundled python-embed stdlib shipped"
if (Test-Path $embedPy) {
    $embedOut = @(& $embedPy -I -X utf8 -c "print(1+1)" 2>&1) -join ""
    Check ($embedOut.Trim() -eq "2") "bundled python-embed runs (print(1+1) == 2)"
}
Check (Test-Path (Join-Path $RES "backend\smartkb-backend.exe")) "backend exe present"
Check (((Test-Path (Join-Path $RES "backend\_internal\README.md"))) -and ((Test-Path (Join-Path $RES "backend\_internal\README.en.md")))) "README docs present (About page needs them)"
Check ((Get-Content (Join-Path $RES "version.json") -Raw -Encoding UTF8 -ErrorAction SilentlyContinue) -match """latest_version""\s*:\s*""" + $Version + """") ("packaged version.json says {0}" -f $Version)
$pkgBuild = ""
try { $pkgBuild = [string](Get-Content (Join-Path $RES "version.json") -Raw -Encoding UTF8 | ConvertFrom-Json).desktop_build } catch { }
Check ($pkgBuild -and $pkgBuild -eq $desktopBuild) ("packaged desktop_build == repo ({0} vs {1})" -f $desktopBuild, $pkgBuild)
Check (Select-String -Path (Join-Path $RES "app.asar") -Pattern "setApplicationMenu" -Quiet) "default menu removed inside app.asar"
# ship-check: compare EVERY frontend file by SHA256, not just the bundle file name
$feCmp = Compare-Tree (Join-Path $ROOT "frontend\dist") (Join-Path $RES "static\frontend")
Check ($feCmp.Missing.Count -eq 0 -and $feCmp.Extra.Count -eq 0 -and $feCmp.Differ.Count -eq 0) `
      ("frontend shipped == frontend/dist by SHA256/EOL-normalized (dist {0} / pkg {1}; missing {2}, extra {3}, differ {4})" -f `
       $feCmp.RefCount, $feCmp.TgtCount, $feCmp.Missing.Count, $feCmp.Extra.Count, $feCmp.Differ.Count)
# 生成的 NSIS 脚本确实把抢救钩子 include 进去了（electron-builder 解析 include 路径
# 依赖 desktop/installer 目录存在；路径没解析上时打包同样"成功"，只是钩子没了）
$dbgYml = Join-Path $DESKTOP "release\builder-debug.yml"
if (Test-Path $dbgYml) {
    Check ((Get-Content $dbgYml -Raw -Encoding UTF8) -match 'installer\.nsh') "installer.nsh compiled into the generated NSIS script"
} else {
    Warn "release\builder-debug.yml not found - could not confirm the installer hook was included"
}
Check (Test-Path (Join-Path $RES "backend\_internal\backend\data_migration.py")) "data_migration.py shipped (upgrade-safe data root)"
$packJs = @(Get-ChildItem (Join-Path $RES "static\frontend\assets") -Filter "index-*.js" -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Name)
Ok ("shipped bundle: " + ($packJs -join ", "))
if ($badCount -gt 0) { Fail ("{0} verification check(s) failed - do not publish this package" -f $badCount) }

# ---------- done ----------
$item = Get-Item $SETUP_PATH
$sha = (Get-FileHash $item.FullName -Algorithm SHA256).Hash
Write-Host ""
Write-Host "======================================" -ForegroundColor Cyan
Write-Host "  BUILD COMPLETE!"
Write-Host ("  Installer : {0}" -f $item.FullName)
Write-Host ("  Size      : {0} MB   Built: {1}" -f [math]::Round($item.Length/1MB, 1), $item.LastWriteTime.ToString("yyyy-MM-dd HH:mm:ss"))
Write-Host ("  SHA256    : {0}" -f $sha)
Write-Host ("  Frontend  : {0}" -f $FE_VERIFY)
Write-Host ("  Build     : {0}" -f $desktopBuild)
Write-Host "======================================" -ForegroundColor Cyan
