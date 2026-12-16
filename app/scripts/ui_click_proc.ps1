# 点击任意进程窗口里的某个位置（安装器测试用；ui_click_at.ps1 只认 transnote-app）。
# 用法：ui_click_proc.ps1 -Process TransNote-Setup -X 663 -Y 588 [-DoubleClick]
#
# 与 ui_click_at.ps1 一样：坐标是**窗口内相对坐标**；本进程声明 DPI 感知，
# 所以 GetWindowRect 给的是物理像素，和 SetCursorPos 的坐标系一致（安装器自身不是
# DPI 感知，不声明的话点位会偏）。
param(
  [Parameter(Mandatory = $true)][string]$Process,
  [Parameter(Mandatory = $true)][int]$X,
  [Parameter(Mandatory = $true)][int]$Y,
  [int]$WaitSeconds = 1
)
$ErrorActionPreference = 'Continue'
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public class TN_Click2 {
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr p);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint flags, uint dx, uint dy, uint data, IntPtr extra);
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

  public static IntPtr LargestForPid(uint target) {
    s_target = target; s_best = IntPtr.Zero; s_area = 0;
    EnumWindows(new EnumProc(Callback), IntPtr.Zero);
    return s_best;
  }

  public static void Click(int x, int y) {
    SetCursorPos(x, y);
    System.Threading.Thread.Sleep(120);
    mouse_event(0x0002, 0, 0, 0, IntPtr.Zero);  // LEFTDOWN
    System.Threading.Thread.Sleep(60);
    mouse_event(0x0004, 0, 0, 0, IntPtr.Zero);  // LEFTUP
  }
}
'@

[void][TN_Click2]::SetProcessDPIAware()
$proc = Get-Process -Name $Process -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $proc) { Write-Host "进程不在：$Process"; exit 2 }
$h = [TN_Click2]::LargestForPid([uint32]$proc.Id)
if ($h -eq [IntPtr]::Zero) { Write-Host "没有可见窗口：$Process"; exit 3 }
[void][TN_Click2]::SetForegroundWindow($h)
Start-Sleep -Milliseconds 300
$r = New-Object TN_Click2+RECT
[void][TN_Click2]::GetWindowRect($h, [ref]$r)
$sx = $r.Left + $X
$sy = $r.Top + $Y
Write-Host "clicked window($X,$Y) -> screen($sx,$sy)"
[TN_Click2]::Click($sx, $sy)
Start-Sleep -Seconds $WaitSeconds
