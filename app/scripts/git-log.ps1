<#
  看版本历史（从新到旧）

  用法：
    .\git-log.ps1              # 最近 15 个版本
    .\git-log.ps1 -Count 50

  列表里的**序号**可以直接给 git-restore.ps1 用（例如回退到第 3 个：.\git-restore.ps1 -Version 3）。
  带 "v0.1-baseline" 这类标签的版本是"里程碑"，一般不要删。
#>
param([int]$Count = 15)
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

$git = Find-Git
$root = (& $git -C $PSScriptRoot rev-parse --show-toplevel).Trim()
# 身份兜底：新克隆的仓库没有 user.name/email 时 git 会拒绝提交（英文报错，很劝退）
if (-not (& $git -C $root config user.email)) {
    & $git -C $root config user.email "transnote@local"
    & $git -C $root config user.name "TransNote"
    Write-Host "（已为本仓库设置提交身份：TransNote <transnote@local>）" -ForegroundColor DarkGray
}


# 一行一个版本：hash|日期|说明|改动文件数|标签
$fmt = "%h|%ad|%s|%n|%d"
$raw = & $git -C $root log -n $Count --date=format:"%Y-%m-%d %H:%M" --pretty=format:"%h|%ad|%s|" --shortstat
$entries = @()
$cur = $null
foreach ($line in $raw) {
    if ($line -match '^([0-9a-f]{7,})\|(.+?)\|(.*)\|$') {
        if ($cur) { $entries += $cur }
        $cur = [pscustomobject]@{ Hash = $Matches[1]; Date = $Matches[2]; Subject = $Matches[3]; Files = 0 }
    } elseif ($line -match '(\d+) file') {
        if ($cur) { $cur.Files = [int]$Matches[1] }
    }
}
if ($cur) { $entries += $cur }

$tags = @{}
& $git -C $root tag | ForEach-Object { $tags[$_] = $true }
$head = (& $git -C $root rev-parse --short HEAD).Trim()

Write-Host "== 版本历史（新 → 旧）" -ForegroundColor Cyan
$i = 1
foreach ($e in $entries) {
    $mark = if ($e.Hash -eq $head) { " ← 当前" } else { "" }
    Write-Host ("  [{0,2}] {1}  {2}  {3}{4}" -f $i, $e.Hash, $e.Date, $e.Subject, $mark)
    if ($e.Files -gt 0) { Write-Host ("        改动 {0} 个文件" -f $e.Files) -ForegroundColor DarkGray }
    $i++
}
Write-Host ""
Write-Host "回到某一版：.\git-restore.ps1 -Version <序号>    回到上一版：.\git-restore.ps1 -Last"
