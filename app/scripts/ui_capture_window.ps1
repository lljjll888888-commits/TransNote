param([string]$Out = $(Join-Path $env:TEMP "window.png"))
# Capture a window BY ITS HANDLE (PrintWindow with PW_RENDERFULLCONTENT).
#
# Why: the app window keeps losing the foreground to other windows, so
# CopyFromScreen-based captures show whatever happens to be on top - the app's
# UI ends up hidden behind the editor. PrintWindow renders the window's own
# surface, so z-order/focus stops mattering (this bit us in several rounds).
#
# The handle comes from ui_window.ps1 (largest window of the process), NOT from
# MainWindowHandle: measured 2026-09-27 that .NET can point it at a 24x24 helper
# window, which produced a 24x24 screenshot that looks like "the app is broken".
$ErrorActionPreference = 'Continue'
. (Join-Path $PSScriptRoot 'ui_window.ps1')
Add-Type -AssemblyName System.Drawing
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public class TN_PW {
  [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr hdc, uint flags);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
}
'@ -ReferencedAssemblies System.Drawing

$h = Get-TnAppWindow
if ($h -eq [IntPtr]::Zero) { Write-Host 'app not running (or no window)'; exit 2 }
# Restore it if it was minimized, otherwise the capture is a 276x45 strip
[TN_UiWin]::ForceForeground($h)
Start-Sleep -Milliseconds 300

$r = New-Object 'TN_PW+RECT'
[TN_PW]::GetWindowRect($h, [ref]$r) | Out-Null
$w = $r.Right - $r.Left
$ht = $r.Bottom - $r.Top
if ($w -le 0 -or $ht -le 0) { Write-Host "bad rect $w x $ht"; exit 4 }

$bmp = New-Object System.Drawing.Bitmap($w, $ht)
$g = [System.Drawing.Graphics]::FromImage($bmp)
$hdc = $g.GetHdc()
# PW_RENDERFULLCONTENT = 2 (needed for DirectComposition / WebView2 surfaces)
$ok = [TN_PW]::PrintWindow($h, $hdc, 2)
$g.ReleaseHdc($hdc)
$g.Dispose()
$bmp.Save($Out, [System.Drawing.Imaging.ImageFormat]::Png)
$bmp.Dispose()
Write-Host ("PrintWindow ok={0}  {1}x{2} -> {3}" -f $ok, $w, $ht, $Out)
