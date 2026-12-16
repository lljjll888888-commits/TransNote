<#
  回到某个历史版本

  用法：
    .\git-restore.ps1                 # 先列出可选版本，然后按提示输入序号
    .\git-restore.ps1 -Version 3      # 回到列表里的第 3 个
    .\git-restore.ps1 -Last           # 回到上一版（最常用）
    .\git-restore.ps1 -Tag v0.1-baseline
    .\git-restore.ps1 -Version 3 -Yes # 不再询问

  重要：**这个操作不会丢东西**。它会：
    1) 先把当前状态自动存一版（叫「回退前自动存档 …」），所以随时能再回来；
    2) 再把工作区的内容变成目标版本的样子，并作为一个**新版本**提交。
  也就是说历史只会变长、不会丢；想取消回退，就再执行一次 `-Last`
  （回到刚才那个「回退前自动存档」）。

  数据类文件（录音/模型/媒体库/API Key）不在版本管理里，回退**不会**动它们。
#>
param(
    [int]$Version = 0,
    [switch]$Last,
    [string]$Tag = "",
    [switch]$Yes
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
function Commit-Message([string]$git, [string]$root, [string]$text) {
    $f = Join-Path $env:TEMP ("tn-git-msg-" + [guid]::NewGuid().ToString("N") + ".txt")
    [System.IO.File]::WriteAllText($f, $text, (New-Object System.Text.UTF8Encoding($false)))
    & $git -C $root commit -F $f | Out-Null
    Remove-Item $f -Force -ErrorAction SilentlyContinue
}

$git = Find-Git
$root = (& $git -C $PSScriptRoot rev-parse --show-toplevel).Trim()
# 身份兜底：新克隆的仓库没有 user.name/email 时 git 会拒绝提交（英文报错，很劝退）
if (-not (& $git -C $root config user.email)) {
    & $git -C $root config user.email "transnote@local"
    & $git -C $root config user.name "TransNote"
    Write-Host "（已为本仓库设置提交身份：TransNote <transnote@local>）" -ForegroundColor DarkGray
}


# 取版本列表（与 git-log.ps1 一致，保证序号含义相同）
$raw = & $git -C $root log -n 50 --date=format:"%Y-%m-%d %H:%M" --pretty=format:"%h|%ad|%s"
$list = @()
foreach ($line in $raw) {
    if ($line -match '^([0-9a-f]{7,})\|(.+?)\|(.*)$') {
        $list += [pscustomobject]@{ Hash = $Matches[1]; Date = $Matches[2]; Subject = $Matches[3] }
    }
}

$target = $null
if ($Last) {
    if ($list.Count -lt 2) { throw "还没有上一版可以回退（只有一个版本）" }
    $target = $list[1]
} elseif ($Tag) {
    $h = (& $git -C $root rev-list -n 1 $Tag 2>$null)
    if (-not $h) { throw "找不到标签：$Tag" }
    $target = [pscustomobject]@{ Hash = $h.Substring(0, 7); Date = ""; Subject = "标签 $Tag" }
} elseif ($Version -gt 0) {
    if ($Version -gt $list.Count) { throw "序号超出范围（共 $($list.Count) 个版本）" }
    $target = $list[$Version - 1]
} else {
    Write-Host "== 可回退的版本（新 → 旧）" -ForegroundColor Cyan
    for ($i = 0; $i -lt $list.Count; $i++) {
        Write-Host ("  [{0,2}] {1}  {2}  {3}" -f ($i + 1), $list[$i].Hash, $list[$i].Date, $list[$i].Subject)
    }
    $pick = Read-Host "输入要回到的序号（直接回车＝取消）"
    if (-not $pick) { Write-Host "已取消"; exit 0 }
    $Version = [int]$pick
    if ($Version -lt 1 -or $Version -gt $list.Count) { throw "序号超出范围" }
    $target = $list[$Version - 1]
}

Write-Host ("准备回到：{0}  {1}  {2}" -f $target.Hash, $target.Date, $target.Subject) -ForegroundColor Yellow

# 提醒：回退 = "把工作区变成那个版本的样子"，所以**比目标版本新的文件也会消失** ——
# 包括这三个 git 脚本本身（如果目标版本还没有它们）。历史仍在，撤销命令下面会打印。
$full = (& $git -C $root rev-parse $target.Hash).Trim()
$selfInTarget = (& $git -C $root ls-tree -r --name-only $full -- "app/scripts/git-restore.ps1")
if (-not $selfInTarget) {
    Write-Host "注意：目标版本还没有这些 git 脚本，回退后它们会暂时消失（内容没丢，撤销命令会打印）" -ForegroundColor Yellow
}

if (-not $Yes) {
    $ok = Read-Host "确认？当前内容会先自动存一版（y/N）"
    if ($ok -notmatch '^[yY]') { Write-Host "已取消"; exit 0 }
}

# 1) 回退前自动存档（保证"回退"本身也可回退）
$dirty = & $git -C $root status --short
if ($dirty) {
    & $git -C $root add -A | Out-Null
    Commit-Message $git $root ("回退前自动存档 " + (Get-Date -Format "yyyy-MM-dd HH:mm"))
    Write-Host "已把当前改动自动存为一版" -ForegroundColor Green
}

# 2) 让工作区等于目标版本（只动"版本库跟踪的文件"，不碰录音/模型/媒体库）
& $git -C $root read-tree -u --reset $full
if ($LASTEXITCODE -ne 0) {
    Write-Host "read-tree 失败，退回逐文件检出…" -ForegroundColor Yellow
    & $git -C $root checkout $full -- .
}

# 3) 提交成新版本
$subject = "回退到 $($target.Hash)：$($target.Subject)"
Commit-Message $git $root $subject

$now = (& $git -C $root rev-parse --short HEAD).Trim()
Write-Host ""
Write-Host "已回到 $($target.Hash) 的内容（记为新版本 $now，历史没丢）" -ForegroundColor Green
if (Test-Path (Join-Path $root "app\scripts\git-restore.ps1")) {
    Write-Host "反悔就再执行：.\git-restore.ps1 -Last"
} else {
    Write-Host "反悔（脚本这次一起回退了，用下面这条命令）：" -ForegroundColor Yellow
    Write-Host ("  & '{0}' -C '{1}' read-tree -u --reset HEAD~1 ; & '{0}' -C '{1}' commit -m '撤销回退'" -f $git, $root)
}
Write-Host "如果是源码回退了，记得重新构建：.\build.ps1" -ForegroundColor Yellow
