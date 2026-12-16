# Move and normalize the TransNote window, then report its rect.
# Needed because UI Automation kept reporting off-screen coordinates
# (negative, around -31000), which makes coordinate-based clicks useless.
# ASCII-only.
param(
    [int]$X = 60,
    [int]$Y = 40,
    [int]$W = 1600,
    [int]$H = 1000
)

$ErrorActionPreference = 'Continue'
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public class TN_Win {
    [DllImport("user32.dll")] public static extern bool MoveWindow(IntPtr h, int x, int y, int w, int ht, bool repaint);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
}
'@

$p = Get-Process -Name 'transnote-app' -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $p) { Write-Host 'app not running'; exit 2 }

$h = $p.MainWindowHandle
Write-Host ("handle = " + $h)

# 先读当前 rect 看看是不是已经烂掉了（曾出现高度 32767，导致所有元素坐标变成 -31000）
$before = New-Object TN_Win+RECT
[TN_Win]::GetWindowRect($h, [ref]$before) | Out-Null
Write-Host ("before = ({0},{1}) {2}x{3}" -f $before.Left, $before.Top, ($before.Right - $before.Left), ($before.Bottom - $before.Top))

# SW_RESTORE(9) 然后摆正位置与尺寸
[TN_Win]::ShowWindow($h, 9) | Out-Null
Start-Sleep -Milliseconds 400

# 高度必须显式给一个正常值；Tauri 窗口被摆到极端尺寸后布局会崩
[TN_Win]::MoveWindow($h, $X, $Y, $W, $H, $true) | Out-Null
Start-Sleep -Milliseconds 500
[TN_Win]::SetForegroundWindow($h) | Out-Null
Start-Sleep -Milliseconds 500

$r = New-Object TN_Win+RECT
[TN_Win]::GetWindowRect($h, [ref]$r) | Out-Null
Write-Host ("after  = ({0},{1}) {2}x{3}" -f $r.Left, $r.Top, ($r.Right - $r.Left), ($r.Bottom - $r.Top))
