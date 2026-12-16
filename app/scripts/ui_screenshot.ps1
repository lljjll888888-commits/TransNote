# Capture the TransNote window to a PNG (visual check of the analysis panels).
# ASCII-only.
param(
    [Parameter(Mandatory = $true)][string]$Out
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public class TN_Cap {
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int c);
    [DllImport("user32.dll")] public static extern bool GetClientRect(IntPtr h, out RECT r);
    [DllImport("user32.dll")] public static extern bool ClientToScreen(IntPtr h, ref POINT p);
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
    [StructLayout(LayoutKind.Sequential)] public struct POINT { public int X, Y; }
}
'@

$p = Get-Process -Name 'transnote-app' -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $p) { Write-Host 'app not running'; exit 2 }
$h = $p.MainWindowHandle
[TN_Cap]::ShowWindow($h, 9) | Out-Null
Start-Sleep -Milliseconds 300
[TN_Cap]::SetForegroundWindow($h) | Out-Null
Start-Sleep -Milliseconds 600

$r = New-Object TN_Cap+RECT
[TN_Cap]::GetClientRect($h, [ref]$r) | Out-Null
$origin = New-Object TN_Cap+POINT
[TN_Cap]::ClientToScreen($h, [ref]$origin) | Out-Null

$w = $r.Right - $r.Left
$hgt = $r.Bottom - $r.Top
Write-Host ("client {0}x{1} at ({2},{3})" -f $w, $hgt, $origin.X, $origin.Y)
if ($w -le 0 -or $hgt -le 0) { Write-Host 'bad client rect'; exit 3 }

$bmp = New-Object System.Drawing.Bitmap($w, $hgt)
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($origin.X, $origin.Y, 0, 0, (New-Object System.Drawing.Size($w, $hgt)))
$bmp.Save($Out, [System.Drawing.Imaging.ImageFormat]::Png)
$g.Dispose(); $bmp.Dispose()
Write-Host ("saved " + $Out)
