param(
    [Parameter(Mandatory = $true)][int]$X,
    [Parameter(Mandatory = $true)][int]$Y,
    [int]$Notches = 5,
    [int]$WaitSeconds = 1
)
# 在窗口相对坐标 (X,Y) 处滚轮滚动 Notches 格（正数向下）。
#
# 为什么需要它：设置页 / 内容页内部有各自的滚动容器，窗口放大也看不全；
# 截图验证时必须能把内部滚动条滚下去，否则"看不全"就没法确认。
# 坐标同样是**窗口相对**（与 ui_click_at.ps1 一致），因为这台机器上
# UI Automation 报的坐标与真实窗口像素差 ~1.37 倍。
$ErrorActionPreference = 'Continue'
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public class TN_Wheel {
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint f, uint dx, uint dy, int d, int e);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
}
'@

$p = Get-Process -Name 'transnote-app' -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $p) { Write-Host 'app not running'; exit 2 }
$h = $p.MainWindowHandle
[TN_Wheel]::SetForegroundWindow($h) | Out-Null
Start-Sleep -Milliseconds 300

$r = New-Object TN_Wheel+RECT
[TN_Wheel]::GetWindowRect($h, [ref]$r) | Out-Null
$sx = $r.Left + $X
$sy = $r.Top + $Y
[TN_Wheel]::SetCursorPos($sx, $sy) | Out-Null
Start-Sleep -Milliseconds 150
# MOUSEEVENTF_WHEEL = 0x0800；一格 120
$delta = -120 * $Notches
[TN_Wheel]::mouse_event(0x0800, 0, 0, $delta, 0)
Start-Sleep -Milliseconds ([Math]::Max(200, $WaitSeconds * 1000))
Write-Host ("scrolled window($X,$Y) -> screen($sx,$sy) notches=$Notches")
