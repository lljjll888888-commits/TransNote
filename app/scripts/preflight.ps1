# Pre-flight checks for the project.
#
# Runs without Rust/Node installed and verifies that everything wired up
# correctly: required files exist, JSON/TOML parse, sidecar binary is in place.
#
# ASCII-only on purpose: Windows PowerShell reads BOM-less .ps1 as ANSI.

$ErrorActionPreference = 'Continue'

$root = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$fail = 0
$warn = 0

function Check-Item {
    param([string]$Path, [string]$Label)
    $full = Join-Path $root $Path
    if (Test-Path $full) {
        Write-Host ('  [OK]   {0}' -f $Label) -ForegroundColor Green
        return $true
    } else {
        Write-Host ('  [FAIL] {0}  -> missing: {1}' -f $Label, $Path) -ForegroundColor Red
        $script:fail++
        return $false
    }
}

Write-Host ''
Write-Host '=== 1. Required files ===' -ForegroundColor Cyan
Check-Item 'package.json'                        'frontend package.json'      | Out-Null
Check-Item 'vite.config.ts'                      'vite config'                | Out-Null
Check-Item 'tsconfig.json'                       'typescript config'          | Out-Null
Check-Item 'index.html'                          'html entry'                 | Out-Null
Check-Item 'src\main.tsx'                        'react entry'                | Out-Null
Check-Item 'src\App.tsx'                         'main UI'                    | Out-Null
Check-Item 'src\tokens.css'                      'styles (tokens)'            | Out-Null
Check-Item 'src-tauri\Cargo.toml'                'cargo manifest'             | Out-Null
Check-Item 'src-tauri\build.rs'                  'cargo build script'         | Out-Null
Check-Item 'src-tauri\tauri.conf.json'           'tauri config'               | Out-Null
Check-Item 'src-tauri\capabilities\default.json' 'capabilities'               | Out-Null
Check-Item 'src-tauri\icons\icon.ico'            'app icon'                   | Out-Null
Check-Item 'src-tauri\src\main.rs'               'rust main'                  | Out-Null
Check-Item 'src-tauri\src\lib.rs'                'rust lib'                   | Out-Null
Check-Item 'src-tauri\src\download.rs'           'yt-dlp integration'         | Out-Null
Check-Item 'src-tauri\src\subtitle.rs'           'subtitle parser'            | Out-Null
Check-Item 'src-tauri\src\db.rs'                 'sqlite layer'               | Out-Null
Check-Item 'src-tauri\src\models.rs'             'data models'                | Out-Null

Write-Host ''
Write-Host '=== 2. JSON syntax ===' -ForegroundColor Cyan
foreach ($j in @('package.json', 'tsconfig.json', 'src-tauri\tauri.conf.json', 'src-tauri\capabilities\default.json')) {
    $full = Join-Path $root $j
    if (-not (Test-Path $full)) { continue }
    try {
        # Read as UTF-8 explicitly: Windows PowerShell would otherwise use the
        # ANSI codepage and corrupt any non-ASCII text inside the file.
        $bytes = [System.IO.File]::ReadAllBytes($full)
        $text = [System.Text.Encoding]::UTF8.GetString($bytes)
        $text | ConvertFrom-Json | Out-Null
        Write-Host ('  [OK]   {0}' -f $j) -ForegroundColor Green
    } catch {
        Write-Host ('  [FAIL] {0} : {1}' -f $j, $_.Exception.Message) -ForegroundColor Red
        $fail++
    }
}

Write-Host ''
Write-Host '=== 3. Cargo manifest sanity ===' -ForegroundColor Cyan
$cargo = Join-Path $root 'src-tauri\Cargo.toml'
if (Test-Path $cargo) {
    $cargoText = Get-Content $cargo -Raw
    $need = @{
        'staticlib'        = 'library crate type (Tauri v2 requirement)'
        'tauri-plugin-shell' = 'shell plugin for sidecar'
        'rusqlite'         = 'sqlite'
        'encoding_rs'      = 'GBK log decoding'
        'serde'            = 'serialization'
    }
    foreach ($k in $need.Keys) {
        if ($cargoText -match [regex]::Escape($k)) {
            Write-Host ('  [OK]   {0} ({1})' -f $k, $need[$k]) -ForegroundColor Green
        } else {
            Write-Host ('  [FAIL] missing dependency: {0} ({1})' -f $k, $need[$k]) -ForegroundColor Red
            $fail++
        }
    }
}

Write-Host ''
Write-Host '=== 4. Tauri config keys ===' -ForegroundColor Cyan
$confPath = Join-Path $root 'src-tauri\tauri.conf.json'
if (Test-Path $confPath) {
    $conf = Get-Content $confPath -Raw | ConvertFrom-Json
    Write-Host ('  identifier      : {0}' -f $conf.identifier)
    Write-Host ('  devUrl          : {0}' -f $conf.build.devUrl)
    Write-Host ('  frontendDist    : {0}' -f $conf.build.frontendDist)
    Write-Host ('  externalBin     : {0}' -f ($conf.bundle.externalBin -join ', '))

    if ($conf.build.devUrl -notmatch ':1420') {
        Write-Host '  [WARN] devUrl is not port 1420; make sure vite.config.ts matches' -ForegroundColor Yellow
        $warn++
    } else {
        Write-Host '  [OK]   devUrl port matches vite strictPort 1420' -ForegroundColor Green
    }
}

Write-Host ''
Write-Host '=== 5. Sidecar binaries ===' -ForegroundColor Cyan
$binDir = Join-Path $root 'src-tauri\binaries'
$exes = @()
if (Test-Path $binDir) { $exes = Get-ChildItem $binDir -Filter *.exe -ErrorAction SilentlyContinue }

# 关键检查：tauri.conf.json 里 externalBin 声明的每一项都必须在磁盘上存在，
# 否则 Tauri 的 build script 会在编译到一半时报
#   resource path `binaries/xxx-<triple>.exe` doesn't exist
if (Test-Path $confPath) {
    $conf2 = [System.Text.Encoding]::UTF8.GetString([System.IO.File]::ReadAllBytes($confPath)) | ConvertFrom-Json
    $declared = @($conf2.bundle.externalBin)
    $tripleGuess = 'x86_64-pc-windows-msvc'

    foreach ($entry in $declared) {
        if ([string]::IsNullOrWhiteSpace($entry)) { continue }
        $leaf = Split-Path $entry -Leaf
        $expected = '{0}-{1}.exe' -f $leaf, $tripleGuess
        $hit = $exes | Where-Object { $_.Name -eq $expected }
        if ($hit) {
            Write-Host ('  [OK]   {0} ({1} MB)' -f $hit.Name, [math]::Round($hit.Length / 1MB, 1)) -ForegroundColor Green
        } else {
            Write-Host ('  [FAIL] externalBin declares "{0}" but {1} is missing' -f $entry, $expected) -ForegroundColor Red
            Write-Host '         -> either run scripts\setup-binaries.ps1, or remove it from' -ForegroundColor Red
            Write-Host '            bundle.externalBin + the capability allow-list' -ForegroundColor Red
            $fail++
        }
    }

    # 反向提示：磁盘上有但没声明的
    foreach ($exe in $exes) {
        $name = $exe.Name -replace '-x86_64-pc-windows-msvc\.exe$', '' -replace '-aarch64-pc-windows-msvc\.exe$', ''
        $isDeclared = $declared | Where-Object { (Split-Path $_ -Leaf) -eq $name }
        if (-not $isDeclared) {
            Write-Host ('  [WARN] {0} exists on disk but is not in externalBin' -f $exe.Name) -ForegroundColor Yellow
            $warn++
        }
    }
}

Write-Host ''
Write-Host '=== 6. Toolchain ===' -ForegroundColor Cyan

. (Join-Path $PSScriptRoot 'checks-toolchain.ps1')
$tc = Get-ToolchainReport -ProjectRoot $root
$warn += $tc.Warnings

foreach ($r in $tc.Results) {
    if ($r.Ok) {
        Write-Host ('  [OK]   {0,-9} {1}' -f $r.Name, $r.Detail) -ForegroundColor Green
    } else {
        Write-Host ('  [MISS] {0,-9} {1}' -f $r.Name, $r.Detail) -ForegroundColor Yellow
    }
}

Write-Host ''
if ($fail -eq 0) {
    Write-Host ('PASS - 0 errors, {0} warnings' -f $warn) -ForegroundColor Green
} else {
    Write-Host ('FAIL - {0} errors, {1} warnings' -f $fail, $warn) -ForegroundColor Red
}
exit $fail
