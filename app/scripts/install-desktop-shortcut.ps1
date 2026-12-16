# 在桌面创建 TransNote 快捷方式（用户 2026-09 要求：双击桌面图标即打开本程序）
#
# 为什么做成脚本而不是手工建一次：重装/换目录后可以再跑一次，且改动可进 git（规则书 §0）。
# 只创建/覆盖「TransNote.lnk」，**不碰**用户桌面上其它快捷方式。
param([string]$Name = "TransNote")

$repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)   # ...\课程\TransNote
$launcher = Join-Path (Split-Path -Parent $repo) "TransNote.exe" # ...\课程\TransNote.exe

if (-not (Test-Path $launcher)) {
  throw "找不到启动器：$launcher —— 请先运行 app\scripts\build.ps1 构建"
}

$desktop = [Environment]::GetFolderPath('Desktop')
if (-not (Test-Path $desktop)) { throw "找不到桌面目录：$desktop" }
$lnk = Join-Path $desktop "$Name.lnk"

$sh = New-Object -ComObject WScript.Shell
$s = $sh.CreateShortcut($lnk)
$s.TargetPath       = $launcher
$s.WorkingDirectory = Split-Path -Parent $launcher
# 图标直接指向项目的 icon.ico（用户 2026-09：exe 资源换了之后，Windows 图标缓存
# 可能还显示旧图标；直接指向 .ico 文件既清晰又不依赖 exe 的缓存条目）
$iconPath = Join-Path $repo "app\src-tauri\icons\icon.ico"
if (Test-Path $iconPath) {
  $s.IconLocation = "$iconPath,0"
} else {
  $s.IconLocation = "$launcher,0"
}
$s.Description      = "TransNote：本地课堂笔记（录音 / 转写 / 翻译 / AI 分析）"
$s.Save()

# 回读验证：确认真的建好且指向正确
$v = $sh.CreateShortcut($lnk)
if (-not (Test-Path $lnk)) { throw "快捷方式没有创建成功：$lnk" }
if ($v.TargetPath -ne $launcher) { throw "快捷方式指向不对：$($v.TargetPath)" }
if (-not (Test-Path $v.TargetPath)) { throw "快捷方式指向的目标不存在：$($v.TargetPath)" }

Write-Output "OK  桌面快捷方式：$lnk"
Write-Output "    指向：$($v.TargetPath)"
Write-Output "    工作目录：$($v.WorkingDirectory)"
