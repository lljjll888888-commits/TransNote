# Prepare sidecar binaries for Tauri.
#
# Tauri's externalBin requires the target triple in the filename, e.g.:
#   binaries/yt-dlp-x86_64-pc-windows-msvc.exe
#
# This script detects the Rust target triple, then downloads yt-dlp, QuickJS-ng and the
# whisper.cpp engine from their official releases and builds the launcher.
#
# ASCII-only on purpose: Windows PowerShell reads BOM-less .ps1 as ANSI,
# which mangles non-ASCII text.

$ErrorActionPreference = 'Stop'

$projectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$binDir = Join-Path $projectRoot 'src-tauri\binaries'
New-Item -ItemType Directory -Force -Path $binDir | Out-Null

# ---- 1. detect target triple ----
$triple = $null
try { $triple = (& rustc --print host-tuple 2>$null | Out-String).Trim() } catch { }
if ([string]::IsNullOrWhiteSpace($triple)) {
    try {
        $verbose = & rustc -vV 2>$null
        foreach ($line in $verbose) {
            if ($line -match '^host:\s*(.+)$') { $triple = $Matches[1].Trim() }
        }
    } catch { }
}
if ([string]::IsNullOrWhiteSpace($triple)) {
    Write-Warning 'Could not detect rustc target triple (is Rust installed?). Assuming x86_64-pc-windows-msvc.'
    $triple = 'x86_64-pc-windows-msvc'
}
Write-Host ('Target triple: {0}' -f $triple)

# ---- 2. yt-dlp + QuickJS-ng (yt-dlp needs a JavaScript runtime for YouTube) ----
$targets = @(
    @{ name = 'yt-dlp'; url = 'https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe' },
    @{ name = 'qjs';    url = 'https://github.com/quickjs-ng/quickjs/releases/latest/download/qjs-windows-x86_64.exe' }
)
$ProgressPreference = 'SilentlyContinue'   # the progress bar makes Invoke-WebRequest 10x slower
foreach ($t in $targets) {
    $dest = Join-Path $binDir ('{0}-{1}.exe' -f $t.name, $triple)
    if (Test-Path $dest) { Write-Host ('SKIP (exists): {0}' -f (Split-Path $dest -Leaf)); continue }
    Write-Host ('download {0}' -f $t.url)
    Invoke-WebRequest $t.url -OutFile "$dest.part"
    Move-Item "$dest.part" $dest
}

# ---- 3. whisper.cpp engine (Vulkan build), from this project's own release ----
$engine = Join-Path $projectRoot 'runtime\whisper'
if (Test-Path (Join-Path $engine 'whisper-server.exe')) {
    Write-Host 'SKIP (exists): runtime\whisper'
} else {
    $zip = Join-Path $env:TEMP 'whisper-engine-win64.zip'
    $url = 'https://github.com/lljjll888888-commits/TransNote/releases/latest/download/whisper-engine-win64.zip'
    Write-Host ('download {0}' -f $url)
    Invoke-WebRequest $url -OutFile $zip
    Expand-Archive $zip -DestinationPath $engine -Force
    Remove-Item $zip
}

# ---- 4. launcher: tauri.conf.json lists it as a sidecar, so cargo build needs the file ----
$launcher = Join-Path $binDir ('TransNote-{0}.exe' -f $triple)
if (-not (Test-Path $launcher)) {
    $launcherDir = Join-Path (Split-Path -Parent $projectRoot) 'launcher'
    & cargo build --release --target-dir (Join-Path $launcherDir 'target') --manifest-path (Join-Path $launcherDir 'Cargo.toml')
    if ($LASTEXITCODE -ne 0) { throw 'launcher build failed' }
    Copy-Item (Join-Path $launcherDir 'target\release\TransNote.exe') $launcher
}

Write-Host ''
Get-ChildItem $binDir -Filter *.exe | ForEach-Object { Write-Host ('  {0}  ({1:N1} MB)' -f $_.Name, ($_.Length / 1MB)) }
