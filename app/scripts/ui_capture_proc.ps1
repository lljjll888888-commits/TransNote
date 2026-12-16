# 截图任意进程的窗口（安装器测试用；ui_capture_window.ps1 只认 transnote-app）。
# 用法：ui_capture_proc.ps1 -Process TransNote-Setup -Out C:\path\shot.png
#
# 注意：Add-Type 用的是 .NET Framework 的 C# 5 编译器 —— **不能用 lambda / 表达式体成员**，
# 回调必须写成普通静态方法（第一版用了 lambda，直接编译失败）。
param(
  [Parameter(Mandatory = $true)][string]$Process,
  [Parameter(Mandatory = $true)][string]$Out
)
$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName System.Drawing
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public class TN_PW2 {
  [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr hdc, uint flags);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr p);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  public delegate bool EnumProc(IntPtr h, IntPtr p);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left; public int Top; public int Right; public int Bottom; }

  private static uint s_target;
  private static IntPtr s_best;
  private static int s_area;

  private static bool Callback(IntPtr h, IntPtr p) {
    uint pid;
    GetWindowThreadProcessId(h, out pid);
    if (pid == s_target && IsWindowVisible(h)) {
      RECT r;
      GetWindowRect(h, out r);
      int area = (r.Right - r.Left) * (r.Bottom - r.Top);
      if (area > s_area) { s_area = area; s_best = h; }
    }
    return true;
  }

  // 目标进程里面积最大的可见窗口（安装器会有若干小窗口，取最大的那个）
  public static IntPtr LargestForPid(uint target) {
    s_target = target; s_best = IntPtr.Zero; s_area = 0;
    EnumWindows(new EnumProc(Callback), IntPtr.Zero);
    return s_best;
  }
}
'@ -ReferencedAssemblies System.Drawing

[void][TN_PW2]::SetProcessDPIAware()   # 本进程声明 DPI 感知，否则非感知的安装器窗口尺寸被缩放、截图缺右边
$proc = Get-Process -Name $Process -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $proc) { Write-Host "进程不在：$Process"; exit 2 }
$h = [TN_PW2]::LargestForPid([uint32]$proc.Id)
if ($h -eq [IntPtr]::Zero) { Write-Host "没有可见窗口：$Process"; exit 3 }
[void][TN_PW2]::SetForegroundWindow($h)
Start-Sleep -Milliseconds 400
$r = New-Object TN_PW2+RECT
[void][TN_PW2]::GetWindowRect($h, [ref]$r)
$w = $r.Right - $r.Left; $ht = $r.Bottom - $r.Top
$bmp = New-Object System.Drawing.Bitmap $w, $ht
$g = [System.Drawing.Graphics]::FromImage($bmp)
$hdc = $g.GetHdc()
$ok = [TN_PW2]::PrintWindow($h, $hdc, 2)   # 2 = PW_RENDERFULLCONTENT
$g.ReleaseHdc($hdc); $g.Dispose()
$bmp.Save($Out, [System.Drawing.Imaging.ImageFormat]::Png); $bmp.Dispose()
Write-Host "PrintWindow ok=$ok ${w}x${ht} -> $Out"
