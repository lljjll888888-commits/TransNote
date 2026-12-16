<#
  验证「存档 / 历史 / 回退」三个脚本真的可用（回归测试）

  做法：把版本库克隆到临时目录，在克隆里做改动 → 存档 → 回退 → 检查文件内容
  是否真的回到旧版本、"反悔"能否再回去、未提交的改动会不会丢。
  **全程在临时目录，不动真仓库。**

  用法：powershell -NoProfile -File verify_git_rollback.ps1
#>
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$gitExe = Join-Path (Split-Path -Parent $root) "TransNote-开发资料\git工具\MinGit\cmd\git.exe"
if (-not (Test-Path $gitExe)) {
    $c = Get-Command git -ErrorAction SilentlyContinue
    if (-not $c) { throw "找不到 git.exe" }
    $gitExe = $c.Source
}
$ps5 = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
$clone = Join-Path $env:TEMP ("tn-rollback-test-" + (Get-Date -Format "HHmmss"))
$fail = 0
function Step([string]$name, [bool]$ok, [string]$detail = "") {
    if ($ok) { Write-Host "  [OK]   $name" -ForegroundColor Green }
    else { Write-Host "  [FAIL] $name  $detail" -ForegroundColor Red; $script:fail++ }
}
function Has([string]$file, [string]$pattern) {
    return (Select-String -Path $file -Pattern $pattern -Quiet) -eq $true
}
function Log([string]$repo, [int]$n = 10) {
    return ((& $gitExe -C $repo log --oneline -n $n) -join "`n")
}

Write-Host "== 克隆到临时目录：$clone" -ForegroundColor Cyan
& $gitExe clone --quiet $root $clone
if ($LASTEXITCODE -ne 0) { throw "克隆失败" }
# 让克隆里的脚本能找到 git（走 PATH 兜底分支，顺便验证脚本的查找逻辑）
$env:PATH = (Split-Path $gitExe) + ";" + $env:PATH

$save = Join-Path $clone "app\scripts\git-save.ps1"
$restore = Join-Path $clone "app\scripts\git-restore.ps1"
$logPs = Join-Path $clone "app\scripts\git-log.ps1"
$styles = Join-Path $clone "app\src\base.css"
$readme = Join-Path $clone "app\README.md"
$M1 = "/* ROLLBACK-TEST-MARKER-1 */"
$M2 = "<!-- ROLLBACK-TEST-MARKER-2 -->"

Write-Host "== 0) 新克隆没有提交身份 → 脚本应自动补上" -ForegroundColor Cyan
$id0 = (& $gitExe -C $clone config user.email)
Step "克隆里初始没有 user.email" ([string]::IsNullOrWhiteSpace($id0)) "email=$id0"

Write-Host "== 1) 两次存档" -ForegroundColor Cyan
Add-Content -Path $styles -Value $M1 -Encoding UTF8
& $ps5 -NoProfile -File $save -Message "测试提交一" | Out-Null
Add-Content -Path $readme -Value $M2 -Encoding UTF8
& $ps5 -NoProfile -File $save -Message "测试提交二" | Out-Null
$lg = Log $clone
Step "身份已自动设置" ((& $gitExe -C $clone config user.email) -eq "transnote@local")
Step "两个提交都在历史里" (($lg -match '测试提交一') -and ($lg -match '测试提交二')) "log=$lg"

Write-Host "== 2) 回退到上一版（-Last）：应丢掉提交二的改动、保留提交一" -ForegroundColor Cyan
& $ps5 -NoProfile -File $restore -Last -Yes | Out-Null
Step "提交二的标记已消失" ((Has $readme 'ROLLBACK-TEST-MARKER-2') -eq $false)
Step "提交一的标记还在" ((Has $styles 'ROLLBACK-TEST-MARKER-1') -eq $true)
Step "回退被记为新版本（历史没丢）" ((Log $clone) -match '回退到')

Write-Host "== 3) 反悔：再 -Last 应回到提交二" -ForegroundColor Cyan
& $ps5 -NoProfile -File $restore -Last -Yes | Out-Null
Step "提交二的标记又回来了" ((Has $readme 'ROLLBACK-TEST-MARKER-2') -eq $true)

Write-Host "== 4) 有未提交改动时回退：先自动存档，且改动不丢" -ForegroundColor Cyan
Add-Content -Path $readme -Value "<!-- DIRTY-MARKER -->" -Encoding UTF8
& $ps5 -NoProfile -File $restore -Last -Yes | Out-Null
$lg2 = Log $clone 12
Step "出现「回退前自动存档」" ($lg2 -match '回退前自动存档') "log=$lg2"
$diff = & $gitExe -C $clone log -n 12 -p --pretty=format:%s | Out-String
Step "未提交的改动被存进了那一版（没丢）" ($diff -match 'DIRTY-MARKER')

Write-Host "== 5) git-log.ps1 能列出版本" -ForegroundColor Cyan
$out = & $ps5 -NoProfile -File $logPs 2>&1 | Out-String
Step "列出了[1][2]…且标出当前版本" (($out -match '\[ 1\]') -and ($out -match '当前'))

Write-Host "== 6) 数据/密钥/工具确实没进版本库" -ForegroundColor Cyan
$tracked = (& $gitExe -C $clone ls-files) -join "`n"
Step "没有 app/data（含 API Key）" ($tracked -notmatch 'app/data/')
Step "没有 媒体库/编译产物/node_modules" ($tracked -notmatch '媒体库|target/|node_modules|venv/')
$size = (Get-ChildItem (Join-Path $clone ".git") -Recurse -File | Measure-Object Length -Sum).Sum / 1MB
Write-Host ("  版本库 {0:N2} MB / {1} 个跟踪文件" -f $size, (& $gitExe -C $clone ls-files).Count)

Remove-Item $clone -Recurse -Force -ErrorAction SilentlyContinue
Write-Host ""
if ($fail -eq 0) { Write-Host "全部通过 ✅ 存档可用、回退可用、且不丢东西" -ForegroundColor Green; exit 0 }
Write-Host "有 $fail 项失败 ❌" -ForegroundColor Red
exit 1
