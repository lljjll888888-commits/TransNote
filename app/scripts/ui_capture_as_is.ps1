# Capture the TransNote window at its CURRENT size without resizing it.
# This distinguishes "app layout overflows" from "my resize did not trigger a
# webview reflow" (the latter shows clipped content that is not an app bug).
# ASCII-only.
param(
    [Parameter(Mandatory = $true)][string]$Out
)

$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName System.Drawing
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public class TN_Cap2 {
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int c);
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
    [DllImport("user32.dll")] public static extern IntPtr SetThreadDpiAwarenessContext(IntPtr ctx);
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left; public int Top; public int Right; public int Bottom; }
    // DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
    public static IntPtr PerMonitorV2 { get { return new IntPtr(-4); } }
}
'@

# ⚠️ 必须先声明 DPI 感知：否则 GetWindowRect 返回的是**逻辑像素**，
# 而屏幕截图是物理像素，二者在缩放 != 100% 时不一致 ——
# 表现就是"截图整体偏移、右侧被切掉"，看起来像应用布局溢出。
[TN_Cap2]::SetThreadDpiAwarenessContext([TN_Cap2]::PerMonitorV2) | Out-Null

$p = Get-Process -Name 'transnote-app' -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $p) { Write-Host 'app not running'; exit 2 }
$h = $p.MainWindowHandle
[TN_Cap2]::ShowWindow($h, 9) | Out-Null
Start-Sleep -Milliseconds 300
[TN_Cap2]::SetForegroundWindow($h) | Out-Null
Start-Sleep -Milliseconds 700

$r = New-Object 'TN_Cap2+RECT'
[TN_Cap2]::GetWindowRect($h, [ref]$r) | Out-Null
$w = $r.Right - $r.Left
$ht = $r.Bottom - $r.Top
Write-Host ("window at ({0},{1}) size {2}x{3}" -f $r.Left, $r.Top, $w, $ht)

$bmp = New-Object System.Drawing.Bitmap($w, $ht)
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($r.Left, $r.Top, 0, 0, (New-Object System.Drawing.Size($w, $ht)))
$bmp.Save($Out, [System.Drawing.Imaging.ImageFormat]::Png)
$g.Dispose(); $bmp.Dispose()
Write-Host ("saved " + $Out)
