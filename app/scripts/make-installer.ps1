# TransNote / make-installer.ps1
# Build the one file users download: TransNote-Setup.exe.
#
# Contents: the app, the launcher, yt-dlp / qjs, a STANDALONE Python with the packages
# the app needs, the whisper.cpp engine, the user guide and the licence texts.
# NOT included: speech / translation models. The app downloads them from Hugging Face on
# first start (runtime\fetch_models.py).
#
# Output: <workspace>\TransNote-开发资料\产物\dist-installer\
#   TransNote-Setup.exe
#   whisper-engine-win64.zip   (runtime\whisper, for people building from source)
#
# Before running: setup-binaries.ps1 and setup-python.ps1 must have been run once.
param(
  [string]$Out = "",
  [switch]$StageOnly     # assemble and scan the files, do not compile
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)   # app\scripts -> app -> repo
$app = Join-Path $root "app"
$py = Join-Path $app "runtime\venv\Scripts\python.exe"
if (-not $Out) { $Out = Join-Path (Split-Path -Parent $root) "TransNote-开发资料\产物\dist-installer" }
New-Item -ItemType Directory -Force -Path $Out | Out-Null

function Step($name) { Write-Host ""; Write-Host "=== $name ===" -ForegroundColor Cyan }
# PowerShell 7 turns stderr lines of native tools into terminating errors; check exit codes instead.
function Invoke-Native([scriptblock]$cmd, [string]$what) {
  $prev = $ErrorActionPreference
  $ErrorActionPreference = "Continue"
  try { & $cmd } finally { $ErrorActionPreference = $prev }
  if ($LASTEXITCODE -ne 0) { throw "$what failed (exit $LASTEXITCODE)" }
}
function Copy-Tree([string]$from, [string]$to, [string[]]$more) {
  & robocopy $from $to /NFL /NDL /NJH /NJS /R:1 /W:1 @more | Out-Null
  if ($LASTEXITCODE -ge 8) { throw "robocopy failed: $from" }
}

# ---------------------------------------------------------------- 1. stage the runtime
# Short path on purpose: NSIS fails on source paths longer than 260 characters.
Step "1/4 stage the runtime"
$stage = Join-Path $env:TEMP "tn-stage"
if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
$inner = Join-Path $stage "TransNote"
$rt = Join-Path $inner "app\runtime"
New-Item -ItemType Directory -Force -Path $rt | Out-Null
Get-ChildItem (Join-Path $app "runtime") -File -Filter *.py |
  Where-Object { $_.Name -notlike "test_*" } | Copy-Item -Destination $rt

# Standalone interpreter, not the venv: a venv only redirects to the Python installed on this PC,
# so it does not start anywhere else.
$cfg = Get-Content (Join-Path $app "runtime\venv\pyvenv.cfg")
$pyHome = (($cfg | Where-Object { $_ -match '^\s*home\s*=' } | Select-Object -First 1) -replace '^\s*home\s*=\s*', '').Trim()
if (-not (Test-Path (Join-Path $pyHome "python.exe"))) { throw "base python not found: '$pyHome'" }
$pyDst = Join-Path $rt "python"
New-Item -ItemType Directory -Force -Path $pyDst | Out-Null
$core = @("python.exe", "pythonw.exe", "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt")
$core += @(Get-ChildItem $pyHome -File -Filter "python3*.dll" | ForEach-Object { $_.Name })
foreach ($f in $core) {
  $p = Join-Path $pyHome $f
  if (Test-Path $p) { Copy-Item $p $pyDst -Force }
}
Copy-Tree (Join-Path $pyHome "DLLs") (Join-Path $pyDst "DLLs") @("/E", "/XD", "__pycache__")
$lib = Join-Path $pyHome "Lib"
Copy-Tree $lib (Join-Path $pyDst "Lib") (@("/E", "/XD", "__pycache__") +
  @("site-packages", "test", "idlelib", "tkinter", "turtledemo" | ForEach-Object { Join-Path $lib $_ }))

# Packages nothing in runtime\*.py imports: torch & co. (model conversion only), edge-tts and its
# dependencies (test audio only), pip. DarkGarden*: a GPL demo font inside reportlab, unused.
$spSrc = Join-Path $app "runtime\venv\Lib\site-packages"
$drop = "torch|torchgen|functorch|sympy|cmake|edge_tts|aiohttp|aiohappyeyeballs|aiosignal|frozenlist|multidict|propcache|yarl|pip"
$dropDirs = @(Get-ChildItem $spSrc -Directory |
  Where-Object { $_.Name -match "^($drop)(-.*\.dist-info)?$" } | ForEach-Object { $_.FullName })
Copy-Tree $spSrc (Join-Path $pyDst "Lib\site-packages") (@("/E", "/XD", "__pycache__", ".pytest_cache") + $dropDirs + @("/XF", "DarkGarden*"))

# whisper.cpp engine + the Vulkan loader next to it: ggml-vulkan.dll imports vulkan-1.dll statically, so
# without the loader the engine cannot even start (not on the CPU either) on a PC without a Vulkan driver.
$engine = Join-Path $app "runtime\whisper"
if (-not (Test-Path (Join-Path $engine "whisper-server.exe"))) { throw "missing $engine (run setup-binaries.ps1)" }
$wDst = Join-Path $rt "whisper"
Copy-Tree $engine $wDst @("*.exe", "*.dll")
$sys32 = Join-Path $env:WINDIR "System32"
Copy-Item (Join-Path $sys32 "vulkan-1.dll") $wDst -Force

# VC++ runtime next to every exe (Microsoft's "app-local deployment"): a clean Windows may not have it.
# vcomp140 = OpenMP, imported by ggml-cpu.dll.
foreach ($dir in @($stage, (Join-Path $inner "app\src-tauri\target\release"), $pyDst, $wDst)) {
  New-Item -ItemType Directory -Force -Path $dir | Out-Null
  foreach ($d in @("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll", "vcomp140.dll")) {
    $t = Join-Path $dir $d
    if (-not (Test-Path $t)) { Copy-Item (Join-Path $sys32 $d) $t }
  }
}
# yt-dlp / qjs must sit next to the nested app exe as well
foreach ($b in @("yt-dlp", "qjs")) {
  Copy-Item (Join-Path $app "src-tauri\binaries\$b-x86_64-pc-windows-msvc.exe") (Join-Path $inner "app\src-tauri\target\release\$b.exe")
}

Step "2/4 licences and user guide"
Invoke-Native { & $py (Join-Path $app "scripts\gen_third_party_notices.py") } "third-party notices"
Copy-Item (Join-Path $app "runtime\licenses\THIRD-PARTY-NOTICES.txt") $stage
Copy-Item (Join-Path $root "LICENSE") (Join-Path $stage "LICENSE.txt")
Invoke-Native { & $py (Join-Path $app "scripts\build_user_guide.py") (Join-Path $inner "使用说明.html") } "user guide"

# the staged Python has to work on its own
Invoke-Native { & (Join-Path $pyDst "python.exe") -B -I -c "import faster_whisper, ctranslate2, transformers, sentencepiece, av, numpy, sounddevice, docx, reportlab, rapidocr_onnxruntime, pypdfium2; print('staged python OK')" } "staged python"
Invoke-Native { & $py (Join-Path $app "scripts\scan_secrets.py") --dir $stage } "secret scan"
$mb = [int](((Get-ChildItem $stage -Recurse -File | Measure-Object Length -Sum).Sum) / 1MB)
Write-Host "  staged: $stage ($mb MB)"
if ($StageOnly) { exit 0 }

# ---------------------------------------------------------------- 3. compile + bundle
Step "3/4 compile and bundle"
# Own target folder, so a running TransNote (which locks its exe) is left alone.
if (-not $env:CARGO_TARGET_DIR) { $env:CARGO_TARGET_DIR = Join-Path $app "src-tauri\target\installer" }
# Keep this PC's user name and folder names out of the published exe (panic messages embed source paths).
$env:RUSTFLAGS = "--remap-path-prefix=$env:USERPROFILE=~"
$env:CARGO_ENCODED_RUSTFLAGS = @("--remap-path-prefix=$env:USERPROFILE=~", "--remap-path-prefix=$root=TransNote") -join [char]0x1f
Invoke-Native { cargo build --release --manifest-path (Join-Path $root "launcher\Cargo.toml") } "launcher build"
Copy-Item (Join-Path $env:CARGO_TARGET_DIR "release\TransNote.exe") (Join-Path $app "src-tauri\binaries\TransNote-x86_64-pc-windows-msvc.exe") -Force
$env:TN_PAYLOAD_DIR = $stage      # read by nsis\installer.nsi
Push-Location $app
try { Invoke-Native { npx tauri build --features custom-protocol } "tauri build" } finally { Pop-Location }

Step "4/4 collect"
$setup = Get-ChildItem (Join-Path $env:CARGO_TARGET_DIR "release\bundle\nsis") -Filter *.exe |
  Sort-Object LastWriteTime -Descending | Select-Object -First 1
Copy-Item $setup.FullName (Join-Path $Out "TransNote-Setup.exe") -Force
Invoke-Native { & $py (Join-Path $app "scripts\scan_secrets.py") --dir (Join-Path $env:CARGO_TARGET_DIR "release\transnote-app.exe") } "secret scan (exe)"
$zip = Join-Path $Out "whisper-engine-win64.zip"
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path (Join-Path $engine "*") -DestinationPath $zip
Get-ChildItem $Out -File | ForEach-Object { "  {0,-28} {1,8:N1} MB" -f $_.Name, ($_.Length / 1MB) }
exit 0
