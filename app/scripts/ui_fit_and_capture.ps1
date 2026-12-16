# Resize/move the TransNote window AND capture it fully, avoiding the earlier
# trap: putting the window partially off-screen makes both the screenshot and
# UI Automation's reported geometry wrong.
#
# ASCII-only.
param(
    [string]$Out = '',
    [int]$W = 1200,
    [int]$H = 800
)

$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public class TN_Fit {
    [DllImport("user32.dll")] public static extern bool MoveWindow(IntPtr h, int x, int y, int w, int ht, bool repaint);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left; public int Top; public int Right; public int Bottom; }
}
'@

$p = Get-Process -Name 'transnote-app' -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $p) { Write-Host 'app not running'; exit 2 }
$h = $p.MainWindowHandle

$wa = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea
# 取"屏幕能放下"的尺寸，并留出标题栏空间
$w = [Math]::Min($W, $wa.Width - 20)
$h2 = [Math]::Min($H, $wa.Height - 60)
$x = [Math]::Max(0, $wa.X + 10)
$y = [Math]::Max(0, $wa.Y + 10)

[TN_Fit]::ShowWindow($h, 9) | Out-Null      # SW_RESTORE
Start-Sleep -Milliseconds 400
[TN_Fit]::MoveWindow($h, $x, $y, $w, $h2, $true) | Out-Null
Start-Sleep -Milliseconds 600
[TN_Fit]::SetForegroundWindow($h) | Out-Null
Start-Sleep -Milliseconds 500

$r = New-Object 'TN_Fit+RECT'
[TN_Fit]::GetWindowRect($h, [ref]$r) | Out-Null
$rw = $r.Right - $r.Left
$rh = $r.Bottom - $r.Top
Write-Host ("window at ({0},{1}) size {2}x{3}   screen work area {4}x{5}" -f $r.Left, $r.Top, $rw, $rh, $wa.Width, $wa.Height)

if ($rw -gt $wa.Width -or $rh -gt $wa.Height -or $rw -le 0 -or $rh -le 0) {
    Write-Host 'WARNING: window does not fit the work area; capture may be clipped'
}

if ($Out -ne '') {
    $bmp = New-Object System.Drawing.Bitmap($rw, $rh)
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.CopyFromScreen($r.Left, $r.Top, 0, 0, (New-Object System.Drawing.Size($rw, $rh)))
    $bmp.Save($Out, [System.Drawing.Imaging.ImageFormat]::Png)
    $g.Dispose(); $bmp.Dispose()
    Write-Host ("saved " + $Out)
}
