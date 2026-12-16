# TransNote / build.ps1
# Full rebuild: frontend -> Rust release -> launcher -> copy launcher to project root.
#
# The frontend MUST be built before the Rust step: Tauri embeds dist/ into the
# exe at compile time.
#
# ASCII only on purpose: PowerShell mangles UTF-8 inside .ps1 files unless they
# have a BOM, and this script must not break in any console codepage.

$ErrorActionPreference = "Stop"

# PowerShell 7.4+ turns *any* stderr output from a native command into a
# terminating error when ErrorActionPreference is Stop. cargo prints benign
# warnings to stderr (e.g. the linker's ".dll.lib created" note), which made
# this script abort with "cargo build failed" even though the build finished.
# We already check $LASTEXITCODE after every native call, so turn that
# translation off explicitly.
if (Get-Variable -Name PSNativeCommandUseErrorActionPreference -ErrorAction SilentlyContinue) {
    $PSNativeCommandUseErrorActionPreference = $false
}

$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)   # app\scripts -> app -> TransNote
$app  = Join-Path $root "app"

# Windows locks a running exe, so the linker cannot overwrite it ("access denied"), but it can be renamed:
# move it aside and the running app keeps working until the user closes it.
# Two names, because cargo hard-links release\transnote-app.exe to release\deps\transnote_app.exe.
$exe = Join-Path $app "src-tauri\target\release\transnote-app.exe"
foreach ($f in @($exe, (Join-Path $app "src-tauri\target\release\deps\transnote_app.exe"))) {
    Get-ChildItem (Split-Path $f) -Filter "*.old-*.exe" -ErrorAction SilentlyContinue |
        Remove-Item -ErrorAction SilentlyContinue     # leftovers; ones still running stay
    if (-not (Test-Path $f)) { continue }
    try { [IO.File]::Open($f, 'Open', 'ReadWrite', 'None').Close() }
    catch {
        Rename-Item $f ("{0}.old-{1}.exe" -f [IO.Path]::GetFileNameWithoutExtension($f), (Get-Date -Format "yyyyMMdd-HHmmss"))
        Write-Host 'TransNote is open: it keeps running, restart it to get the new build.' -ForegroundColor Yellow
    }
}

$env:PATH = "$env:USERPROFILE\.cargo\bin;C:\Program Files\nodejs;$env:PATH"

function Step($name) { Write-Host ""; Write-Host "=== $name ===" -ForegroundColor Cyan }

# Run every native command with ErrorActionPreference=Continue: with "Stop",
# PowerShell 7 turns each stderr line from a native tool into a *terminating*
# error, so a benign cargo/linker warning aborts the build even though it
# succeeded. We check $LASTEXITCODE ourselves instead.
function Invoke-Native([scriptblock]$cmd, [string]$what) {
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try { & $cmd } finally { $ErrorActionPreference = $prev }
    if ($LASTEXITCODE -ne 0) { throw "$what failed (exit $LASTEXITCODE)" }
}

Step "1/3 frontend (tsc + vite)"
Push-Location $app
Invoke-Native { & (Join-Path $app "node_modules\.bin\tsc.cmd") --noEmit } "tsc"
Invoke-Native { & (Join-Path $app "node_modules\.bin\vite.cmd") build } "vite"
Pop-Location

Step "2/3 rust release"
Push-Location (Join-Path $app "src-tauri")
# NOTE: `cargo build --release` is NOT enough. Tauri decides between
# "serve from vite dev server" and "serve assets embedded in the exe" with
#   dev: cfg!(not(feature = "custom-protocol"))
# so without that feature the release exe opens http://localhost:1420 and dies
# with ERR_CONNECTION_REFUSED. It is declared in Cargo.toml; passing it here too
# keeps this working even if someone trims the manifest.
# cargo prints warnings to stderr; redirect them into the normal output stream so
# they can never be mistaken for a failure (see the note above).
Invoke-Native { cargo build --release --features custom-protocol --message-format short } "cargo build"
Pop-Location

Step "3/3 launcher"
Invoke-Native { cargo build --release --manifest-path (Join-Path $root "launcher\Cargo.toml") } "launcher build"

$launcher = Join-Path $root "launcher\target\release\TransNote.exe"
$dest     = Join-Path (Split-Path -Parent $root) "TransNote.exe"
Copy-Item $launcher $dest -Force

Write-Host ""
Write-Host "OK" -ForegroundColor Green
Write-Host "  app      : $exe"
Write-Host "  launcher : $dest"

# Rules book §1: every change must be saved to git. Remind instead of relying on memory.
$gitExe = Join-Path (Split-Path -Parent $root) "TransNote-开发资料\git工具\MinGit\cmd\git.exe"
if (Test-Path $gitExe) {
    $dirty = & $gitExe -C $root status --short
    if ($dirty) {
        Write-Host ""
        Write-Host "NOTE: working tree has uncommitted changes (rules book §1 - always save):" -ForegroundColor Yellow
        Write-Host "      .\app\scripts\git-save.ps1 -Message `"...`"     or double-click the save shortcut"
    }
}
