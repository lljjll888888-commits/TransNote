# 在桌面创建快捷方式
#
# 创建三个：
#   1. TransNote  —— 启动应用
#   2. TransNote 项目 —— 打开项目目录
#   3. Python (TransNote)  —— 打开 Python 交互环境
#
# ASCII-only on purpose: Windows PowerShell reads BOM-less .ps1 as ANSI.

$ErrorActionPreference = 'Stop'

$projectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$desktop = [Environment]::GetFolderPath('Desktop')
$shell = New-Object -ComObject WScript.Shell

function New-Shortcut {
    param(
        [string]$Name,
        [string]$TargetPath,
        [string]$Arguments = '',
        [string]$WorkingDir = '',
        [string]$Description = '',
        [string]$IconLocation = ''
    )
    $lnkPath = Join-Path $desktop ("{0}.lnk" -f $Name)
    $sc = $shell.CreateShortcut($lnkPath)
    $sc.TargetPath = $TargetPath
    if ($Arguments) { $sc.Arguments = $Arguments }
    if ($WorkingDir) { $sc.WorkingDirectory = $WorkingDir }
    if ($Description) { $sc.Description = $Description }
    if ($IconLocation) { $sc.IconLocation = $IconLocation }
    $sc.Save()
    Write-Host ('  [OK]   {0}' -f $lnkPath) -ForegroundColor Green
}

Write-Host ''
Write-Host ('Desktop: {0}' -f $desktop) -ForegroundColor Cyan
Write-Host ''

# ---- 1. 应用启动器 ----
# 用 powershell.exe 跑 npm run app，并保持窗口打开以便看日志
$launchCmd = 'Set-Location -LiteralPath ''' + $projectRoot + '''; ' +
             'Write-Host ''Starting TransNote...'' -ForegroundColor Cyan; ' +
             'npm run app'
New-Shortcut `
    -Name 'TransNote' `
    -TargetPath 'powershell.exe' `
    -Arguments ('-NoExit -ExecutionPolicy Bypass -Command "{0}"' -f $launchCmd) `
    -WorkingDir $projectRoot `
    -Description 'TransNote - local video transcription' `
    -IconLocation (Join-Path $projectRoot 'src-tauri\icons\icon.ico')

# ---- 2. 项目目录 ----
# 中文名用 Unicode 码位构造，避免 .ps1 被按 ANSI 读取时乱码。
# "项目" = U+9879 U+76EE
$zhProject = [string][char]0x9879 + [string][char]0x76EE
$projectLinkName = 'TransNote ' + $zhProject

New-Shortcut `
    -Name $projectLinkName `
    -TargetPath 'explorer.exe' `
    -Arguments ('"{0}"' -f $projectRoot) `
    -Description 'TransNote project folder' `
    -IconLocation (Join-Path $projectRoot 'src-tauri\icons\icon.ico')

# ---- 3. Python 控制台 ----
# 优先用项目 venv（已装 faster-whisper），退回系统 Python
$venvPy = Join-Path $projectRoot 'runtime\venv\Scripts\python.exe'
$sysPy = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'

if (Test-Path $venvPy) {
    $pyTarget = $venvPy
    $pyWorkDir = Join-Path $projectRoot 'runtime'
    $pyDesc = 'Python (TransNote venv, has faster-whisper)'
} elseif (Test-Path $sysPy) {
    $pyTarget = $sysPy
    $pyWorkDir = $projectRoot
    $pyDesc = 'Python (system)'
} else {
    $pyTarget = 'python.exe'
    $pyWorkDir = $projectRoot
    $pyDesc = 'Python'
}

New-Shortcut `
    -Name 'Python (TransNote)' `
    -TargetPath 'powershell.exe' `
    -Arguments ('-NoExit -Command "& ''{0}''"' -f $pyTarget) `
    -WorkingDir $pyWorkDir `
    -Description $pyDesc

Write-Host ''
Write-Host 'Done. Three shortcuts created on the desktop.' -ForegroundColor Green
Write-Host ''
Write-Host 'Note: the Python shortcut uses the project venv, which already has' -ForegroundColor DarkGray
Write-Host '      faster-whisper installed. For general Python work use the' -ForegroundColor DarkGray
Write-Host '      system install at:' -ForegroundColor DarkGray
Write-Host ('      {0}' -f $sysPy) -ForegroundColor DarkGray
