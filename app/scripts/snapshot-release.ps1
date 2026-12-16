<#
  把「当前这个能跑的版本」整体存一份（源码已由 git 保存，这里存的是**程序本身**）

  为什么需要：仓库里只有源码，exe 是被忽略的编译产物。万一以后改坏了、
  或者构建环境出了问题，这份快照能让你**直接双击运行**这个版本，不用重新编译。

  用法：
    .\snapshot-release.ps1                  # 用当前版本库 HEAD 做快照
    .\snapshot-release.ps1 -Name "v0.2"     # 自定义名字

  产物：<工作区>\TransNote-开发资料\git快照\snapshots\<名字>\  （已搬到仓库外，不会入库）
    · transnote-app.exe   应用本体
    · TransNote.exe          启动器（双击这个）
    · 快照说明.txt            对应的版本号/提交/时间/校验值/怎么用
#>
param([string]$Name = "")
$ErrorActionPreference = 'Stop'

$root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$gitExe = Join-Path (Split-Path -Parent $root) "TransNote-开发资料\git工具\MinGit\cmd\git.exe"
if (-not (Test-Path $gitExe)) {
    $c = Get-Command git -ErrorAction SilentlyContinue
    if (-not $c) { throw "找不到 git.exe（应在 <工作区>\TransNote-开发资料\git工具\MinGit\cmd\git.exe）" }
    $gitExe = $c.Source
}

$exe = Join-Path $root "app\src-tauri\target\release\transnote-app.exe"
$launcher = Join-Path $root "launcher\target\release\TransNote.exe"
foreach ($f in @($exe, $launcher)) {
    if (-not (Test-Path $f)) { throw "缺少程序文件：$f（先运行 app\scripts\build.ps1 构建）" }
}

$hash = (& $gitExe -C $root rev-parse --short HEAD).Trim()
$subject = (& $gitExe -C $root log -1 --pretty=%s).Trim()
$tags = ((& $gitExe -C $root tag --points-at HEAD) -join ", ")
if (-not $Name) { $Name = "release-" + (Get-Date -Format "yyyyMMdd-HHmm") + "-$hash" }
$dir = Join-Path (Split-Path -Parent $root) "TransNote-开发资料\git快照\snapshots\$Name"
New-Item -ItemType Directory -Force -Path $dir | Out-Null

Copy-Item $exe (Join-Path $dir "transnote-app.exe") -Force
Copy-Item $launcher (Join-Path $dir "TransNote.exe") -Force

function Sha([string]$p) { return (Get-FileHash $p -Algorithm SHA256).Hash.Substring(0, 16) }
$lines = @(
    "TransNote 可运行版本快照",
    "================================",
    "快照名    : $Name",
    "git 提交  : $hash  $subject",
    "git 标签  : $(if ($tags) { $tags } else { '(无)' })",
    "快照时间  : $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')",
    "",
    "transnote-app.exe  $([math]::Round((Get-Item (Join-Path $dir 'transnote-app.exe')).Length/1MB,2)) MB  sha256(前16)=$(Sha (Join-Path $dir 'transnote-app.exe'))",
    "TransNote.exe         $([math]::Round((Get-Item (Join-Path $dir 'TransNote.exe')).Length/1MB,2)) MB  sha256(前16)=$(Sha (Join-Path $dir 'TransNote.exe'))",
    "",
    "怎么用这一版：",
    "  1) 把本目录的 TransNote.exe 与 transnote-app.exe 覆盖回：",
    "       TransNote.exe        ->  $(Split-Path -Parent $root)\TransNote.exe",
    "       transnote-app.exe ->  <项目根>\app\src-tauri\target\release\transnote-app.exe",
    "  2) 双击 TransNote.exe 启动（数据/模型/媒体库都不在快照里，仍在 app\data，不受影响）",
    "",
    "源码怎么回到这一版：",
    "  双击根目录 版本-回退.cmd，选择 $hash 对应的那一版（或 .\git-restore.ps1 -Version <序号>）",
    "  回退源码后要重新构建：.\build.ps1",
    "",
    "注意：快照只含程序本体（约 8MB）。它依赖 app\runtime（Python worker，已在版本库里）",
    "      与 app\data（模型/录音，不在版本库里，也不该进仓库）。"
)
# 说明文件写成 UTF-8 带 BOM：中文 Windows 上记事本/写字板才会正确显示
[System.IO.File]::WriteAllLines((Join-Path $dir "快照说明.txt"), $lines, (New-Object System.Text.UTF8Encoding($true)))

Write-Host "已保存可运行版本快照：" -ForegroundColor Green
Write-Host "  $dir"
Get-ChildItem $dir | ForEach-Object { Write-Host ("    {0,-24} {1,8:N2} MB" -f $_.Name, ($_.Length / 1MB)) }
