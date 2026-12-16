# Toolchain detection helper (ASCII only, dot-sourced by preflight.ps1).
#
# Deliberately ASCII-only: Windows PowerShell reads BOM-less .ps1 using the
# ANSI code page, so non-ASCII text inside a script can corrupt parsing.
#
# Do not trust %PATH%: after winget/rustup installs, already-running processes
# still hold the old PATH. Always check the known install locations first.

function Get-ToolchainReport {
    param([string]$ProjectRoot)

    $warnings = 0
    $results = @()

    $known = @{
        'rustc'  = @(
            (Join-Path $env:USERPROFILE '.cargo\bin\rustc.exe'),
            'C:\Program Files\Rust stable\bin\rustc.exe'
        )
        'cargo'  = @(
            (Join-Path $env:USERPROFILE '.cargo\bin\cargo.exe'),
            'C:\Program Files\Rust stable\bin\cargo.exe'
        )
        'node'   = @('C:\Program Files\nodejs\node.exe')
        'npm'    = @('C:\Program Files\nodejs\npm.cmd')
        'python' = @(
            (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'),
            (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'),
            (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python311\python.exe')
        )
    }

    foreach ($tool in @('rustc', 'cargo', 'node', 'npm', 'python')) {
        $found = $null

        foreach ($p in $known[$tool]) {
            if ($p -and (Test-Path $p)) { $found = $p; break }
        }

        if (-not $found) {
            $cmd = Get-Command $tool -ErrorAction SilentlyContinue
            # Skip the Microsoft Store python.exe stub in WindowsApps
            if ($cmd -and $cmd.Source -notmatch 'WindowsApps') { $found = $cmd.Source }
        }

        if ($found) {
            $results += [pscustomobject]@{ Name = $tool; Ok = $true; Detail = $found }
        } else {
            $results += [pscustomobject]@{ Name = $tool; Ok = $false; Detail = 'not found' }
            $warnings++
        }
    }

    # ASR venv
    $venvPy = Join-Path $ProjectRoot 'runtime\venv\Scripts\python.exe'
    if (Test-Path $venvPy) {
        $results += [pscustomobject]@{ Name = 'asr venv'; Ok = $true; Detail = $venvPy }
    } else {
        $results += [pscustomobject]@{
            Name = 'asr venv'; Ok = $false
            Detail = 'missing - run scripts\setup-python.ps1'
        }
        $warnings++
    }

    # Model cache location.
    #
    # Portable layout first: models live in <project>\data\models and travel with
    # the folder. Fall back to the legacy %LOCALAPPDATA% location only if the
    # portable dir is absent (older installs).
    #
    # Note: sentencepiece's C++ layer cannot open non-ASCII paths, so M2M100 used
    # to require an ASCII-only model dir. That is fixed in runtime\asr_worker.py
    # (_patch_sentencepiece_unicode_paths falls back to loading from memory), so
    # models may now live anywhere -- including a CJK project path.
    $modelsRoot = Join-Path $root 'data\models'
    if (-not (Test-Path $modelsRoot)) {
        $legacy = Join-Path $env:LOCALAPPDATA 'local.transnote.desktop\models'
        if (Test-Path $legacy) { $modelsRoot = $legacy }
    }

    # whisper models live in three places (2026-10-18; this used to look at hub\ only):
    #   models\models--*faster-whisper*      CT2 (CPU) models; the worker uses download_root = models\
    #   models\hub\models--*faster-whisper*  HF_HOME default cache (older installs / ad-hoc scripts)
    #   models\ggml\ggml-*.bin               whisper.cpp models (default engine, GPU or CPU)
    $ct2 = @(Get-ChildItem $modelsRoot -Directory -Filter 'models--*faster-whisper*' -ErrorAction SilentlyContinue) +
           @(Get-ChildItem (Join-Path $modelsRoot 'hub') -Directory -Filter 'models--*faster-whisper*' -ErrorAction SilentlyContinue)
    $ct2Mb = 0
    foreach ($d in $ct2) {
        $ct2Mb += ((Get-ChildItem $d.FullName -Recurse -File -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum / 1MB)
    }
    $ggml = @(Get-ChildItem (Join-Path $modelsRoot 'ggml') -File -Filter 'ggml-*.bin' -ErrorAction SilentlyContinue)
    $ggmlMb = ($ggml | Measure-Object Length -Sum).Sum / 1MB
    if ($ct2.Count -gt 0 -or $ggml.Count -gt 0) {
        $results += [pscustomobject]@{
            Name = 'whisper'; Ok = $true
            Detail = ('GGML {0} ({1} MB) + CT2 {2} ({3} MB)' -f $ggml.Count, [math]::Round($ggmlMb, 0), $ct2.Count, [math]::Round($ct2Mb, 0))
        }
    } else {
        $results += [pscustomobject]@{
            Name = 'whisper'; Ok = $true
            Detail = 'not downloaded yet (auto on first run, ~1.5 GB)'
        }
    }

    # translation model (NLLB preferred, M2M100 as fallback)
    $mtNllb = Join-Path $modelsRoot 'translate\nllb-200-distilled-600M-ct2\model.bin'
    $mtM2m = Join-Path $modelsRoot 'translate\m2m100-418M-ct2\model.bin'
    if (Test-Path $mtNllb) {
        $results += [pscustomobject]@{
            Name = 'translate'; Ok = $true; Detail = 'NLLB-200 600M (default)'
        }
    } elseif (Test-Path $mtM2m) {
        $results += [pscustomobject]@{
            Name = 'translate'; Ok = $true; Detail = 'M2M100 only (lower quality)'
        }
    } else {
        $results += [pscustomobject]@{
            Name = 'translate'; Ok = $false
            Detail = 'missing - run: runtime\venv\Scripts\python.exe runtime\convert_translate_model.py'
        }
        $warnings++
    }

    return [pscustomobject]@{ Results = $results; Warnings = $warnings }
}
