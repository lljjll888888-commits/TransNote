# Capture the WHOLE primary screen (physical pixels).
#
# Why: ui_capture_as_is.ps1 crops to GetWindowRect(), and on this machine that
# rect comes back ~0.55x the real window size (mixed DPI awareness between the
# resizing call and the capture call), so the bottom of the window - the record
# footer with the timer - was always cut off. Full-screen grabs are unambiguous.
#
# ASCII-only.
param([Parameter(Mandatory = $true)][string]$Out)

$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName System.Drawing
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public class TN_Scr {
    [DllImport("user32.dll")] public static extern IntPtr SetThreadDpiAwarenessContext(IntPtr c);
    public static IntPtr PMv2 { get { return new IntPtr(-4); } }
}
'@
[TN_Scr]::SetThreadDpiAwarenessContext([TN_Scr]::PMv2) | Out-Null

Add-Type -AssemblyName System.Windows.Forms
$b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
Write-Host ("screen {0}x{1} at ({2},{3})" -f $b.Width, $b.Height, $b.X, $b.Y)

$bmp = New-Object System.Drawing.Bitmap($b.Width, $b.Height)
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($b.X, $b.Y, 0, 0, (New-Object System.Drawing.Size($b.Width, $b.Height)))
$bmp.Save($Out, [System.Drawing.Imaging.ImageFormat]::Png)
$g.Dispose(); $bmp.Dispose()
Write-Host ("saved " + $Out)
