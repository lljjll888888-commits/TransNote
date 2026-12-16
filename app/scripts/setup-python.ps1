# 准备 ASR 运行时：创建 venv 并安装 faster-whisper
#
# 为什么用独立 venv：
#   - 不污染系统 Python
#   - 依赖固定（ctranslate2 / PyAV / tokenizers）
#   - 换机器时只要重跑这个脚本
#
# 关键点：faster-whisper 用 PyAV 解码音频，PyAV 自带 FFmpeg 库，
# 所以【不需要】系统 ffmpeg，也不需要 ffmpeg sidecar。
#
# ASCII-only on purpose: Windows PowerShell reads BOM-less .ps1 as ANSI.

$ErrorActionPreference = 'Stop'

$projectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$runtimeDir = Join-Path $projectRoot 'runtime'
$venvDir = Join-Path $runtimeDir 'venv'
$reqFile = Join-Path $runtimeDir 'requirements.txt'

Write-Host ''
Write-Host '=== 1. Locate system Python 3.10+ ===' -ForegroundColor Cyan

$candidates = @(
    (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'),
    (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'),
    (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python311\python.exe'),
    (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python310\python.exe'),
    'C:\Python312\python.exe',
    'C:\Python311\python.exe',
    (Join-Path $env:ProgramFiles 'Python312\python.exe')
)

$py = $null
foreach ($c in $candidates) {
    if (Test-Path $c) { $py = $c; break }
}

# 退回 PATH，但要排除 Microsoft Store 的占位符
if (-not $py) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -notmatch 'WindowsApps') { $py = $cmd.Source }
}

if (-not $py) {
    Write-Host '  [FAIL] system Python not found.' -ForegroundColor Red
    Write-Host '         Install it with:' -ForegroundColor Yellow
    Write-Host '           winget install --id Python.Python.3.12 --scope user' -ForegroundColor Yellow
    exit 1
}

$pyVersion = (& $py --version 2>&1) -join ''
Write-Host ('  [OK]   {0}' -f $py) -ForegroundColor Green
Write-Host ('         {0}' -f $pyVersion)

Write-Host ''
Write-Host '=== 2. Create virtual environment ===' -ForegroundColor Cyan

$venvPy = Join-Path $venvDir 'Scripts\python.exe'
if (Test-Path $venvPy) {
    Write-Host ('  [OK]   already exists: {0}' -f $venvDir) -ForegroundColor Green
} else {
    & $py -m venv $venvDir
    if (-not (Test-Path $venvPy)) {
        Write-Host '  [FAIL] venv creation failed' -ForegroundColor Red
        exit 1
    }
    Write-Host ('  [OK]   created: {0}' -f $venvDir) -ForegroundColor Green
}

Write-Host ''
Write-Host '=== 3. Install Python packages ===' -ForegroundColor Cyan
Write-Host '         this pulls ctranslate2, PyAV (bundled FFmpeg), tokenizers...'

& $venvPy -m pip install --upgrade pip --quiet
& $venvPy -m pip install -r $reqFile --quiet
if ($LASTEXITCODE -ne 0) {
    Write-Host '  [FAIL] pip install failed' -ForegroundColor Red
    exit $LASTEXITCODE
}
Write-Host '  [OK]   installed' -ForegroundColor Green

Write-Host ''
Write-Host '=== 4. Verify ===' -ForegroundColor Cyan
& $venvPy -c "import faster_whisper, ctranslate2, av; print('faster-whisper', faster_whisper.__version__); print('ctranslate2', ctranslate2.__version__); print('PyAV', av.__version__)"
if ($LASTEXITCODE -ne 0) {
    Write-Host '  [FAIL] import check failed' -ForegroundColor Red
    exit 1
}

Write-Host ''
Write-Host 'ASR runtime is ready.' -ForegroundColor Green
Write-Host 'The app downloads the speech and translation models (~2.4 GB) on first start.'
