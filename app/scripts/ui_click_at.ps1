param(
    [Parameter(Mandatory = $true)][int]$X,
    [Parameter(Mandatory = $true)][int]$Y,
    [int]$WaitSeconds = 1,
    [switch]$Double,
    [switch]$Right
)
# Click at WINDOW-RELATIVE coordinates (x,y measured on the PrintWindow capture).
#
# Why not ui_click.ps1 here: on this machine UI Automation reports element rects
# in a different DPI space than the real window pixels (observed ~1.37x offset),
# so UIA-driven mouse clicks land on the wrong row. Coordinates read off a
# PrintWindow capture are 1:1 with the window, so this helper stays correct:
#   screen = window_rect.left/top + (x,y)
$ErrorActionPreference = 'Continue'
. (Join-Path $PSScriptRoot 'ui_window.ps1')

Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public class TN_At {
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint f, uint dx, uint dy, int d, int e);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
  public static void Click(int x, int y, bool dbl, bool right) {
    SetCursorPos(x, y); System.Threading.Thread.Sleep(120);
    uint down = right ? 0x0008u : 0x0002u;
    uint up   = right ? 0x0010u : 0x0004u;
    mouse_event(down,0,0,0,0); System.Threading.Thread.Sleep(60); mouse_event(up,0,0,0,0);
    if (dbl) { System.Threading.Thread.Sleep(80); mouse_event(down,0,0,0,0); System.Threading.Thread.Sleep(60); mouse_event(up,0,0,0,0); }
  }
}
'@

# Pick the REAL window (largest one of the process) and restore it if minimized --
# $p.MainWindowHandle can point at a 24x24 helper window (see ui_window.ps1).
$hwnd = Get-TnAppWindow
if ($hwnd -eq [IntPtr]::Zero) { Write-Host 'app not running (or no window)'; exit 2 }
$r = New-Object 'TN_At+RECT'
[TN_At]::GetWindowRect($hwnd, [ref]$r) | Out-Null
$sx = $r.Left + $X
$sy = $r.Top + $Y

# Steal the foreground first: SetForegroundWindow alone usually fails (Windows
# foreground lock), and then mouse_event clicks whatever window covers ours
# (observed: the browser swallowed the click, so the app looked unresponsive).
# AppActivate is the allowed path -- call it, then attach + SetForegroundWindow,
# then VERIFY who actually owns the foreground so a failed click is not mistaken
# for a broken UI.
$p = Get-Process -Id (Get-Process -Name 'transnote-app' | Select-Object -First 1).Id
try { (New-Object -ComObject WScript.Shell).AppActivate($p.Id) | Out-Null } catch { }
[TN_UiWin]::ForceForeground($hwnd)
Start-Sleep -Milliseconds 500
if ([TN_At]::GetForegroundWindow() -ne $hwnd) {
  Write-Host 'WARN foreground not acquired - the click may land on another window'
}

[TN_At]::Click($sx, $sy, [bool]$Double, [bool]$Right)
Write-Host ("clicked window({0},{1}) -> screen({2},{3}){4}" -f $X, $Y, $sx, $sy, $(if ($Right) { " [right]" } else { "" }))
Start-Sleep -Seconds $WaitSeconds
