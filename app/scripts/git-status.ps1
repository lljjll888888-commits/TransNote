<#
  看当前有没有"改了但没存 git"的东西

  用法：
    .\git-status.ps1              # 干净则退出码 0，有未提交改动则退出码 1
    .\git-status.ps1 -Quiet       # 只输出一行结论（给别的脚本调用）

  为什么单独做这个：规则书要求"改完就存"，但**人容易忘**。
  把它跑在每轮收尾，就能把"忘了存"变成一个明确的红灯。
#>
param([switch]$Quiet)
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

# 身份兜底（新克隆的仓库没有 user.name/email 时 git 会拒绝提交）
if (-not (& $git -C $root config user.email)) {
    & $git -C $root config user.email "transnote@local"
    & $git -C $root config user.name "TransNote"
}

$dirty = & $git -C $root status --short
$hash = (& $git -C $root rev-parse --short HEAD).Trim()
$subject = (& $git -C $root log -1 --pretty=%s).Trim()

if (-not $dirty) {
    if ($Quiet) { Write-Host "CLEAN $hash" } else {
        Write-Host "状态：干净 —— 没有未提交的改动" -ForegroundColor Green
        Write-Host ("当前版本：{0}  {1}" -f $hash, $subject)
    }
    exit 0
}

if (-not $Quiet) {
    Write-Host "状态：有未提交的改动（规则书要求：改完就存）" -ForegroundColor Yellow
    $dirty | ForEach-Object { Write-Host "   $_" }
    Write-Host ""
    Write-Host "保存：.\git-save.ps1 -Message `"<改了什么>（<为什么>）`"" -ForegroundColor Cyan
    Write-Host "     （或双击项目根目录的  版本-保存.cmd）"
    Write-Host ("当前版本：{0}  {1}" -f $hash, $subject)
} else {
    Write-Host "DIRTY $hash"
}
exit 1
