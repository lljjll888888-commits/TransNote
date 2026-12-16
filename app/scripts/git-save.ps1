<#
  保存当前版本（打一个"存档点"）

  用法：
    .\git-save.ps1                       # 说明自动写成时间戳
    .\git-save.ps1 -Message "改了字幕位置"
    .\git-save.ps1 -List                 # 只看看有哪些改动，不保存

  说明：会把**已跟踪的源码/脚本/文档**的改动存成一个新版本。
        你的录音、模型、媒体库、API Key 不在版本库里（见根目录 .gitignore），
        所以不会因为存档而泄露或拖慢。
#>
param(
    [string]$Message = "",
    [switch]$List
)
$ErrorActionPreference = 'Stop'

function Find-Git {
    $cands = @(
        (Join-Path $PSScriptRoot "..\..\..\TransNote-开发资料\git工具\MinGit\cmd\git.exe"),
        (Join-Path $PSScriptRoot "..\..\..\TransNote-开发资料\git工具\MinGit\cmd\git.exe")
    )
    foreach ($c in $cands) { if (Test-Path $c) { return (Resolve-Path $c).Path } }
    $cmd = Get-Command git -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    throw "找不到 git.exe（应在 <工作区>\TransNote-开发资料\git工具\MinGit\cmd\git.exe）"
}
function Repo-Root([string]$git) { (& $git -C $PSScriptRoot rev-parse --show-toplevel).Trim() }

$git = Find-Git
$root = Repo-Root $git

Write-Host "== 版本库：$root" -ForegroundColor Cyan
# 身份兜底：新克隆的仓库没有 user.name/email 时 git 会拒绝提交（英文报错，很劝退）
if (-not (& $git -C $root config user.email)) {
    & $git -C $root config user.email "transnote@local"
    & $git -C $root config user.name "TransNote"
    Write-Host "（已为本仓库设置提交身份：TransNote <transnote@local>）" -ForegroundColor DarkGray
}
$status = & $git -C $root status --short
if ($status) {
    Write-Host "== 有这些改动：" -ForegroundColor Cyan
    $status | ForEach-Object { Write-Host "   $_" }
} else {
    Write-Host "== 没有改动（工作区与最新的版本一致）" -ForegroundColor Green
}
if ($List) { exit 0 }
if (-not $status) { exit 0 }

if (-not $Message) { $Message = "存档 " + (Get-Date -Format "yyyy-MM-dd HH:mm") }

# 提交信息写进临时文件再用 -F 提交：避免 PowerShell 传参把中文变成乱码
$msgFile = Join-Path $env:TEMP ("tn-git-msg-" + [guid]::NewGuid().ToString("N") + ".txt")
[System.IO.File]::WriteAllText($msgFile, $Message, (New-Object System.Text.UTF8Encoding($false)))

& $git -C $root add -A | Out-Null
& $git -C $root commit -F $msgFile | Out-Null
Remove-Item $msgFile -Force -ErrorAction SilentlyContinue

$hash = (& $git -C $root rev-parse --short HEAD).Trim()
$subj = (& $git -C $root log -1 --pretty=%s).Trim()
Write-Host ""
Write-Host "已保存：$hash  $subj" -ForegroundColor Green
Write-Host "要看历史：.\git-log.ps1      要回到上一版：.\git-restore.ps1 -Last"
